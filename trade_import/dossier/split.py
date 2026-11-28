"""Spread one cost over the received items of a Dossier (CHW-106). Pure: no database, no frappe.

A row is {"key", "valeur", "quantite", "poids", "volume"}. The result maps each key to its share.
All arithmetic is exact (Decimal). The amount is rounded half-up to `precision` first, then split
by the largest-remainder method, so the shares add up to that rounded amount exactly, never go
below zero for a positive amount (or above for a negative one) and never exceed the amount.
"""

from decimal import ROUND_HALF_UP, Decimal, localcontext

from trade_import.dossier.rules import (
	METHOD_MANUAL,
	METHOD_PERCENT,
	METHOD_QTY,
	METHOD_VALUE,
	METHOD_VOLUME,
	METHOD_WEIGHT,
)


def _(message: str) -> str:
	"""Marks a message for translation extraction; costs.py translates it when it shows the error."""
	return message


_BASIS = {
	METHOD_VALUE: ("valeur", _("valeur")),
	METHOD_QTY: ("quantite", _("quantité")),
	METHOD_WEIGHT: ("poids", _("poids")),
	METHOD_VOLUME: ("volume", _("volume")),
}
_PERCENT_TOLERANCE = Decimal("0.0001")
_PRECISION = 120  # digits of working precision: far more than any amount times any basis


class SplitError(Exception):
	"""The cost cannot be split with this method and these figures.

	`message` is the French source text with {0}-style placeholders and `values` fill them, so the
	caller can translate the message before formatting it. str(error) is the French text.
	"""

	def __init__(self, message: str, *values):
		super().__init__(message.format(*values))
		self.message, self.values = message, values


def split_amount(
	rows: list[dict],
	amount: float,
	method: str,
	precision: int,
	repartition: dict[str, float] | None = None,
) -> dict[str, float]:
	if not rows:
		raise SplitError(_("Aucune ligne reçue : il n'y a rien sur quoi répartir ce frais."))
	if method not in _BASIS and method not in (METHOD_PERCENT, METHOD_MANUAL):
		raise SplitError(_("Méthode de répartition inconnue : {0}."), method)
	with localcontext() as ctx:
		ctx.prec = _PRECISION
		quantum = Decimal(1).scaleb(-precision)
		amount = _round(_number(amount, required=True), quantum)
		if method in _BASIS:
			shares = _by_basis(rows, amount, method, quantum)
		else:
			shares = _by_repartition(rows, amount, method, quantum, repartition)
	return {key: float(share) + 0.0 for key, share in shares.items()}


def _number(value, required=False) -> Decimal:
	"""Exact Decimal of a number. None is 0 unless required; text, NaN and infinity are refused."""
	if value is None and not required:
		return Decimal(0)
	if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
		raise SplitError(_("Valeur non numérique : {0}."), repr(value))
	number = Decimal(str(value))
	if not number.is_finite():
		raise SplitError(_("Valeur non numérique : {0}."), repr(value))
	return number


def _round(value: Decimal, quantum: Decimal) -> Decimal:
	return value.quantize(quantum, rounding=ROUND_HALF_UP)


def _by_basis(rows, amount, method, quantum):
	field, label = _BASIS[method]
	bases = {row["key"]: _number(row.get(field)) for row in rows}
	if any(basis < 0 for basis in bases.values()):
		raise SplitError(_("Base de répartition négative ({0})."), label)
	if not sum(bases.values()):
		raise SplitError(
			_("La somme du {0} de toutes les lignes reçues est nulle : répartition impossible."), label
		)
	return _largest_remainder(bases, amount, quantum)


def _by_repartition(rows, amount, method, quantum, repartition):
	keys = [row["key"] for row in rows]
	if not repartition or set(keys) - set(repartition):
		raise SplitError(_("Répartition incomplète : chaque ligne reçue doit avoir sa part."))
	if set(repartition) - set(keys):
		raise SplitError(_("Répartition avec une ligne inconnue : mettez-la à jour."))
	values = {key: _number(repartition[key]) for key in keys}
	if method == METHOD_PERCENT:
		if any(value < 0 for value in values.values()):
			raise SplitError(_("Un pourcentage ne peut pas être négatif."))
		if abs(sum(values.values()) - 100) > _PERCENT_TOLERANCE:
			raise SplitError(_("Les pourcentages doivent faire 100 au total."))
		return _largest_remainder(values, amount, quantum)
	values = {key: _round(value, quantum) for key, value in values.items()}
	if any(value * amount < 0 for value in values.values()) or (not amount and any(values.values())):
		raise SplitError(_("Un montant saisi doit être du même signe que le frais."))
	if sum(values.values()) != amount:
		raise SplitError(_("La somme des montants saisis ne correspond pas au frais à répartir."))
	return values


def _largest_remainder(bases: dict, amount: Decimal, quantum: Decimal) -> dict:
	"""Split `amount` in proportion to `bases` in whole quanta; the shares add up to it exactly."""
	total = sum(bases.values())
	units = abs(amount) / quantum  # a whole number of quanta
	floors, remainders = {}, {}
	for key, basis in bases.items():
		numerator = units * basis
		floors[key] = numerator // total  # truncated toward zero (everything is >= 0)
		remainders[key] = numerator - floors[key] * total  # exact, compared as a fraction of `total`
	missing = int(units - sum(floors.values()))
	order = {key: index for index, key in enumerate(bases)}
	ranked = sorted(bases, key=lambda key: (-remainders[key], -bases[key], order[key]))
	for key in ranked[:missing]:
		floors[key] += 1
	sign = -1 if amount < 0 else 1
	return {key: sign * count * quantum for key, count in floors.items()}
