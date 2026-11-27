"""Dossier Importation: what the purchase receipts and invoices do to a Dossier (CHW-106)."""

import frappe
from frappe import _
from frappe.utils import flt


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
		share_base = flt(row.stock_qty)
		for entry in entries:
			share = flt(entry.stock_qty) / share_base if share_base else 0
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
					"poids_kg": flt(flt(row.poids_kg) * share, 3),
					"volume_m3": flt(flt(row.volume_m3) * share, 6),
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
