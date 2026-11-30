"""Dossier Importation: what the purchase receipts and invoices do to a Dossier (CHW-106)."""

import frappe
from frappe import _
from frappe.utils import flt

from trade_import.dossier import costs


def refresh_from_receipts(dossier: str, ignore_receipt: str | None = None) -> None:
	"""Received quantities, receipt references and rates of the Dossier lines, from the receipts.

	Only submitted receipts linked to the Dossier count. `ignore_receipt` leaves one out, for the
	receipt being cancelled. Only rows with an order line are touched. The save sets
	`from_linked_document`, which skips all the user guards of `check_lines` (company, parent,
	quantities, over-allocation) because the refresh changes only receipt-derived figures.
	"""
	doc = frappe.get_doc("Dossier Importation", dossier)
	po_items = [row.purchase_order_item for row in doc.articles if row.purchase_order_item]
	if not po_items:
		return
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	receipt = frappe.qb.DocType("Purchase Receipt")
	item = frappe.qb.DocType("Purchase Receipt Item")
	query = (
		frappe.qb.from_(item)
		.join(receipt)
		.on(item.parent == receipt.name)
		.select(
			item.purchase_order_item,
			item.qty,
			item.stock_qty,
			item.base_net_amount,
			item.item_code,
			item.name.as_("receipt_item"),
			receipt.name.as_("receipt"),
			receipt.conversion_rate,
		)
		.where(
			(receipt.docstatus == 1)
			& (receipt.dossier_importation == dossier)
			& (item.purchase_order_item.isin(po_items))
		)
		.orderby(receipt.posting_date)
		.orderby(receipt.creation)
	)
	if ignore_receipt:
		query = query.where(receipt.name != ignore_receipt)
	received: dict[str, list] = {}
	for entry in query.run(as_dict=True):
		received.setdefault(entry.purchase_order_item, []).append(entry)
	order_rates = dict(
		frappe.get_all(
			"Purchase Order",
			filters={"name": ("in", list({row.purchase_order for row in doc.articles}))},
			fields=["name", "conversion_rate"],
			as_list=True,
		)
	)
	doc.set("receptions", [])
	for row in doc.articles:
		if not row.purchase_order_item:
			continue
		entries = received.get(row.purchase_order_item, [])
		row.received_qty = sum(flt(entry.qty) for entry in entries)
		row.purchase_receipt = entries[-1].receipt if entries else None
		if row.currency != company_currency:
			row.exchange_rate = (
				flt(entries[-1].conversion_rate) if entries else flt(order_rates.get(row.purchase_order))
			)
		for entry in entries:
			doc.append(
				"receptions",
				{
					"purchase_order_item": row.purchase_order_item,
					"purchase_receipt": entry.receipt,
					"purchase_receipt_item": entry.receipt_item,
					"item_code": entry.item_code,
					"qty": entry.qty,
					"stock_qty": entry.stock_qty,
					"base_net_amount": entry.base_net_amount,
				},
			)
	doc.flags.from_linked_document = True
	doc.save(ignore_permissions=True)


def receipt_on_submit(doc, method=None) -> None:
	if doc.get("dossier_importation"):
		refresh_from_receipts(doc.dossier_importation)


def receipt_on_cancel(doc, method=None) -> None:
	if doc.get("dossier_importation"):
		refresh_from_receipts(doc.dossier_importation, ignore_receipt=doc.name)


def goods_invoice_on_change(doc, method=None) -> None:
	"""A goods invoice billed against a Dossier's receipts refreshes that Dossier, on submit and cancel.

	With "set landed cost based on purchase invoice rate", ERPNext writes the invoice's difference
	into the receipt rows (`amount_difference_with_purchase_invoice`, with `db_set`) and revalues
	them, without saving the receipt: no receipt event reaches the Dossier, so its landed cost per
	item would stay on the old value. Lines billed through the order (no receipt on the line) are
	found by their order line. A cost invoice's own Dossier is refreshed by `costs.invoice_on_submit`.
	With the setting off, ERPNext changes nothing on the receipts (`update_billing_percentage`), so
	there is nothing to refresh.
	"""
	if doc.get("update_stock"):
		return
	if not frappe.db.get_single_value("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate"):
		return
	receipt_names = list({row.purchase_receipt for row in doc.items if row.get("purchase_receipt")})
	order_lines = list(
		{row.po_detail for row in doc.items if row.get("po_detail") and not row.get("pr_detail")}
	)
	dossiers = set()
	if receipt_names:
		dossiers.update(
			frappe.get_all(
				"Purchase Receipt",
				filters={"name": ("in", receipt_names), "dossier_importation": ("is", "set")},
				pluck="dossier_importation",
			)
		)
	if order_lines:
		dossiers.update(
			frappe.get_all(
				"Dossier Importation Reception",
				filters={"purchase_order_item": ("in", order_lines)},
				pluck="parent",
			)
		)
	if any(row.get("type_frais_importation") for row in doc.items):
		dossiers.discard(doc.get("dossier_importation"))
	for dossier in sorted(dossiers):
		costs.refresh_costs(dossier)


def link_purchase_document(doc, method=None) -> None:
	"""A receipt (or stock invoice) for order lines held by a Dossier belongs to that Dossier.

	Without the link, a receipt's quantity would count twice: received outside any Dossier and still
	to ship in the Dossier. The Dossier does not count the quantity of a Purchase Invoice that
	updates stock yet (PR 2); the link is only set on it. Documents with no Dossier line are left
	alone.
	"""
	# Returns are not linked to a Dossier and never blocked by one; they are handled in PR 2.
	if doc.get("is_return"):
		return
	if doc.doctype == "Purchase Invoice" and not doc.get("update_stock"):
		return
	field = "po_detail" if doc.doctype == "Purchase Invoice" else "purchase_order_item"
	lines = [item.get(field) for item in doc.items if item.get(field)]
	if not lines:
		return
	holders: dict[str, set[str]] = {}
	for row in frappe.get_all(
		"Dossier Importation Article",
		filters={"purchase_order_item": ("in", lines)},
		fields=["parent", "purchase_order_item"],
	):
		holders.setdefault(row.purchase_order_item, set()).add(row.parent)
	if not holders:
		return
	named = doc.get("dossier_importation")
	if named:
		# A split line is held by several Dossiers: the named one must hold every line it touches.
		if any(named not in dossiers for dossiers in holders.values()):
			frappe.throw(
				_(
					"Ce document nomme le dossier {0}, mais des lignes de commande sont dans un autre dossier : "
					"créez la réception depuis le dossier."
				).format(frappe.bold(named)),
				title=_("Dossier d'importation"),
			)
		return
	all_holders = set().union(*holders.values())
	if len(all_holders) > 1:
		frappe.throw(
			_(
				"Ces lignes de commande sont dans plusieurs dossiers ({0}) : créez la réception depuis le dossier."
			).format(", ".join(sorted(all_holders))),
			title=_("Dossier d'importation"),
		)
	doc.dossier_importation = next(iter(all_holders))
