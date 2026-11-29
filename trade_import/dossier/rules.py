"""Dossier Importation: the pure rules (no database) behind one shipment (CHW-106).

Status, packing figures and the cost-allocation method names. Spec:
docs/specs/2026-11-26-dossier-importation-design.md
"""

from frappe.utils import flt

STATUS_DRAFT = "Brouillon"
STATUS_ORDERED = "Commandé"
STATUS_IN_TRANSIT = "En transit"
STATUS_IN_CUSTOMS = "En dédouanement"
STATUS_RECEIVED = "Réceptionné"
STATUS_FINALISED = "Coûts finalisés"
STATUS_CLOSED = "Clôturé"

FROM_LIST = "Liste de colisage"
FROM_ITEM = "Fiche article"


def compute_status(
	has_lines: bool,
	departed: bool,
	arrived: bool,
	all_received: bool,
	finalised: bool,
	current: str | None,
) -> str:
	"""The status the dates, receipts and cost vouchers give. A closed Dossier keeps its status."""
	if current == STATUS_CLOSED:
		return current
	if all_received and has_lines:
		return STATUS_FINALISED if finalised else STATUS_RECEIVED
	if arrived:
		return STATUS_IN_CUSTOMS
	if departed:
		return STATUS_IN_TRANSIT
	return STATUS_ORDERED if has_lines else STATUS_DRAFT


def unit_weight_kg(weight_per_unit: float, weight_uom: str | None) -> float:
	"""The item card's unit weight, when it is in kilograms (or has no unit set)."""
	return flt(weight_per_unit) if weight_uom in (None, "", "Kg") else 0.0


def packing_values(
	source: str | None,
	weight: float,
	volume: float,
	stock_qty: float,
	unit_weight: float,
	unit_volume: float,
) -> tuple[float, float, str]:
	"""Weight (kg), volume (m³) and where they come from, for one item line.

	Values entered from the packing list are kept; an empty one is filled from the item card times
	the stock quantity. A line marked "Fiche article" is filled from the item card again.
	"""
	weight, volume = flt(weight), flt(volume)
	if source == FROM_ITEM:
		weight = volume = 0.0
	entered = bool(weight or volume)
	if not weight:
		weight = flt(unit_weight) * flt(stock_qty)
	if not volume:
		volume = flt(unit_volume) * flt(stock_qty)
	if entered:
		return weight, volume, FROM_LIST
	return weight, volume, FROM_ITEM if (weight or volume) else ""


METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME = "Valeur", "Quantité", "Poids", "Volume"
METHOD_PERCENT, METHOD_MANUAL = "Pourcentage", "Montant manuel"
METHODS = (METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME, METHOD_PERCENT, METHOD_MANUAL)


# Where the unit cost of a costing row comes from.
SOURCE_ESTIMATE, SOURCE_ACTUAL = "Estimé", "Réel"
# Methods that split on a figure of the item line itself (percentage and manual are keyed by receipt rows).
BASIS_METHODS = (METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME)


def landed_unit_cost(value: float, charges: float, stock_qty: float, precision: int) -> float:
	"""Landed cost per stock unit: (goods value + charges) / stock quantity, rounded; 0 without a quantity."""
	if not flt(stock_qty):
		return 0.0
	return flt((flt(value) + flt(charges)) / flt(stock_qty), precision)


def suggested_price(unit_cost: float, markup_percent: float, precision: int) -> float:
	"""Selling price at a markup on cost: unit cost x (1 + markup / 100), only the result rounded to `precision`."""
	return flt(flt(unit_cost) * (1 + flt(markup_percent) / 100), precision)
