"""Dossier Importation: landed cost per stock unit and suggested selling prices (CHW-106).

Estimate: the best known amount of each cost line (the actual when invoiced, else the estimate)
split over the item lines with the split engine. Actual: what ERPNext posted into stock for each
received row, read from its Purchase Receipt Item once a voucher of the Dossier is submitted.
The formula and a worked example are in docs/plans/2026-11-28-dossier-importation-pr3.md.
"""

import frappe
from frappe.utils import flt

from trade_import.dossier import costs, rules, split


def prepare_costing(doc) -> None:
	"""Cost share and landed cost per stock unit of each item line, and one costing row per item. Every save."""
	estimated = _estimated_shares(doc)
	posted = _posted_rows(doc)
	for row in doc.articles:
		row.part_frais_estimee = flt(
			estimated.get(row.purchase_order_item, 0), row.precision("part_frais_estimee")
		)
		row.cout_revient_estime = rules.landed_unit_cost(
			row.valeur_mad, row.part_frais_estimee, row.stock_qty, row.precision("cout_revient_estime")
		)
		mine = [entry for entry in posted if entry.purchase_order_item == row.purchase_order_item]
		row.part_frais_reelle = flt(sum(entry.charges for entry in mine), row.precision("part_frais_reelle"))
		row.cout_revient_reel = (
			rules.landed_unit_cost(
				sum(entry.goods for entry in mine),
				row.part_frais_reelle,
				sum(entry.stock_qty for entry in mine),
				row.precision("cout_revient_reel"),
			)
			if mine
			else 0
		)
	_set_item_rows(doc, posted)


def _split_or_none(basis: list[dict], amount: float, method: str, precision: int) -> dict | None:
	"""The engine's shares, or None when it cannot split: an estimate never blocks a save."""
	try:
		return split.split_amount(basis, amount, method, precision)
	except split.SplitError:
		return None


def _estimated_shares(doc) -> dict[str, float]:
	"""Purchase order item -> its share of every cost line's best known amount."""
	basis = [
		{
			"key": row.purchase_order_item,
			"valeur": flt(row.valeur_mad),
			"quantite": flt(row.stock_qty),
			"poids": flt(row.poids_kg),
			"volume": flt(row.volume_m3),
		}
		for row in doc.articles
		if row.purchase_order_item and flt(row.stock_qty) > 0
	]
	shares = {entry["key"]: 0.0 for entry in basis}
	if not basis:
		return shares
	precision = frappe.get_precision("Dossier Importation Article", "part_frais_estimee")
	for line in doc.get("frais") or []:
		amount = flt(line.montant_reel) or flt(line.montant_estime)
		if not amount:
			continue
		# percentage and manual splits are keyed by received rows: the estimate goes by value
		method = line.methode if line.methode in rules.BASIS_METHODS else rules.METHOD_VALUE
		line_shares = _split_or_none(basis, amount, method, precision)
		if line_shares is None and method != rules.METHOD_VALUE:
			line_shares = _split_or_none(basis, amount, rules.METHOD_VALUE, precision)
		for key, share in (line_shares or {}).items():
			shares[key] += share
	return shares


def _posted_rows(doc) -> list[frappe._dict]:
	"""What ERPNext posted into stock for each received stock row, once a voucher of the Dossier is submitted.

	goods = base_net_amount + amount_difference_with_purchase_invoice; charges = item_tax_amount
	(the receipt's own valuation charges) + landed_cost_voucher_amount (ERPNext keeps it equal to
	the applicable charges of the submitted vouchers on the row). goods + charges is the row's
	valuation_rate x stock_qty.
	"""
	if doc.is_new() or not costs._has_submitted_voucher(doc.name):
		return []
	rows = {row.purchase_receipt_item: row for row in costs.stock_reception_lines(doc)}
	if not rows:
		return []
	receipt = frappe.qb.DocType("Purchase Receipt")
	item = frappe.qb.DocType("Purchase Receipt Item")
	entries = (
		frappe.qb.from_(item)
		.join(receipt)
		.on(item.parent == receipt.name)
		.select(
			item.name,
			item.item_code,
			item.stock_qty,
			item.base_net_amount,
			item.item_tax_amount,
			item.landed_cost_voucher_amount,
			item.amount_difference_with_purchase_invoice,
		)
		.where(item.name.isin(list(rows)) & (receipt.docstatus == 1))
		.run(as_dict=True)
	)
	return [
		frappe._dict(
			purchase_order_item=rows[entry.name].purchase_order_item,
			item_code=entry.item_code,
			stock_qty=flt(entry.stock_qty),
			goods=flt(entry.base_net_amount) + flt(entry.amount_difference_with_purchase_invoice),
			charges=flt(entry.item_tax_amount) + flt(entry.landed_cost_voucher_amount),
		)
		for entry in entries
	]


def _set_item_rows(doc, posted: list[frappe._dict]) -> None:
	"""One costing row per item: the actual from `posted` when there is one, else its lines' estimate."""
	codes = list(dict.fromkeys(row.item_code for row in doc.articles if row.item_code))
	items = (
		{
			item.name: item
			for item in frappe.get_all(
				"Item", filters={"name": ("in", codes)}, fields=["name", "item_name", "stock_uom"]
			)
		}
		if codes
		else {}
	)
	receptions = doc.get("receptions") or []
	receipts = list({row.purchase_receipt for row in receptions if row.purchase_receipt})
	dates = (
		dict(
			frappe.get_all(
				"Purchase Receipt",
				filters={"name": ("in", receipts)},
				fields=["name", "posting_date"],
				as_list=True,
			)
		)
		if receipts
		else {}
	)
	doc.set("prix", [])
	for code in codes:
		actual = [entry for entry in posted if entry.item_code == code]
		if actual:
			qty = sum(entry.stock_qty for entry in actual)
			goods = sum(entry.goods for entry in actual)
			charges = sum(entry.charges for entry in actual)
			source = rules.SOURCE_ACTUAL
		else:
			lines = [row for row in doc.articles if row.item_code == code]
			qty = sum(flt(row.stock_qty) for row in lines)
			goods = sum(flt(row.valeur_mad) for row in lines)
			charges = sum(flt(row.part_frais_estimee) for row in lines)
			source = rules.SOURCE_ESTIMATE
		received = [
			dates[row.purchase_receipt]
			for row in receptions
			if row.item_code == code and row.purchase_receipt in dates
		]
		item = items.get(code) or frappe._dict()
		row = doc.append(
			"prix",
			{
				"item_code": code,
				"item_name": item.item_name,
				"stock_uom": item.stock_uom,
				"source_cout": source,
				"date_reception": max(received) if received else None,
			},
		)
		row.stock_qty = flt(qty, row.precision("stock_qty"))
		row.valeur_marchandises = flt(goods, row.precision("valeur_marchandises"))
		row.frais = flt(charges, row.precision("frais"))
		row.cout_unitaire = rules.landed_unit_cost(
			row.valeur_marchandises, row.frais, row.stock_qty, row.precision("cout_unitaire")
		)
