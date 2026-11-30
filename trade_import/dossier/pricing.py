"""Dossier Importation: landed cost per stock unit and suggested selling prices (CHW-106).

Estimate: the larger of two bases, compared on sums per item line and per item, never row by row.
Posted basis: what ERPNext holds in stock for each received row (`valuation_rate` x `stock_qty`), or
the order value of what is still to receive, plus the share of what the Dossier has not posted yet:
for each cost line its best known amount (the actual when invoiced, else the estimate) less what
its vouchers posted. Full basis: each row's goods value (receipt value plus the goods invoice
difference), its own valuation charges and what vouchers made outside the Dossier put on it (they
stay in stock through a cancel and redo of the Dossier's vouchers), plus its share of every cost
line at its best known amount. Both split as the voucher splits. So the estimate never falls below
the stock value and never misses a cost (a lot received after a voucher missed its costs: the full
basis has them). Actual: what ERPNext posted into stock for each received row, read from its
Purchase Receipt Item once a voucher of the Dossier is submitted. An item's unit cost is the actual
("Réel") only when it is complete and no lot of the Dossier missed a voucher, else "Estimé": see
`_is_complete` and `_set_item_rows`. The formula and a worked example are in
docs/plans/2026-11-28-dossier-importation-pr3.md.
"""

import json
from datetime import date

import frappe
from frappe import _
from frappe.query_builder.functions import IfNull
from frappe.utils import add_days, cint, flt, formatdate, get_datetime, getdate

from trade_import.dossier import access, costs, rules, split

# The figures of a costing row, all set by the server on every save.
PRICE_FIELDS = (
	"item_name",
	"stock_uom",
	"stock_qty",
	"valeur_marchandises",
	"frais",
	"cout_unitaire",
	"source_cout",
	"date_reception",
	"remarque",
)


def prepare_costing(doc) -> None:
	"""Cost share and landed cost per stock unit of each item line, and one costing row per item. Every save.

	Only the items that take costs (`costs.costed_items`, the voucher's rule) get a share and a
	costing row; any other line held by the Dossier keeps zero figures.
	"""
	costed = costs.costed_items(row.item_code for row in doc.articles)
	received, posted = _received_rows(doc)
	estimates = _line_estimates(doc, _costed_lines(doc, costed), received)
	nothing_pending = _nothing_pending(doc)
	for row in doc.articles:
		estimate = estimates.get(row.purchase_order_item) if row.item_code in costed else None
		row.part_frais_estimee = flt(estimate.charges if estimate else 0, row.precision("part_frais_estimee"))
		row.cout_revient_estime = (
			rules.landed_unit_cost(
				estimate.goods,
				row.part_frais_estimee,
				estimate.stock_qty,
				row.precision("cout_revient_estime"),
			)
			if estimate
			else 0
		)
		mine = [entry for entry in posted if entry.purchase_order_item == row.purchase_order_item]
		if not nothing_pending or not all(entry.covered for entry in mine):
			# a cost not posted yet, or a lot not covered by every voucher (it has not got every cost):
			# no figure that reads as final
			mine = []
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
	_set_item_rows(doc, costed, estimates, posted, nothing_pending)


def _costed_lines(doc, costed: set[str]) -> dict[str, object]:
	"""Purchase order item -> the costed item line, for each line with an order line and a quantity."""
	received: dict[str, float] = {}
	for rec in doc.get("receptions") or []:
		received[rec.purchase_order_item] = received.get(rec.purchase_order_item, 0) + flt(rec.stock_qty)
	lines = {}
	for row in doc.articles:
		if not row.purchase_order_item or row.item_code not in costed:
			continue
		if flt(max(flt(row.stock_qty), received.get(row.purchase_order_item, 0)), 6) <= 0:
			continue
		lines[row.purchase_order_item] = row
	return lines


def _split_or_none(
	rows: list[dict], amount: float, method: str, precision: int, repartition: dict | None = None
) -> dict | None:
	"""The engine's shares, or None when it cannot split: an estimate never blocks a save."""
	try:
		return split.split_amount(rows, amount, method, precision, repartition)
	except split.SplitError:
		return None


def _repartition(line) -> dict[str, float] | None:
	"""The hand-made split of a cost line (received row -> percentage or amount); None when unset or unreadable."""
	try:
		values = json.loads(line.get("repartition") or "null")
	except ValueError:
		return None
	if not isinstance(values, dict):
		return None
	return {key: flt(value) for key, value in values.items()}


def _best(line) -> float:
	"""The best known amount of a cost line: the actual (invoiced) one, else the estimate of a cost not invoiced yet."""
	precision = line.precision("montant_reel")
	return flt(line.montant_reel, precision) or flt(line.montant_estime, line.precision("montant_estime"))


def _not_posted(line) -> float:
	"""What the Dossier has not posted yet of a cost line: its best known amount less what vouchers posted.

	It is below zero after a credit note no voucher has posted yet.
	"""
	precision = line.precision("montant_reel")
	return flt(_best(line) - flt(line.montant_comptabilise, precision), precision)


def _shares(doc, parts: list[frappe._dict], amount_of) -> dict[str, float]:
	"""Part key -> its share of `amount_of(line)` (`_not_posted` or `_best`), cost line by cost line.

	As the voucher splits it (`costs._split_by_type`): the line's method, a hand-made split
	included, over the received rows valued as the voucher values them, at the voucher's precision.
	So a voucher posting these amounts gives the same figures. A hand-made split is keyed by
	received rows: with a part still to receive it cannot apply. It, and any split error, falls back
	to value; a line that still cannot be split is skipped.
	"""
	shares = {part.key: 0.0 for part in parts}
	if not parts:
		return shares
	precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
	for line in doc.get("frais") or []:
		amount = amount_of(line)
		if not amount:
			continue
		if line.methode in rules.BASIS_METHODS:
			line_shares = _split_or_none(parts, amount, line.methode, precision)
		else:
			repartition = _repartition(line)
			line_shares = (
				_split_or_none(parts, amount, line.methode, precision, repartition) if repartition else None
			)
		if line_shares is None and line.methode != rules.METHOD_VALUE:
			line_shares = _split_or_none(parts, amount, rules.METHOD_VALUE, precision)
		for key, share in (line_shares or {}).items():
			shares[key] += share
	return shares


def _line_estimates(doc, lines: dict[str, object], received: list[frappe._dict]) -> dict[str, frappe._dict]:
	"""Purchase order item -> the estimate of a costed item line: stock qty, both bases, and the larger one.

	The parts are the line's received rows (`_received_rows`) and the part still to receive, at its
	order value (`valeur_mad` less the received rows) with its share of the line's weight and volume.
	`posted`: each received row at what ERPNext holds for it in stock (its goods, its own charges,
	the goods invoice difference and every submitted voucher), plus each part's share of what the
	Dossier has not posted yet. `full`: each received row at its goods value and the charges a redo
	keeps (`full_charges`: its own, and those of vouchers made outside the Dossier), plus each
	part's share of every cost line at its best known amount. `goods` and `charges` are the larger
	basis of the line (`_larger_basis`); the item row compares the sums of its lines' bases, not the
	lines' figures, so the lines of an item can add up to a few cents more than its costing row.
	"""
	value_precision = frappe.get_precision("Dossier Importation Article", "valeur_mad")
	by_line: dict[str, list[frappe._dict]] = {}
	for entry in received:
		by_line.setdefault(entry.purchase_order_item, []).append(entry)
	to_receive = []
	for key, row in lines.items():
		mine = by_line.get(key, [])
		qty = flt(flt(row.stock_qty) - sum(entry.quantite for entry in mine), 6)
		if qty <= 0:
			continue
		value = max(flt(flt(row.valeur_mad) - sum(entry.valeur for entry in mine), value_precision), 0)
		to_receive.append(
			frappe._dict(
				key=key,
				purchase_order_item=key,
				stock_qty=qty,
				goods=value,
				charges=0.0,
				full_goods=value,
				full_charges=0.0,
				valeur=value,
				quantite=qty,
				poids=max(flt(row.poids_kg) - sum(entry.poids for entry in mine), 0),
				volume=max(flt(row.volume_m3) - sum(entry.volume for entry in mine), 0),
			)
		)
	parts = received + to_receive
	pending = _shares(doc, parts, _not_posted)
	full = _shares(doc, parts, _best)
	estimates: dict[str, frappe._dict] = {}
	for part in parts:
		if part.purchase_order_item not in lines:
			continue
		estimate = estimates.setdefault(
			part.purchase_order_item,
			frappe._dict(
				stock_qty=0.0,
				posted=frappe._dict(goods=0.0, charges=0.0),
				full=frappe._dict(goods=0.0, charges=0.0),
			),
		)
		estimate.stock_qty += part.stock_qty
		estimate.posted.goods += part.goods
		estimate.posted.charges += part.charges + pending[part.key]
		estimate.full.goods += part.full_goods
		estimate.full.charges += part.full_charges + full[part.key]
	for estimate in estimates.values():
		estimate.update(_larger_basis([estimate]))
	return estimates


def _larger_basis(estimates: list[frappe._dict]) -> frappe._dict:
	"""The goods and charges of the larger of the two bases, summed over `estimates` (`_line_estimates`).

	Compared on the sums, never part by part: a lot received after a voucher takes, in the full
	split, part of what the voucher gave the other rows, and those rows still hold it in stock;
	taking each row's larger figure would count that share twice. A tie keeps the posted basis.
	"""
	precision = frappe.get_precision("Purchase Receipt Item", "base_net_amount")
	totals = {}
	for basis in ("posted", "full"):
		goods = sum(estimate[basis].goods for estimate in estimates)
		charges = sum(estimate[basis].charges for estimate in estimates)
		totals[basis] = frappe._dict(goods=goods, charges=charges, total=flt(goods + charges, precision))
	chosen = totals["full"] if totals["full"].total > totals["posted"].total else totals["posted"]
	return frappe._dict(goods=chosen.goods, charges=chosen.charges)


def _received_rows(doc) -> tuple[list[frappe._dict], list[frappe._dict]]:
	"""(every received costed row with what ERPNext holds for it in stock, the actual rows).

	ERPNext's own figure, so every case it handles is right (rejected quantity, invoice rate
	difference, rounding): total = valuation_rate x stock_qty, rounded to the currency, the value the
	row is in stock at; charges = item_tax_amount (the receipt's own valuation charges) +
	landed_cost_voucher_amount (ERPNext keeps it equal to the applicable charges of the submitted
	vouchers on the row, a voucher made outside the Dossier included); goods = total - charges. For
	the full basis of the estimate: full_goods = the receipt value (`base_net_amount`) +
	amount_difference_with_purchase_invoice (the goods invoice difference), full_charges =
	item_tax_amount + what vouchers made outside the Dossier put on the row
	(landed_cost_voucher_amount less the applicable charges of this Dossier's submitted vouchers on
	it), the charges that stay in stock when the Dossier's vouchers are cancelled and made again.
	Each row also carries the figures the voucher splits on
	(`costs._stock_reception_rows`), in the voucher's order (the Dossier's received rows), so a tied
	remainder of a split goes to the same row.

	The actual rows are the same rows once a voucher of the Dossier is submitted, none before.
	`covered`: every submitted voucher of this Dossier lists the row. A row listed by a later voucher
	only (a lot received after the first one) never got the earlier vouchers' costs. A voucher of
	the Dossier lists every received stock row, a row with a zero share included (`costs._voucher_plan`
	keys the shares by every row), so a zero share does not leave a row uncovered.
	"""
	if doc.is_new():
		return [], []
	rows = {row.purchase_receipt_item: row for row in costs.stock_reception_lines(doc)}
	if not rows:
		return [], []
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
			item.valuation_rate,
			item.item_tax_amount,
			item.landed_cost_voucher_amount,
			item.amount_difference_with_purchase_invoice,
		)
		.where(item.name.isin(list(rows)) & (receipt.docstatus == 1))
		.run(as_dict=True)
	)
	vouchers = set(
		frappe.get_all(
			"Landed Cost Voucher", filters={"dossier_importation": doc.name, "docstatus": 1}, pluck="name"
		)
	)
	listed: dict[str, set[str]] = {}
	charged: dict[str, float] = {}  # row -> the applicable charges of this Dossier's submitted vouchers
	if vouchers:
		voucher = frappe.qb.DocType("Landed Cost Voucher")
		voucher_item = frappe.qb.DocType("Landed Cost Item")
		for entry in (
			frappe.qb.from_(voucher_item)
			.join(voucher)
			.on(voucher_item.parent == voucher.name)
			.select(
				voucher_item.purchase_receipt_item,
				voucher_item.applicable_charges,
				voucher.name.as_("voucher"),
			)
			.where(
				(voucher.docstatus == 1)
				& (voucher.dossier_importation == doc.name)
				& (voucher_item.purchase_receipt_item.isin(list(rows)))
			)
			.run(as_dict=True)
		):
			listed.setdefault(entry.purchase_receipt_item, set()).add(entry.voucher)
			charged[entry.purchase_receipt_item] = charged.get(entry.purchase_receipt_item, 0) + flt(
				entry.applicable_charges
			)
	precision = frappe.get_precision("Purchase Receipt Item", "base_net_amount")
	received = []
	by_name = {entry.name: entry for entry in entries}
	for name, row in rows.items():
		entry = by_name.get(name)
		if not entry:
			continue
		total = flt(flt(entry.valuation_rate) * flt(entry.stock_qty), precision)
		own_charges = flt(entry.item_tax_amount, precision)
		charges = flt(own_charges + flt(entry.landed_cost_voucher_amount), precision)
		# what vouchers made outside the Dossier put on the row: a redo of the Dossier's keeps it
		outside = flt(flt(entry.landed_cost_voucher_amount) - charged.get(entry.name, 0), precision)
		received.append(
			frappe._dict(
				key=entry.name,
				purchase_order_item=row.purchase_order_item,
				item_code=entry.item_code,
				stock_qty=flt(entry.stock_qty),
				goods=flt(total - charges, precision),
				charges=charges,
				full_goods=flt(
					flt(row.base_net_amount) + flt(entry.amount_difference_with_purchase_invoice), precision
				),
				full_charges=flt(own_charges + outside, precision),
				covered=listed.get(entry.name, set()) == vouchers,
				valeur=flt(row.base_net_amount),
				quantite=flt(row.stock_qty),
				poids=flt(row.poids_kg),
				volume=flt(row.volume_m3),
			)
		)
	return received, received if vouchers else []


def _nothing_pending(doc, expected_costs: bool = True) -> bool:
	"""No cost line of the Dossier is pending.

	A line is pending when its actual amount is not posted in full (`montant_reel` differs from
	`montant_comptabilise` at the field precision), or when it expects a cost (an estimate above
	zero) that is not invoiced yet. To drop an expected cost that will never come, the user sets its
	estimate to zero. With `expected_costs` False, an expected cost does not count as pending.
	"""
	for line in doc.get("frais") or []:
		precision = line.precision("montant_reel")
		actual = flt(line.montant_reel, precision)
		if actual != flt(line.montant_comptabilise, precision):
			return False
		if expected_costs and not actual and flt(line.montant_estime, line.precision("montant_estime")) > 0:
			return False
	return True


def _is_complete(lines: list, posted: list[frappe._dict], nothing_pending: bool) -> bool:
	"""An item's actual cost is complete, so it is the one to price from ("Réel").

	Nothing is pending on the Dossier's cost lines (`_nothing_pending`), every item line of the item
	is fully received, and every received row of it is covered by every submitted voucher of the
	Dossier (`_received_rows`). A lot received after a voucher, a cost invoice not yet posted or an
	expected cost not invoiced yet leaves the item on its estimate. A lot of another item received
	after a voucher leaves it "Estimé" too, on this figure (`_set_item_rows`).
	"""
	if not nothing_pending or not posted:
		return False
	if any(flt(line.received_qty, 6) < flt(line.qty, 6) for line in lines):
		return False
	return all(entry.covered for entry in posted)


def _remark(lines: list, posted: list[frappe._dict], only_expected: bool, late: bool) -> str | None:
	"""Why an item stays "Estimé", when the user can act on it; None otherwise.

	`late`: a received row of the Dossier, of any item, is not covered by every voucher of the
	Dossier: only one voucher spreading every cost over every row values that lot right, and it
	moves every item's share. Else, when the expected costs not invoiced yet are all that keeps the
	item from "Réel": zero the estimate of a cost that will not come.
	"""
	if late:
		return _(
			"Un lot reçu après le bon de coût d'achat n'a pas reçu tous les frais : annulez les bons et finalisez à nouveau."
		)
	if only_expected and _is_complete(lines, posted, True):
		return _("Un frais estimé n'a pas encore de facture : mettez son estimation à 0 s'il ne viendra pas.")
	return None


def _set_item_rows(
	doc, costed: set[str], estimates: dict, posted: list[frappe._dict], nothing_pending: bool
) -> None:
	"""One costing row per costed item, updated in place (keyed by item); a row of no costed item is dropped.

	The actual from `posted` when it is complete, else the estimate: the larger of the sums of its
	lines' two bases (`_line_estimates`, `_larger_basis`). While a received row of the Dossier is not
	covered by every voucher (a lot received after one), every item is "Estimé" with the late-lot
	hint: the redo it needs spreads every cost again. An item complete on its own rows keeps its
	actual figure (what is in stock), only its source and hint change. A row whose figures did not
	change is left as it is, so a save without change writes no new Version. An item held on its
	estimate by something the user can fix gets a hint (`remarque`, see `_remark`).
	"""
	codes = list(dict.fromkeys(row.item_code for row in doc.articles if row.item_code in costed))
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
	receptions = [row for row in doc.get("receptions") or [] if row.item_code in costed]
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
	# only expected costs not invoiced yet are pending: an item they alone hold gets a hint
	only_expected = not nothing_pending and _nothing_pending(doc, expected_costs=False)
	existing: dict[str, object] = {}
	for row in doc.get("prix") or []:
		existing.setdefault(row.item_code, row)  # a second or hand-added row of an item is dropped
	late = any(not entry.covered for entry in posted)
	kept = []
	for code in codes:
		lines = [row for row in doc.articles if row.item_code == code]
		actual = [entry for entry in posted if entry.item_code == code]
		if _is_complete(lines, actual, nothing_pending):
			qty = sum(entry.stock_qty for entry in actual)
			goods = sum(entry.goods for entry in actual)
			charges = sum(entry.charges for entry in actual)
			source = rules.SOURCE_ESTIMATE if late else rules.SOURCE_ACTUAL
		else:
			# the larger basis over all the item's parts, not the sum of its lines' larger figures
			estimated = [
				estimates[row.purchase_order_item] for row in lines if row.purchase_order_item in estimates
			]
			qty = sum(estimate.stock_qty for estimate in estimated)
			larger = _larger_basis(estimated)
			goods, charges = larger.goods, larger.charges
			source = rules.SOURCE_ESTIMATE
		received = [
			dates[row.purchase_receipt]
			for row in receptions
			if row.item_code == code and row.purchase_receipt in dates
		]
		row = existing.get(code)
		if row is None:
			row = doc.append("prix", {"item_code": code})
		item = items.get(code) or frappe._dict()
		values = {
			"item_name": item.item_name,
			"stock_uom": item.stock_uom,
			"stock_qty": flt(qty, row.precision("stock_qty")),
			"valeur_marchandises": flt(goods, row.precision("valeur_marchandises")),
			"frais": flt(charges, row.precision("frais")),
			"source_cout": source,
			"date_reception": max(received) if received else None,
			"remarque": _remark(lines, actual, only_expected, late),
		}
		values["cout_unitaire"] = rules.landed_unit_cost(
			values["valeur_marchandises"],
			values["frais"],
			values["stock_qty"],
			row.precision("cout_unitaire"),
		)
		for field in PRICE_FIELDS:
			if row.get(field) != values[field]:
				row.set(field, values[field])
		kept.append(row)
	doc.set("prix", kept)
	for idx, row in enumerate(kept, 1):
		row.idx = idx


def price_list_problem(price_list: str, company: str | None) -> str | None:
	"""Why a price list cannot take the Dossier's suggested prices, in French; None when it can.

	Without a company (the settings' default list) the currency is not checked.
	"""
	values = frappe.db.get_value(
		"Price List", price_list, ["currency", "selling", "enabled", "price_not_uom_dependent"], as_dict=True
	)
	name = frappe.bold(price_list)
	if not values:
		return _("La liste de prix {0} n'existe pas.").format(name)
	if not values.selling:
		return _("La liste de prix {0} n'est pas une liste de vente.").format(name)
	if not values.enabled:
		return _("La liste de prix {0} est désactivée.").format(name)
	if values.price_not_uom_dependent:
		# ERPNext would sell a box of 12 at the price of one stock unit
		return _(
			"La liste de prix {0} a « Prix non dépendant de l'UdM » coché : un prix par unité de stock y serait appliqué tel quel à un carton. Choisissez une autre liste."
		).format(name)
	if not company:
		return None
	currency = frappe.get_cached_value("Company", company, "default_currency")
	if values.currency != currency:
		return _(
			"La liste de prix {0} est en {1} : choisissez une liste de prix en {2}, la devise de la société."
		).format(name, values.currency, currency)
	return None


def apply_pricing_defaults(doc) -> None:
	"""Before a Dossier is inserted: the settings' markup when none is set, and the settings' list.

	Only an unset markup (None) takes the default: a typed 0 % stays 0 %. The list is applied when
	the Dossier has none and it passes `price_list_problem` for the Dossier's company.
	"""
	if doc.get("taux_marge") is None:
		doc.taux_marge = flt(frappe.get_single_value("Trade Import Settings", "taux_marge_defaut"))
	if not doc.get("liste_prix"):
		default = frappe.get_single_value("Trade Import Settings", "liste_prix_vente_defaut")
		if default and not price_list_problem(default, doc.company):
			doc.liste_prix = default


def check_pricing_inputs(doc) -> None:
	"""On a user save: the markup and the price list.

	The list is checked when it is chosen or changed: a list disabled later does not block the
	Dossier's other edits (the price update checks it again).
	"""
	before = None if doc.is_new() else doc.get_doc_before_save()
	if flt(doc.get("taux_marge")) < 0:
		frappe.throw(_("Le taux de marge ne peut pas être négatif."), title=_("Taux de marge"))
	if doc.get("liste_prix") and (
		not before or before.get("liste_prix") != doc.liste_prix or before.company != doc.company
	):
		problem = price_list_problem(doc.liste_prix, doc.company)
		if problem:
			frappe.throw(problem, title=_("Liste de prix"))


def price_precision(currency: str | None) -> int:
	"""The precision of Item Price's rate for `currency`: the suggested price is rounded to it."""
	from frappe.model.meta import get_field_precision

	return get_field_precision(frappe.get_meta("Item Price").get_field("price_list_rate"), currency=currency)


def _list_prices(item_codes: list[str], price_list: str) -> list[frappe._dict]:
	"""The Item Prices of these items on the list that are not tied to a customer, supplier or batch."""
	price = frappe.qb.DocType("Item Price")
	return (
		frappe.qb.from_(price)
		.select(
			price.name,
			price.item_code,
			price.uom,
			price.price_list_rate,
			price.valid_from,
			price.valid_upto,
			price.packing_unit,
			price.modified,
		)
		.where(
			(price.price_list == price_list)
			& price.item_code.isin(list(item_codes))
			& (IfNull(price.customer, "") == "")
			& (IfNull(price.supplier, "") == "")
			& (IfNull(price.batch_no, "") == "")
		)
		.run(as_dict=True)
	)


def _is_stock_unit(row: frappe._dict, stock_uom: str) -> bool:
	"""A price per stock unit, as ERPNext reads it: an empty unit is the stock unit, a packing unit is not."""
	return (row.uom or stock_uom) == stock_uom and not cint(row.packing_unit)


def _in_force(row: frappe._dict, today) -> bool:
	"""The price applies to a sale today."""
	return (not row.valid_from or getdate(row.valid_from) <= today) and (
		not row.valid_upto or getdate(row.valid_upto) >= today
	)


def _in_force_stock_prices(rows: list, stock_uom: str, today) -> list[frappe._dict]:
	"""The stock-unit prices in force today, in ERPNext's order: the first one is what a sale gets.

	The latest `valid_from`, a row with its unit before an empty one, then the last changed.
	"""
	found = [row for row in rows if _is_stock_unit(row, stock_uom) and _in_force(row, today)]
	found.sort(
		key=lambda row: (
			getdate(row.valid_from) if row.valid_from else date.min,
			bool(row.uom),
			row.modified,
		),
		reverse=True,
	)
	return found


def _by_item(rows: list) -> dict[str, list[frappe._dict]]:
	grouped: dict[str, list[frappe._dict]] = {}
	for row in rows:
		grouped.setdefault(row.item_code, []).append(row)
	return grouped


def current_prices(
	stock_uoms: dict[str, str], price_list: str | None, rows: list | None = None
) -> dict[str, frappe._dict]:
	"""Item -> its open-ended Item Price in force today on the list for its stock unit.

	The price the update rewrites. A price for a packing unit, a price with an end date (a promotion,
	an expired price) and a price that starts later are not. When several qualify, ERPNext's order
	(`_in_force_stock_prices`). `rows`: the list's prices already read (`_list_prices`).
	"""
	if not stock_uoms or not price_list:
		return {}
	today = getdate()
	if rows is None:
		rows = _list_prices(list(stock_uoms), price_list)
	found: dict[str, frappe._dict] = {}
	for code, item_rows in _by_item(rows).items():
		for row in _in_force_stock_prices(item_rows, stock_uoms.get(code), today):
			if not row.valid_upto:
				found[code] = row
				break
	return found


def effective_prices(
	stock_uoms: dict[str, str], price_list: str | None, rows: list | None = None
) -> dict[str, frappe._dict]:
	"""Item -> the stock-unit price a sale gets today on the list: ERPNext's pick, a promotion included."""
	if not stock_uoms or not price_list:
		return {}
	today = getdate()
	if rows is None:
		rows = _list_prices(list(stock_uoms), price_list)
	found: dict[str, frappe._dict] = {}
	for code, item_rows in _by_item(rows).items():
		best = _in_force_stock_prices(item_rows, stock_uoms.get(code), today)
		if best:
			found[code] = best[0]
	return found


def set_prices(doc) -> None:
	"""Current and suggested price of each costing row, on the Dossier's price list. Every save.

	Current price = what a sale in the stock unit gets today (`effective_prices`).

	Suggested price = `cout_unitaire` (6 decimals) x (1 + `taux_marge` / 100), only the result
	rounded to the Item Price precision. A field whose value did not change is left as it is.
	"""
	price_list = doc.get("liste_prix")
	currency = (
		frappe.db.get_value("Price List", price_list, "currency") if price_list else None
	) or frappe.get_cached_value("Company", doc.company, "default_currency")
	precision = price_precision(currency)
	current = effective_prices({row.item_code: row.stock_uom for row in doc.get("prix") or []}, price_list)
	for row in doc.get("prix") or []:
		hit = current.get(row.item_code)
		values = {
			"prix_actuel": flt(hit.price_list_rate, precision) if hit else 0,
			"prix_suggere": rules.suggested_price(row.cout_unitaire, doc.get("taux_marge"), precision)
			if flt(row.cout_unitaire) > 0
			else 0,
		}
		for field, value in values.items():
			if flt(row.get(field)) != value:
				row.set(field, value)


def dated_warning(rows: list, stock_uom: str, base: frappe._dict | None, today) -> tuple[str | None, object]:
	"""(warning, start of the new price) for an item, from its price rows on the list.

	Among the stock-unit prices in force, ERPNext sells at the one with the latest `valid_from`.
	Without an open-ended price in force and with a promotion in force, the new price starts the day
	after the last promotion ends, so it does not end it. With one, the update rewrites it and a
	dated price that wins is reported, as is a dated price starting later. The start is None when
	the new price starts today.
	"""
	in_force = _in_force_stock_prices(rows, stock_uom, today)
	messages = []
	start = None
	if base is None:
		ends = [getdate(row.valid_upto) for row in in_force if row.valid_upto]
		if ends:
			start = add_days(max(ends), 1)
			messages.append(
				_(
					"Une promotion est en cours jusqu'au {0} : le nouveau prix s'applique à partir du {1}."
				).format(formatdate(max(ends)), formatdate(start))
			)
	elif in_force and in_force[0].name != base.name and in_force[0].valid_upto:
		messages.append(_("Un prix daté prime jusqu'au {0}.").format(formatdate(in_force[0].valid_upto)))
	later = [
		getdate(row.valid_from)
		for row in rows
		if _is_stock_unit(row, stock_uom) and row.valid_from and getdate(row.valid_from) > today
	]
	if later:
		messages.append(_("Un prix daté le remplace à partir du {0}.").format(formatdate(min(later))))
	return " ".join(messages) or None, start


def other_unit_warnings(
	stock_uoms: dict[str, str], price_list: str | None, rows: list | None = None
) -> dict[str, str]:
	"""Item -> a warning when the list also has a price of it in another unit that has not expired.

	The update leaves that price as it is: ERPNext keeps reading it for a sale in that unit.
	`rows`: the list's prices already read (`_list_prices`).
	"""
	if not stock_uoms or not price_list:
		return {}
	today = getdate()
	units: dict[str, list[str]] = {}
	for row in _list_prices(list(stock_uoms), price_list) if rows is None else rows:
		unit = row.uom or stock_uoms.get(row.item_code)
		if unit == stock_uoms.get(row.item_code) or (row.valid_upto and getdate(row.valid_upto) < today):
			continue
		found = units.setdefault(row.item_code, [])
		if unit not in found:
			found.append(unit)
	return {
		code: _(
			"Un prix existe aussi en {0} sur cette liste : il reste en vigueur pour les ventes en {0}."
		).format(", ".join(sorted(found)))
		for code, found in units.items()
	}


def price_dialog(dossier: str) -> dict:
	"""What the update dialog shows when it opens, read fresh from the stored Dossier.

	The stored costing rows (the dialog builds only from them, never from the form loaded in the
	browser, which another session may have overtaken), the current prices HT, the warnings per item,
	the tax warning, and the Dossier's `modified`, which the update checks (`update_prices`). Read
	on the Dossier is enough: the current prices are on its form already.
	"""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("read")
	stock_uoms = {row.item_code: row.stock_uom for row in doc.get("prix") or []}
	price_list = doc.get("liste_prix")
	rows = _list_prices(list(stock_uoms), price_list) if stock_uoms and price_list else []
	current = effective_prices(stock_uoms, price_list, rows)
	precision = price_precision(frappe.get_cached_value("Company", doc.company, "default_currency"))
	return {
		"rows": [
			{
				"item_code": row.item_code,
				"stock_uom": row.stock_uom,
				"source_cout": row.source_cout,
				"cout_unitaire": flt(row.cout_unitaire),
				"prix_suggere": flt(row.prix_suggere),
				"remarque": row.remarque or None,
			}
			for row in doc.get("prix") or []
		],
		"modified": str(doc.modified),
		"current": {
			code: flt(current[code].price_list_rate, precision) if code in current else 0
			for code in stock_uoms
		},
		"warnings": merge_warnings(
			other_unit_warnings(stock_uoms, price_list, rows),
			_dated_warnings(stock_uoms, price_list, rows),
		),
		"tax_warning": tax_included_warning(doc.company),
	}


def _dated_warnings(stock_uoms: dict[str, str], price_list: str | None, rows: list) -> dict[str, str]:
	"""Item -> the dated-price warning the update would return for it (`dated_warning`)."""
	if not stock_uoms or not price_list:
		return {}
	by_item = _by_item(rows)
	current = current_prices(stock_uoms, price_list, rows)
	today = getdate()
	warnings = {}
	for code, uom in stock_uoms.items():
		warning, _start = dated_warning(by_item.get(code, []), uom, current.get(code), today)
		if warning:
			warnings[code] = warning
	return warnings


def merge_warnings(first: dict[str, str], second: dict[str, str]) -> dict[str, str]:
	"""Item -> its warnings joined, `first` before `second`."""
	merged = dict(first)
	for code, warning in second.items():
		merged[code] = f"{merged[code]} {warning}" if code in merged else warning
	return merged


def tax_included_warning(company: str) -> str | None:
	"""A warning when the company's default sales tax template has a tax included in the price.

	ERPNext would then read the list's prices as including that tax; the suggested prices are HT.
	It reads the company's default Sales Taxes and Charges Template only: a Tax Rule or a POS Profile
	can apply another template, which this does not see.
	"""
	template = frappe.db.get_value(
		"Sales Taxes and Charges Template", {"company": company, "is_default": 1, "disabled": 0}, "name"
	)
	if template and frappe.db.exists(
		"Sales Taxes and Charges",
		{"parenttype": "Sales Taxes and Charges Template", "parent": template, "included_in_print_rate": 1},
	):
		return _("La taxe de vente par défaut est incluse dans le prix : ces prix HT seraient lus TTC.")
	return None


def update_prices(dossier: str, prices: list[dict], modified: str | None = None) -> dict:
	"""Write the ticked prices to the Dossier's selling price list.

	Returns {"item_prices": the Item Price names written, "warnings": `other_unit_warnings` of the
	written items, plus a warning when a dated price wins over the new one or a promotion in force
	moves the start of the new price, see `dated_warning`}.

	Called only from the "Mettre à jour la liste de prix" dialog: no hook or job calls it. `prices`
	holds the ticked rows only, as {"item_code", "rate"}, with the rate the user may have edited.
	`modified` is the Dossier's as the dialog read it (`price_dialog`): a Dossier changed since is
	refused, so a price is never written from a costing another session has moved. The open-ended Item Price in force today for the item and its stock unit (`current_prices`) is
	updated, else one is created from today, or from the day after a promotion in force ends: the
	update never ends a dated price.
	"""
	# rights first, so a refused user never takes the row lock
	frappe.has_permission("Dossier Importation", "read", dossier, throw=True)
	access.require_price_update()
	doc = frappe.get_doc("Dossier Importation", dossier, for_update=True)
	if not modified or get_datetime(modified) != get_datetime(doc.modified):
		frappe.throw(
			_("Le coût de revient a changé depuis l'ouverture : rouvrez la fenêtre."),
			title=_("Coût de revient modifié"),
		)
	if not isinstance(prices, list | tuple) or not all(isinstance(entry, dict) for entry in prices):
		frappe.throw(_("Les prix envoyés ne sont pas lisibles."))
	wanted = {}
	for entry in prices:
		code = entry.get("item_code")
		if not isinstance(code, str) or not code:
			frappe.throw(_("Un article envoyé n'est pas lisible."))
		if code in wanted:
			frappe.throw(_("L'article {0} est envoyé deux fois.").format(frappe.bold(code)))
		wanted[code] = entry
	if not wanted:
		frappe.throw(_("Cochez au moins un article."))
	if not doc.get("liste_prix"):
		frappe.throw(_("Choisissez d'abord la liste de prix de vente du dossier, puis enregistrez."))
	problem = price_list_problem(doc.liste_prix, doc.company)
	if problem:
		frappe.throw(problem, title=_("Liste de prix"))
	precision = price_precision(frappe.get_cached_value("Company", doc.company, "default_currency"))
	rows = {row.item_code: row for row in doc.get("prix") or []}
	checked = []
	for code, entry in wanted.items():
		row = rows.get(code)
		if not row:
			frappe.throw(_("L'article {0} n'est pas dans ce dossier.").format(frappe.bold(code)))
		rate = flt(entry.get("rate"), precision)
		if rate <= 0:
			frappe.throw(_("Le prix de l'article {0} doit être supérieur à zéro.").format(frappe.bold(code)))
		checked.append((code, row, rate))
	stock_uoms = {code: row.stock_uom for code, row, _rate in checked}
	rows = _list_prices(list(stock_uoms), doc.liste_prix)
	by_item = _by_item(rows)
	current = current_prices(stock_uoms, doc.liste_prix, rows)
	today = getdate()
	starts = {}
	dated = {}
	for code, row, _rate in checked:
		item_rows = by_item.get(code, [])
		hit = current.get(code)
		warning, start = dated_warning(item_rows, row.stock_uom, hit, today)
		starts[code] = start or today
		if warning:
			dated[code] = warning
		# ERPNext refuses two prices of the same unit and start date, in English: refuse first
		if hit and hit.uom:
			continue  # the row keeps its unit and its dates
		key = getdate(hit.valid_from) if hit and hit.valid_from else None if hit else starts[code]
		if any(
			other.uom == row.stock_uom
			and not cint(other.packing_unit)
			and (not hit or other.name != hit.name)
			and (getdate(other.valid_from) if other.valid_from else None) == key
			for other in item_rows
		):
			frappe.throw(
				_(
					"L'article {0} a déjà sur cette liste un prix en {1} qui commence à la même date : modifiez-le dans la liste de prix."
				).format(frappe.bold(code), row.stock_uom)
			)
	# An import manager writes through the Dossier (ERPNext gives Item Price to its master managers
	# only, see access); any other user writes with their own Item Price rights and User Permissions.
	manager = access.is_import_manager()
	written = []
	for code, row, rate in checked:
		hit = current.get(code)
		if hit:
			price = frappe.get_doc("Item Price", hit.name)
			price.price_list_rate = rate
			# an empty unit reads as the stock unit; ERPNext requires one to save the row
			price.uom = price.uom or row.stock_uom
		else:
			# as ERPNext adds a price: from today (after a promotion in force), so a dated or expired
			# price is never rewritten
			price = frappe.get_doc(
				{
					"doctype": "Item Price",
					"item_code": code,
					"price_list": doc.liste_prix,
					"uom": row.stock_uom,
					"price_list_rate": rate,
					"valid_from": starts[code],
				}
			)
		price.save(ignore_permissions=manager)
		written.append(price.name)
	warnings = merge_warnings(other_unit_warnings(stock_uoms, doc.liste_prix, rows), dated)
	# Show the new current prices on the Dossier (a closed Dossier keeps its status). Read on the
	# Dossier is enough, write is not required: this save takes nothing from the caller (a linked
	# save ignores every user input) and only recomputes the server's figures, as a receipt or a
	# voucher of the Dossier already does for whoever submits it.
	doc.flags.from_linked_document = True
	doc.save(ignore_permissions=True)
	return {"item_prices": written, "warnings": warnings}
