"""Dossier Importation: validation of a Dossier, line by line (CHW-106)."""

import frappe
from frappe import _
from frappe.utils import flt

from trade_import.dossier.rules import (
	FROM_ITEM,
	FROM_LIST,
	STATUS_CLOSED,
	compute_status,
	packing_values,
	unit_weight_kg,
)

# ---------------------------------------------------------------------------------------------
# Validation of a Dossier
# ---------------------------------------------------------------------------------------------


# Figures an item line copies from its purchase order (and the receipts); a user save never sets them.
ORDER_FIELDS = ("item_code", "uom", "currency", "rate", "exchange_rate", "conversion_factor")


def keep_server_state(doc) -> None:
	"""On a user save, what the receipts and vouchers give comes from the saved Dossier, not the client.

	A closed Dossier takes no user save. The reception rows (rows, order, values), the received
	quantity and last receipt of each item line, and `couts_finalises` are the saved ones; a
	saved item line also keeps the figures it copied from its order (`ORDER_FIELDS`), so a REST
	save cannot shift the line values or the cost ratio; a new item line takes those figures, its
	supplier, item name and order from its order line (`_order_figures`), whatever the save sent.
	The status is then recomputed from them, so a user save never reaches "Clôturé" (only
	`close_dossier` closes) and never leaves it. A received item line cannot be removed: its
	reception rows would stay. Receipts, invoices, vouchers, cash entries and `close_dossier` save
	with `from_linked_document` and do not come here.
	"""
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before and before.status == STATUS_CLOSED:
		frappe.throw(
			_("Le dossier {0} est clôturé.").format(frappe.bold(doc.name)), title=_("Dossier clôturé")
		)
	saved_lines = {row.purchase_order_item: row for row in before.articles} if before else {}
	saved_receptions = list(before.receptions) if before else []
	kept = {row.purchase_order_item for row in doc.articles}
	for po_item, row in saved_lines.items():
		received = flt(row.received_qty) or any(r.purchase_order_item == po_item for r in saved_receptions)
		if po_item not in kept and received:
			frappe.throw(
				_("L'article {0} est déjà reçu dans ce dossier : sa ligne ne peut pas être retirée.").format(
					frappe.bold(row.item_code or "?")
				),
				title=_("Ligne reçue"),
			)
	orders = _order_figures(
		[row.purchase_order_item for row in doc.articles if row.purchase_order_item not in saved_lines]
	)
	for row in doc.articles:
		saved = saved_lines.get(row.purchase_order_item)
		row.received_qty = flt(saved.received_qty) if saved else 0
		row.purchase_receipt = saved.purchase_receipt if saved else None
		if saved:
			for field in ORDER_FIELDS:
				row.set(field, saved.get(field))
		elif row.purchase_order_item in orders:
			row.update(orders[row.purchase_order_item])
	doc.set("receptions", [row.as_dict() for row in saved_receptions])
	doc.couts_finalises = before.couts_finalises if before else 0
	doc.status = before.status if before else None


def _order_figures(po_items: list) -> dict[str, dict]:
	"""Purchase order item -> what a new item line copies from it and its order, as `api.add_order_lines` does.

	`ORDER_FIELDS` plus the supplier, item name and order. A line that does not exist is left out:
	`check_lines` refuses it.
	"""
	po_items = [name for name in po_items if name]
	if not po_items:
		return {}
	order = frappe.qb.DocType("Purchase Order")
	line = frappe.qb.DocType("Purchase Order Item")
	return {
		entry.pop("name"): entry
		for entry in (
			frappe.qb.from_(line)
			.join(order)
			.on(line.parent == order.name)
			.select(
				line.name,
				line.parent.as_("purchase_order"),
				order.supplier,
				line.item_code,
				line.item_name,
				line.uom,
				order.currency,
				line.net_rate.as_("rate"),
				order.conversion_rate.as_("exchange_rate"),
				line.conversion_factor,
			)
			.where(line.name.isin(po_items))
			.run(as_dict=True)
		)
	}


def prepare_lines(doc) -> None:
	"""Quantities, values and packing figures of every item line."""
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	codes = {row.item_code for row in doc.articles if row.item_code}
	items = {
		item.name: item
		for item in frappe.get_all(
			"Item",
			filters={"name": ("in", list(codes))},
			fields=["name", "weight_per_unit", "weight_uom", "volume_par_unite"],
		)
	}
	for row in doc.articles:
		previous_stock_qty = flt(row.stock_qty)
		row.stock_qty = flt(flt(row.qty) * flt(row.conversion_factor or 1), row.precision("stock_qty"))
		row.amount = flt(flt(row.qty) * flt(row.rate), row.precision("amount"))
		if row.currency == company_currency:
			row.exchange_rate = 1.0
		elif not row.currency or not flt(row.exchange_rate):
			frappe.throw(
				_("Ligne {0} : taux de change requis pour la devise {1}.").format(
					row.idx, row.currency or "?"
				),
				title=_("Taux de change manquant"),
			)
		row.valeur_mad = flt(row.amount * row.exchange_rate, row.precision("valeur_mad"))
		received_rows = [
			r for r in doc.get("receptions") or [] if r.purchase_order_item == row.purchase_order_item
		]
		if row.purchase_order_item and received_rows:
			# What ERPNext booked for the received lots, plus the part still to come at the line's price.
			received_value = sum(flt(r.base_net_amount) for r in received_rows)
			still_to_come = max(flt(row.qty) - flt(row.received_qty), 0)
			row.valeur_mad = flt(
				received_value + still_to_come * flt(row.rate) * flt(row.exchange_rate),
				row.precision("valeur_mad"),
			)
		item = items.get(row.item_code)
		unit_weight = unit_weight_kg(item.weight_per_unit, item.weight_uom) if item else 0
		unit_volume = flt(item.volume_par_unite) if item else 0
		if item and row.source_colisage == FROM_ITEM:
			# A figure that no longer matches the item card was typed by the user: keep it.
			weight_precision, volume_precision = row.precision("poids_kg"), row.precision("volume_m3")
			if flt(row.poids_kg, weight_precision) != flt(
				unit_weight * previous_stock_qty, weight_precision
			) or flt(row.volume_m3, volume_precision) != flt(
				unit_volume * previous_stock_qty, volume_precision
			):
				row.source_colisage = FROM_LIST
		row.poids_kg, row.volume_m3, row.source_colisage = packing_values(
			row.source_colisage,
			row.poids_kg,
			row.volume_m3,
			row.stock_qty,
			unit_weight,
			unit_volume,
		)
		row.poids_kg = flt(row.poids_kg, row.precision("poids_kg"))
		row.volume_m3 = flt(row.volume_m3, row.precision("volume_m3"))
		split_packing_over_receptions(doc, row)


def split_packing_over_receptions(doc, row) -> None:
	"""Weight and volume of each reception row: its share of the line's figures.

	The rounding leftover goes on the last row, so the rows of a fully received line add up to the
	line's figure exactly (a partly received line adds up to the received share).
	"""
	received_rows = [
		r for r in doc.get("receptions") or [] if r.purchase_order_item == row.purchase_order_item
	]
	if not row.purchase_order_item or not received_rows:
		return
	for field in ("poids_kg", "volume_m3"):
		precision = received_rows[0].precision(field)
		total_stock_qty = flt(row.stock_qty)
		share = sum(flt(r.stock_qty) for r in received_rows) / total_stock_qty if total_stock_qty else 0
		target = flt(flt(row.get(field)) * share, precision)
		given = 0.0
		for received in received_rows[:-1]:
			part = flt(
				flt(row.get(field)) * flt(received.stock_qty) / total_stock_qty if total_stock_qty else 0,
				precision,
			)
			received.set(field, part)
			given += part
		received_rows[-1].set(field, flt(target - given, precision))


def set_totals(doc) -> None:
	doc.total_valeur_mad = flt(
		sum(flt(row.valeur_mad) for row in doc.articles), doc.precision("total_valeur_mad")
	)
	doc.total_poids_kg = flt(sum(flt(row.poids_kg) for row in doc.articles), doc.precision("total_poids_kg"))
	doc.total_volume_m3 = flt(
		sum(flt(row.volume_m3) for row in doc.articles), doc.precision("total_volume_m3")
	)


def status_of(doc) -> str:
	rows = doc.articles
	all_received = bool(rows) and all(flt(row.received_qty, 6) >= flt(row.qty, 6) for row in rows)
	return compute_status(
		bool(rows),
		bool(doc.date_depart_reelle),
		bool(doc.date_arrivee_reelle),
		all_received,
		bool(doc.couts_finalises),
		doc.status,
	)


def available_qty(po_items: list[str], exclude_dossier: str | None = None) -> dict[str, float]:
	"""Quantity of each purchase order line that no Dossier has taken yet.

	Received outside any Dossier counts as taken; a Dossier line counts in full, received or not (a
	row whose received quantity exceeds its quantity counts the received quantity).
	`exclude_dossier` leaves one Dossier's own lines out, to check that Dossier on save.
	"""
	if not po_items:
		return {}
	order_rows = frappe.get_all(
		"Purchase Order Item",
		filters={"name": ("in", po_items)},
		fields=["name", "qty", "received_qty"],
	)
	dossier_rows = frappe.get_all(
		"Dossier Importation Article",
		filters={"purchase_order_item": ("in", po_items)},
		fields=["parent", "purchase_order_item", "qty", "received_qty"],
	)
	result = {}
	for order_row in order_rows:
		mine = [r for r in dossier_rows if r.purchase_order_item == order_row.name]
		received_in_dossiers = sum(flt(r.received_qty) for r in mine)
		taken = sum(max(flt(r.qty), flt(r.received_qty)) for r in mine if r.parent != exclude_dossier)
		received_outside = max(0, flt(order_row.received_qty) - received_in_dossiers)
		result[order_row.name] = flt(flt(order_row.qty) - received_outside - taken, 6)
	return result


def check_stock_items(po_items: list[str]) -> None:
	"""Only stock items enter a Dossier (owner decision 2026-11-28): services and fixed assets do not.

	The item is read from the purchase order line itself. Equipment for the company's own use is
	bought outside the Dossier, so its cost never lands in the stock value.
	"""
	if not po_items:
		return
	line = frappe.qb.DocType("Purchase Order Item")
	item = frappe.qb.DocType("Item")
	refused = sorted(
		{
			row.item_code
			for row in (
				frappe.qb.from_(line)
				.join(item)
				.on(line.item_code == item.name)
				.select(line.item_code, item.is_stock_item, item.is_fixed_asset)
				.where(line.name.isin(po_items))
				.run(as_dict=True)
			)
			if not row.is_stock_item or row.is_fixed_asset
		}
	)
	if refused:
		frappe.throw(
			_(
				"Seuls les articles stockés entrent dans un dossier : {0} est un service ou une immobilisation, à acheter hors dossier."
			).format(", ".join(frappe.bold(code) for code in refused)),
			title=_("Article non stocké"),
		)


def check_lines(doc) -> None:
	"""Every row has an order line of the company and a sound quantity; no order line is over-allocated.

	The `from_linked_document` flag skips all of these user guards (company, parent order, quantities,
	over-allocation): the refresh changes only figures taken from submitted receipts (received
	quantity, last receipt, exchange rate), which ERPNext already checks against the order, and it
	must not block a receipt from being submitted or cancelled.
	"""
	if doc.flags.get("from_linked_document"):
		return
	for row in doc.articles:
		code = frappe.bold(row.item_code or "?")
		if not row.purchase_order_item:
			frappe.throw(
				_("Ligne {0} : une ligne de commande est requise (article {1}).").format(row.idx, code)
			)
		if flt(row.qty) <= 0:
			frappe.throw(_("Ligne {0} : la quantité doit être positive (article {1}).").format(row.idx, code))
		if flt(row.qty, 6) < flt(row.received_qty, 6):
			frappe.throw(
				_("Ligne {0} : la quantité est inférieure à la quantité reçue (article {1}).").format(
					row.idx, code
				)
			)
	rows = list(doc.articles)
	if not rows:
		return
	first_row = {}
	for row in rows:
		if row.purchase_order_item in first_row:
			frappe.throw(
				_("La ligne de commande {0} (article {1}) figure sur les lignes {2} et {3}.").format(
					frappe.bold(row.purchase_order_item),
					frappe.bold(row.item_code or "?"),
					first_row[row.purchase_order_item].idx,
					row.idx,
				)
			)
		first_row[row.purchase_order_item] = row
	parents = dict(
		frappe.get_all(
			"Purchase Order Item",
			filters={"name": ("in", list({row.purchase_order_item for row in rows}))},
			fields=["name", "parent"],
			as_list=True,
		)
	)
	orders = {
		order.name: order
		for order in frappe.get_all(
			"Purchase Order",
			filters={"name": ("in", list(set(parents.values())))},
			fields=["name", "company", "docstatus"],
		)
	}
	wanted: dict[str, float] = {}
	for row in rows:
		real_order = parents.get(row.purchase_order_item)
		if not real_order:
			frappe.throw(
				_("Ligne {0} : la ligne de commande {1} n'existe pas.").format(
					row.idx, frappe.bold(row.purchase_order_item)
				)
			)
		if row.purchase_order != real_order:
			frappe.throw(
				_("Ligne {0} : la ligne de commande {1} appartient à la commande {2}, pas à {3}.").format(
					row.idx,
					frappe.bold(row.purchase_order_item),
					frappe.bold(real_order),
					frappe.bold(row.purchase_order),
				)
			)
		order = orders[real_order]
		if order.company != doc.company:
			frappe.throw(
				_("Ligne {0} : la commande {1} n'appartient pas à la société {2}.").format(
					row.idx, frappe.bold(real_order), frappe.bold(doc.company)
				)
			)
		if order.docstatus != 1:
			frappe.throw(
				_("Ligne {0} : la commande {1} n'est pas validée.").format(row.idx, frappe.bold(real_order))
			)
		wanted[row.purchase_order_item] = wanted.get(row.purchase_order_item, 0) + flt(row.qty)
	# a line already in the Dossier stays even if its item card changed since (the voucher skips it)
	before = None if doc.is_new() else doc.get_doc_before_save()
	held = {row.purchase_order_item for row in before.articles} if before else set()
	check_stock_items([po_item for po_item in wanted if po_item not in held])
	left = available_qty(list(wanted), exclude_dossier=None if doc.is_new() else doc.name)
	for po_item, qty in wanted.items():
		if flt(qty, 6) > flt(left.get(po_item, 0), 6):
			row = first_row[po_item]
			frappe.throw(
				_(
					"La quantité de l'article {0} sur la commande {1} dépasse ce qui reste à expédier ({2})."
				).format(
					frappe.bold(row.item_code or "?"),
					frappe.bold(row.purchase_order),
					frappe.format_value(
						flt(left.get(po_item, 0), row.precision("qty")), row.meta.get_field("qty")
					),
				)
			)
