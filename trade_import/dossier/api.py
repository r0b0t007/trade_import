"""Dossier Importation: the whitelisted methods called from the form (CHW-106)."""

import json

import frappe
from frappe import _
from frappe.utils import flt

from trade_import.dossier import access, costs, pricing, rules
from trade_import.dossier.lines import available_qty, check_stock_items


@frappe.whitelist()
def get_open_order_lines(company: str, supplier: str | None = None) -> list[dict]:
	"""Purchase order lines still free to put in a Dossier, with the quantity left on each."""
	frappe.has_permission("Purchase Order", "read", throw=True)
	readable = frappe.get_list(
		"Purchase Order", filters={"company": company, "docstatus": 1}, pluck="name", limit_page_length=0
	)
	if not readable:
		return []
	order = frappe.qb.DocType("Purchase Order")
	line = frappe.qb.DocType("Purchase Order Item")
	item = frappe.qb.DocType("Item")
	query = (
		frappe.qb.from_(line)
		.join(order)
		.on(line.parent == order.name)
		.select(
			line.name.as_("purchase_order_item"),
			line.parent.as_("purchase_order"),
			order.supplier,
			order.currency,
			order.conversion_rate,
			order.transaction_date,
			line.item_code,
			line.item_name,
			line.uom,
			line.conversion_factor,
			line.rate,
			line.net_rate,
			line.qty,
			line.received_qty,
		)
		.join(item)
		.on(line.item_code == item.name)
		.where(
			(order.docstatus == 1)
			& (order.name.isin(readable))
			& (order.company == company)
			& (order.status.notin(["Closed", "On Hold", "Completed", "Delivered", "Cancelled"]))
			& (order.is_subcontracted == 0)
			& (line.delivered_by_supplier == 0)
			# stock items only: services and equipment for own use are bought outside a Dossier
			& (item.is_stock_item == 1)
			& (item.is_fixed_asset == 0)
			& (line.received_qty < line.qty)
		)
		.orderby(order.transaction_date)
	)
	if supplier:
		query = query.where(order.supplier == supplier)
	rows = query.run(as_dict=True)
	left = available_qty([row.purchase_order_item for row in rows])
	open_lines = []
	for row in rows:
		remaining = left.get(row.purchase_order_item, 0)
		if remaining > 0:
			row["qty"] = remaining
			open_lines.append(row)
	return open_lines


@frappe.whitelist()
def add_order_lines(dossier: str, po_items: list[str] | str) -> None:
	"""Put the chosen purchase order lines in the Dossier, with the quantity left on each."""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	if isinstance(po_items, str):
		po_items = json.loads(po_items)
	po_items = list(dict.fromkeys(po_items))
	check_stock_items(po_items)
	open_lines = {line.purchase_order_item: line for line in get_open_order_lines(doc.company)}
	held = {row.purchase_order_item: row for row in doc.articles if row.purchase_order_item}
	for name in po_items:
		line = open_lines.get(name)
		if not line:
			frappe.throw(_("La ligne {0} n'est plus disponible.").format(frappe.bold(name)))
		if name in held:
			# Already in this Dossier with a lowered quantity: give back the quantity left.
			row = held[name]
			row.qty = flt(flt(row.qty) + flt(line.qty), row.precision("qty"))
			continue
		doc.append(
			"articles",
			{
				"purchase_order": line.purchase_order,
				"purchase_order_item": line.purchase_order_item,
				"supplier": line.supplier,
				"item_code": line.item_code,
				"item_name": line.item_name,
				"qty": line.qty,
				"uom": line.uom,
				"conversion_factor": line.conversion_factor,
				"currency": line.currency,
				"rate": line.net_rate,
				"exchange_rate": line.conversion_rate,
			},
		)
	doc.save()
	# The link on the order is a convenience for the connections panel; the item lines are the record.
	for name in po_items:
		frappe.db.set_value(
			"Purchase Order Item", name, "dossier_importation", doc.name, update_modified=False
		)
		frappe.db.set_value(
			"Purchase Order",
			open_lines[name].purchase_order,
			"dossier_importation",
			doc.name,
			update_modified=False,
		)


@frappe.whitelist()
def create_receipts(dossier: str) -> list[str]:
	"""Draft purchase receipts for what is not received yet: one per purchase order.

	One receipt per order keeps each order's rate, discount and taxes on its own receipt (ERPNext's
	mapper copies the last order's header over the others on a merged receipt).
	"""
	from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	drafts = frappe.get_all(
		"Purchase Receipt", filters={"dossier_importation": doc.name, "docstatus": 0}, pluck="name"
	)
	if drafts:
		frappe.throw(
			_("Un brouillon de réception existe déjà pour ce dossier : {0}.").format(", ".join(drafts))
		)
	# purchase order -> purchase order line -> quantity to receive
	pending: dict[str, dict[str, float]] = {}
	for row in doc.articles:
		to_receive = flt(row.qty - row.received_qty, row.precision("qty"))
		if to_receive > 0 and row.purchase_order_item:
			pending.setdefault(row.purchase_order, {})[row.purchase_order_item] = to_receive
	if not pending:
		frappe.throw(_("Rien à réceptionner : toutes les lignes sont reçues."))
	created = []
	for order, lines in pending.items():
		receipt = make_purchase_receipt(order, args={"filtered_children": list(lines)})
		receipt.dossier_importation = doc.name
		for item in receipt.items:
			item.qty = lines[item.purchase_order_item]
			item.received_qty = item.qty  # nothing rejected: received = accepted
		receipt.insert()
		created.append(receipt.name)
	return created


@frappe.whitelist()
def finalise_costs(dossier: str) -> str:
	"""Create the draft Landed Cost Voucher for the Dossier's unclaimed cost invoices."""
	return costs.create_voucher(dossier)


@frappe.whitelist()
def get_split_rows(dossier: str) -> list[dict]:
	"""The received stock rows a hand-made split must cover, as the voucher will split over them."""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("read")
	precision = frappe.get_precision("Dossier Importation Reception", "base_net_amount")
	return [
		{
			"purchase_receipt_item": row.purchase_receipt_item,
			"item_code": row.item_code,
			"qty": flt(row.stock_qty),
			"poids_kg": flt(row.poids_kg),
			"base_net_amount": flt(row.base_net_amount, precision),
		}
		for row in costs.stock_reception_lines(doc)
	]


@frappe.whitelist()
def add_cash_cost(
	dossier: str,
	type_frais: str,
	amount: float,
	description: str,
	justificatif: str,
	posting_date: str | None = None,
	expense_account: str | None = None,
) -> str:
	"""Record a cost paid in cash, with a description and a receipt, on the Dossier."""
	return costs.create_cash_cost(
		dossier, type_frais, amount, description, justificatif, posting_date, expense_account or None
	)


@frappe.whitelist()
def close_dossier(dossier: str) -> None:
	"""Close a Dossier whose costs are finalised and that has no draft document left."""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	drafts = [
		("Purchase Receipt", {"dossier_importation": dossier, "docstatus": 0}),
		("Purchase Invoice", {"dossier_importation": dossier, "docstatus": 0}),
		("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 0}),
		("Journal Entry", {"dossier_importation": dossier, "docstatus": 0}),
	]
	if doc.status != rules.STATUS_FINALISED or any(frappe.db.exists(dt, filters) for dt, filters in drafts):
		frappe.throw(
			_(
				"Les coûts doivent être finalisés et aucun document ne doit rester en brouillon pour clôturer le dossier."
			),
			title=_("Clôture impossible"),
		)
	doc.status = rules.STATUS_CLOSED
	doc.flags.from_linked_document = True
	doc.save()


MAX_REOPEN_REASON = 500


@frappe.whitelist()
def reopen_dossier(dossier: str, reason: str) -> str:
	"""Reopen a closed Dossier: an import manager only, with a reason logged as an "Info" comment.

	An "Info" comment is a timeline entry: the form offers its author no edit, unlike a user comment.
	The status change is in the Dossier's Version as well.

	The status is computed again from the documents, as for any refresh, so a Dossier whose costs
	are still covered goes back to "Coûts finalisés" and a late cost then reopens the costs. It
	saves through the server path (`from_linked_document`): a user save of a closed Dossier is
	refused, and the only way out of "Clôturé" is this method.
	"""
	access.require_import_manager(_("Seul un responsable des importations peut rouvrir un dossier."))
	# rights first (doctype, then this document), so a refused user never takes the row lock
	frappe.has_permission("Dossier Importation", "write", throw=True)
	frappe.has_permission("Dossier Importation", "write", dossier, throw=True)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Indiquez le motif de la réouverture."), title=_("Motif requis"))
	if len(reason) > MAX_REOPEN_REASON:
		frappe.throw(
			_("Le motif ne peut pas dépasser {0} caractères.").format(MAX_REOPEN_REASON),
			title=_("Motif trop long"),
		)
	doc = frappe.get_doc("Dossier Importation", dossier, for_update=True)
	if doc.status != rules.STATUS_CLOSED:
		frappe.throw(_("Le dossier {0} n'est pas clôturé.").format(frappe.bold(doc.name)))
	doc.status = None  # compute_status keeps "Clôturé"; cleared, the save computes it again
	doc.flags.from_linked_document = True
	doc.save()
	doc.add_comment("Info", _("Dossier rouvert. Motif : {0}").format(frappe.utils.escape_html(reason)))
	return doc.status


@frappe.whitelist()
def get_markup_default() -> float:
	"""The settings' markup, shown on a new Dossier's form (before_insert applies it when unset)."""
	frappe.has_permission("Dossier Importation", "create", throw=True)
	return flt(frappe.get_single_value("Trade Import Settings", "taux_marge_defaut"))


@frappe.whitelist()
def get_price_dialog(dossier: str) -> dict:
	"""The stored costing rows, current prices and warnings the update dialog shows, read when it opens."""
	return pricing.price_dialog(dossier)


@frappe.whitelist()
def update_prices(dossier: str, prices: list[dict] | str, modified: str | None = None) -> dict:
	"""Write the ticked suggested prices to the Dossier's selling price list (the update dialog).

	`modified`: the Dossier's, as `get_price_dialog` returned it.
	"""
	if isinstance(prices, str):
		prices = json.loads(prices)
	return pricing.update_prices(dossier, prices, modified)
