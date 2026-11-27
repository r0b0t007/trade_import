"""Spread one cost over the received items of a Dossier (CHW-106). Pure: no database, no frappe.

A row is {"key", "valeur", "quantite", "poids", "volume"}. The result maps each key to its share.
Shares are rounded to `precision` and always add up to the amount exactly: the leftover of the
rounding goes to the row with the largest basis (the first one on a tie).
"""

from trade_import.dossier.rules import (
	METHOD_MANUAL,
	METHOD_PERCENT,
	METHOD_QTY,
	METHOD_VALUE,
	METHOD_VOLUME,
	METHOD_WEIGHT,
)

_BASIS = {
	METHOD_VALUE: ("valeur", "valeur"),
	METHOD_QTY: ("quantite", "quantité"),
	METHOD_WEIGHT: ("poids", "poids"),
	METHOD_VOLUME: ("volume", "volume"),
}


class SplitError(Exception):
	"""The cost cannot be split with this method and these figures (the message is in French)."""


def split_amount(
	rows: list[dict],
	amount: float,
	method: str,
	precision: int,
	repartition: dict[str, float] | None = None,
) -> dict[str, float]:
	if not rows:
		raise SplitError("Aucune ligne reçue : il n'y a rien sur quoi répartir ce frais.")
	if method in _BASIS:
		return _by_basis(rows, amount, method, precision)
	if method in (METHOD_PERCENT, METHOD_MANUAL):
		return _by_repartition(rows, amount, method, precision, repartition)
	raise SplitError(f"Méthode de répartition inconnue : {method}.")


def _by_basis(rows, amount, method, precision):
	field, label = _BASIS[method]
	bases = {row["key"]: float(row[field] or 0) for row in rows}
	if any(basis < 0 for basis in bases.values()):
		raise SplitError(f"Base de répartition négative ({label}).")
	total = sum(bases.values())
	if not total:
		raise SplitError(
			f"La somme du {label} de toutes les lignes reçues est nulle : répartition impossible."
		)
	shares = {key: round(amount * basis / total, precision) for key, basis in bases.items()}
	return _settle(shares, bases, amount, precision)


def _by_repartition(rows, amount, method, precision, repartition):
	keys = [row["key"] for row in rows]
	if not repartition or set(keys) - set(repartition):
		raise SplitError("Répartition incomplète : chaque ligne reçue doit avoir sa part.")
	if set(repartition) - set(keys):
		raise SplitError("Répartition avec une ligne inconnue : mettez-la à jour.")
	values = {key: float(repartition[key] or 0) for key in keys}
	if method == METHOD_PERCENT:
		if abs(sum(values.values()) - 100) > 0.01:
			raise SplitError("Les pourcentages doivent faire 100 au total.")
		shares = {key: round(amount * value / 100, precision) for key, value in values.items()}
		return _settle(shares, values, amount, precision)
	if round(sum(values.values()), precision) != round(amount, precision):
		raise SplitError("La somme des montants saisis ne correspond pas au frais à répartir.")
	return {key: round(value, precision) for key, value in values.items()}


def _settle(shares, bases, amount, precision):
	"""Give the rounding leftover to the largest basis so the shares add up to the amount."""
	leftover = round(amount - sum(shares.values()), precision)
	if leftover:
		largest = max(bases, key=lambda key: abs(bases[key]))
		shares[largest] = round(shares[largest] + leftover, precision)
	return shares
