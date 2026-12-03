"""Cost confidentiality: two leaks that permlevel Property Setters cannot close.

A tenant hides purchase costs by moving cost fields (Bin.stock_value, valuation rates...) to a
higher permlevel and granting that level to a few roles only. Two paths still show those costs:

- Number Cards. Frappe checks read on the card's DocType only, and its query engine lets aggregate
  functions through without checking the field's permlevel. "Total Stock Value" (SUM of
  Bin.stock_value) shows the stock at cost to anyone who may read Bin.
- Payment Entries to suppliers. What was paid for the goods is a purchase price, so a user kept
  away from Supplier must not see them either.

Every rule here only denies, on top of Frappe's own: Frappe ANDs the `permission_query_conditions`
of all apps with its controller's, and refuses a document as soon as one `has_permission` hook
returns a falsy value. Administrator and System Manager are exempt, as in Frappe's Number Card
rules (they read Supplier anyway).
"""

from datetime import date, datetime
from typing import Any

import frappe
from frappe import _
from frappe.desk.doctype.number_card import number_card
from frappe.model import DEFAULT_FIELDS


def _is_exempt(user: str) -> bool:
	return user == "Administrator" or "System Manager" in frappe.get_roles(user)


# Number Cards
# ------------


def _hides_aggregate(card, user: str) -> bool:
	"""True when the card sums, averages... a field above permlevel 0 the user may not read."""
	if card.get("function") == "Count":
		return False
	fieldname = card.get("aggregate_function_based_on")
	if fieldname in DEFAULT_FIELDS:
		return False
	try:
		meta = frappe.get_meta(card.get("document_type"))
	except frappe.DoesNotExistError:
		# a card left behind by an uninstalled app: Frappe's own rule already hides it
		return False
	df = meta.get_field(fieldname) if isinstance(fieldname, str) else None
	if not df:
		# get_result passes the value straight to the query: anything but a plain field (an
		# expression, a path into another table) has no permlevel we can check, so refuse it
		return True
	if not df.permlevel:
		return False
	# a child table's fields follow the permissions of the parent the card names
	access = meta.get_permlevel_access("read", parenttype=card.get("parent_document_type"), user=user)
	return df.permlevel not in access


def number_card_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	if doc.get("type") != "Document Type" or _is_exempt(user):
		return True
	return not _hides_aggregate(doc, user)


def number_card_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if _is_exempt(user):
		return ""
	cards = frappe.get_all(
		"Number Card",
		filters={"type": "Document Type", "function": ("!=", "Count")},
		fields=["name", "function", "document_type", "parent_document_type", "aggregate_function_based_on"],
	)
	hidden = [card.name for card in cards if _hides_aggregate(card, user)]
	if not hidden:
		return ""
	return "`tabNumber Card`.`name` not in ({})".format(", ".join(frappe.db.escape(n) for n in hidden))


def _check_card(card, user: str) -> None:
	if not _is_exempt(user) and _hides_aggregate(card, user):
		frappe.throw(
			_("Cette carte calcule un champ que vous n'êtes pas autorisé à lire."),
			frappe.PermissionError,
		)


# The desk computes a card by sending the whole card to get_result, which queries whatever DocType
# and field it is given. Hiding the saved card is not enough: these overrides apply the same rule
# to the card as sent, then hand over to Frappe.


@frappe.whitelist()
def get_number_card_result(
	doc: str | dict[str, Any],
	filters: str | list | dict[str, Any],
	to_date: str | datetime | date | None = None,
):
	_check_card(frappe._dict(frappe.parse_json(doc)), frappe.session.user)
	return number_card.get_result(doc, filters, to_date)


@frappe.whitelist()
def get_number_card_percentage_difference(
	doc: str | dict[str, Any], filters: str | list | dict[str, Any], result: float | int | str
):
	# Frappe reloads the saved card by name here, so check that card rather than the one sent
	name = frappe._dict(frappe.parse_json(doc)).get("name")
	if name and (card := frappe.db.get_value("Number Card", name, ["*"], as_dict=True)):
		_check_card(card, frappe.session.user)
	return number_card.get_percentage_difference(doc, filters, result)


# Payment Entries
# ---------------


def _hides_supplier_payments(user: str) -> bool:
	return not frappe.has_permission("Supplier", "read", user=user)


def payment_entry_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	return doc.get("party_type") != "Supplier" or not _hides_supplier_payments(user)


def payment_entry_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if not _hides_supplier_payments(user):
		return ""
	# entries with no party or another party type stay visible
	return "ifnull(`tabPayment Entry`.`party_type`, '') != 'Supplier'"
