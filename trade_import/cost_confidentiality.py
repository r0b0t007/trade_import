"""Cost confidentiality: what permlevel Property Setters on cost fields do not close on their own.

A tenant hides purchase costs by moving cost fields (Bin.stock_value, Purchase Receipt
Item.valuation_rate...) to a higher permlevel and granting that level to a few roles only.

What Frappe 16.61 already covers. Its query engine checks the permlevel of a plain field passed to an
aggregate (`{"SUM": "stock_value"}`) when the DocType has permissions of its own
(frappe/database/query.py, `_check_function_field_permission`). A Number Card, a Dashboard Chart or
a Report Builder group-by summing Bin.stock_value at permlevel 1 is refused to a user without that
level, with or without this module.

What it misses, and this module adds:

- Child tables. The same check passes the child DocType alone, without the parent the query names
  (`parent_doctype`); a child DocType has no permissions of its own, so the check is skipped. A card,
  a chart or a group-by summing Purchase Receipt Item.valuation_rate, with Purchase Receipt as
  parent, returns the sum to anyone who reads Purchase Receipt. The guard below checks the field's
  permlevel against the parent's permissions (`Meta.get_permlevel_access(parenttype=...)`):
  - Number Card: `has_permission` and `permission_query_conditions` hide the saved card; overrides of
    `number_card.get_result` and `get_percentage_difference` check the card as sent.
  - Dashboard Chart: an override of `dashboard_chart.get` checks the chart as sent and the saved
    chart of that name (its cached result is shared between users).
  - Report Builder: overrides of `reportview.get`, `get_list` and `export_query` check the group-by
    aggregate (`aggregate_on_field`) and any aggregate passed in `fields`.
  The overrides keep Frappe's signatures and hand over to Frappe's functions. `after_migrate` warns
  when another app's override of the same method takes precedence (the last one wins).
- Payment Entries to suppliers and buying prices, opt-in (`masquer_paiements_fournisseurs` in
  Trade Import Settings): a user who may not read Supplier does not see them either, nor creates
  or changes a buying price (an Item Price on a buying-only list).

Still open, to close by configuration:

- ERPNext's « Item Price Stock » report reads buying prices with Item Price read alone: restrict
  its roles where buying prices are hidden.
- Script reports ignore permlevel: Stock Balance, Stock Ledger, Stock Projected Qty, Gross Profit,
  Item-wise Purchase Register... Restrict them by the roles of each report. Number Cards and
  Dashboard Charts of type Report (and Custom charts) run such a report or source: same rule.
- Whitelisted APIs that return a cost by design: ERPNext `get_item_details` and the selling and
  buying forms' item lookups (valuation_rate), Stock Reconciliation `get_stock_balance_for`,
  `get_incoming_rate`...
- `frappe.client.get_list` (and server scripts) with an aggregate dict on a child-table field: the
  query-engine gap itself, outside the desk's routes guarded here.
- Supplier payments also show in GL Entry, Journal Entry, Payment Ledger Entry and the Accounts
  Payable / General Ledger reports.

Every permission rule here only denies, on top of Frappe's own: Frappe ANDs the
`permission_query_conditions` of all apps with its controller's, and refuses a document as soon as
one `has_permission` hook returns a falsy value. Administrator and System Manager are exempt, as in
Frappe's Number Card and Dashboard Chart rules.
"""

import re
from datetime import date, datetime
from typing import Any

import frappe
from frappe import _
from frappe.desk import reportview
from frappe.desk.doctype.dashboard_chart import dashboard_chart
from frappe.desk.doctype.number_card import number_card
from frappe.model import DEFAULT_FIELDS
from frappe.utils import cint
from frappe.utils.caching import request_cache

SETTINGS_DOCTYPE = "Trade Import Settings"

# `tabDocType`.`fieldname`, with or without the backticks around the field
_BACKTICK_FIELD = re.compile(r"^`tab([^`]+)`\.`?([A-Za-z0-9_]+)`?$")
_PLAIN_FIELD = re.compile(r"^[A-Za-z0-9_]+$")


def _is_exempt(user: str) -> bool:
	return user == "Administrator" or "System Manager" in frappe.get_roles(user)


def _field_hidden(doctype: Any, fieldname: Any, parent_doctype: Any, user: str) -> bool:
	"""True when `fieldname` of `doctype` is above a permlevel `user` may read, or cannot be checked.

	A child table's fields follow the permissions of the parent the query names. Anything but a
	plain field name (an expression, a path into another table, a dict, a list) has no permlevel to
	check: it counts as hidden, so the caller refuses it with a PermissionError.
	"""
	if not isinstance(doctype, str) or not isinstance(fieldname, str):
		return True
	fieldname = fieldname.strip()
	if fieldname in DEFAULT_FIELDS:
		return False
	try:
		meta = frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		# a card left behind by an uninstalled app: Frappe's own rules hide it, its query fails
		return False
	df = meta.get_field(fieldname)
	if not df:
		return True
	if not df.permlevel:
		return False
	parenttype = parent_doctype if meta.istable else None
	if meta.istable and not isinstance(parenttype, str):
		return True
	return df.permlevel not in meta.get_permlevel_access("read", parenttype=parenttype, user=user)


def _refuse() -> None:
	frappe.throw(
		_("Ce calcul porte sur un champ que vous n'êtes pas autorisé à lire."),
		frappe.PermissionError,
	)


def _as_dict(value) -> frappe._dict:
	"""A card or chart sent by the client, parsed; anything but an object is refused."""
	value = frappe.parse_json(value)
	if not isinstance(value, dict):
		_refuse()
	return frappe._dict(value)


# Number Cards
# ------------


def _hides_aggregate(card, user: str) -> bool:
	"""True when the card sums, averages... a field above permlevel 0 the user may not read."""
	if card.get("function") == "Count":
		return False
	return _field_hidden(
		card.get("document_type"),
		card.get("aggregate_function_based_on"),
		card.get("parent_document_type"),
		user,
	)


@request_cache
def _hidden_card_names(user: str) -> tuple[str, ...]:
	"""The saved Document Type cards `user` may not see. Computed once per request and user."""
	cards = frappe.get_all(
		"Number Card",
		filters={"type": "Document Type", "function": ("!=", "Count")},
		fields=["name", "function", "document_type", "parent_document_type", "aggregate_function_based_on"],
	)
	return tuple(card.name for card in cards if _hides_aggregate(card, user))


def number_card_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	if doc.get("type") != "Document Type" or _is_exempt(user):
		return True
	return not _hides_aggregate(doc, user)


def number_card_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if _is_exempt(user):
		return ""
	hidden = _hidden_card_names(user)
	if not hidden:
		return ""
	return "`tabNumber Card`.`name` not in ({})".format(", ".join(frappe.db.escape(n) for n in hidden))


def _check_card(card, user: str) -> None:
	if not _is_exempt(user) and _hides_aggregate(card, user):
		_refuse()


# The desk computes a card by sending the whole card to get_result, which queries whatever DocType
# and field it is given. Hiding the saved card is not enough: these overrides apply the same rule
# to the card as sent, then hand over to Frappe.


@frappe.whitelist()
def get_number_card_result(
	doc: str | dict[str, Any],
	filters: str | list | dict[str, Any],
	to_date: str | datetime | date | None = None,
):
	_check_card(_as_dict(doc), frappe.session.user)
	return number_card.get_result(doc, filters, to_date)


@frappe.whitelist()
def get_number_card_percentage_difference(
	doc: str | dict[str, Any], filters: str | list | dict[str, Any], result: float | int | str
):
	# Frappe reloads the saved card by name here, so check that card rather than the one sent
	name = _as_dict(doc).get("name")
	if isinstance(name, str) and (card := frappe.db.get_value("Number Card", name, ["*"], as_dict=True)):
		_check_card(card, frappe.session.user)
	return number_card.get_percentage_difference(doc, filters, result)


# Dashboard Charts
# ----------------


def _chart_hides_cost(chart, user: str) -> bool:
	"""True when the chart sums, averages or groups by a field the user may not read."""
	if chart.get("chart_type") in ("Custom", "Report"):
		# a Dashboard Chart Source or a report: restricted by their own roles
		return False
	doctype, parent = chart.get("document_type"), chart.get("parent_document_type")
	fields = [chart.get("value_based_on"), chart.get("group_by_based_on")]
	if chart.get("chart_type") == "Group By" and chart.get("group_by_type") != "Count":
		fields.append(chart.get("aggregate_function_based_on"))
	return any(_field_hidden(doctype, field, parent, user) for field in fields if field)


@frappe.whitelist()
def get_dashboard_chart(
	chart_name: str | None = None,
	chart: str | dict[str, Any] | None = None,
	no_cache: bool | int | None = None,
	filters: str | list | dict[str, Any] | None = None,
	from_date: str | datetime | None = None,
	to_date: str | datetime | None = None,
	timespan: str | None = None,
	time_interval: str | None = None,
	heatmap_year: str | int | None = None,
	refresh: bool | int | None = None,
):
	user = frappe.session.user
	if not _is_exempt(user):
		sent = _as_dict(chart) if chart else frappe._dict()
		if sent and _chart_hides_cost(sent, user):
			_refuse()
		# Frappe caches a chart's result by name and serves it to every user: check the saved chart
		# behind that name too, even when the client sent a chart of its own
		name = chart_name or sent.get("name")
		if isinstance(name, str) and (
			saved := frappe.db.get_value("Dashboard Chart", name, ["*"], as_dict=True)
		):
			if _chart_hides_cost(saved, user):
				_refuse()
	# Frappe's cache wrapper reads keyword arguments only
	return dashboard_chart.get(
		chart_name=chart_name,
		chart=chart,
		no_cache=no_cache,
		filters=filters,
		from_date=from_date,
		to_date=to_date,
		timespan=timespan,
		time_interval=time_interval,
		heatmap_year=heatmap_year,
		refresh=refresh,
	)


# Report Builder
# --------------


def _aggregate_arguments(field) -> list:
	"""The arguments of every function in a field dict such as {"SUM": "rate", "as": "total"}."""
	if isinstance(field, list):
		return [arg for item in field for arg in _aggregate_arguments(item)]
	if not isinstance(field, dict):
		return [field]
	args = []
	for key, value in field.items():
		if key == "as":
			continue
		args += _aggregate_arguments(value)
	return args


def _argument_hidden(argument, doctype: str, user: str) -> bool:
	"""True when a function argument names a field the user may not read. Literals pass: Frappe's
	query engine validates them."""
	if isinstance(argument, (int, float)) or argument is None:
		return False
	if not isinstance(argument, str):
		return True
	argument = argument.strip()
	if match := _BACKTICK_FIELD.match(argument):
		field_doctype, fieldname = match.groups()
		parent = doctype if field_doctype != doctype else None
		return _field_hidden(field_doctype, fieldname, parent, user)
	if _PLAIN_FIELD.match(argument) and not argument.isdigit():
		meta = frappe.get_meta(doctype)
		if meta.get_field(argument):
			return _field_hidden(doctype, argument, None, user)
	return False


def _check_report_view(form: dict) -> None:
	"""Refuse a Report Builder query that aggregates a field the user may not read."""
	user = frappe.session.user
	if _is_exempt(user):
		return
	data = frappe._dict(form)
	doctype = data.get("doctype")
	if not isinstance(doctype, str):
		return  # Frappe refuses the call itself
	function = data.get("aggregate_function")
	if data.get("group_by") and function:
		if not isinstance(function, str) or function.lower() != "count":
			on_doctype = data.get("aggregate_on_doctype")
			parent = doctype if on_doctype != doctype else None
			if _field_hidden(on_doctype, data.get("aggregate_on_field"), parent, user):
				_refuse()
	fields = frappe.parse_json(data.get("fields")) or []
	if isinstance(fields, str):
		fields = [fields]
	for field in fields if isinstance(fields, list) else [fields]:
		if isinstance(field, dict) and any(
			_argument_hidden(arg, doctype, user) for arg in _aggregate_arguments(field)
		):
			_refuse()


@frappe.whitelist()
@frappe.read_only()
def report_view_get():
	_check_report_view(frappe.local.form_dict)
	return reportview.get()


@frappe.whitelist()
@frappe.read_only()
def report_view_get_list():
	_check_report_view(frappe.local.form_dict)
	return reportview.get_list()


@frappe.whitelist()
@frappe.read_only()
def report_view_export_query():
	_check_report_view(frappe.local.form_dict)
	return reportview.export_query()


# Overrides of other apps
# -----------------------

GUARDED_METHODS = {
	"frappe.desk.doctype.number_card.number_card.get_result": (
		"trade_import.cost_confidentiality.get_number_card_result"
	),
	"frappe.desk.doctype.number_card.number_card.get_percentage_difference": (
		"trade_import.cost_confidentiality.get_number_card_percentage_difference"
	),
	"frappe.desk.doctype.dashboard_chart.dashboard_chart.get": (
		"trade_import.cost_confidentiality.get_dashboard_chart"
	),
	"frappe.desk.reportview.get": "trade_import.cost_confidentiality.report_view_get",
	"frappe.desk.reportview.get_list": "trade_import.cost_confidentiality.report_view_get_list",
	"frappe.desk.reportview.export_query": "trade_import.cost_confidentiality.report_view_export_query",
}


def overridden_elsewhere() -> dict[str, str]:
	"""Methods trade_import overrides (these guards, and the sales controls' « Mise à jour des
	articles ») whose effective override is another app's, with the one that wins."""
	ours = frappe.get_hooks("override_whitelisted_methods", {}, app_name="trade_import")
	return {
		method: resolved
		for method, functions in ours.items()
		if (resolved := frappe.override_whitelisted_method(method)) != functions[-1]
	}


def warn_if_overridden_elsewhere() -> None:
	"""after_migrate: another app installed after this one overrides a method trade_import
	overrides, so its function runs instead of trade_import's check."""
	if not (overrides := overridden_elsewhere()):
		return
	message = _(
		"Une autre application remplace ces méthodes après trade_import : les contrôles de "
		"trade_import ne s'y appliquent plus. {0}"
	).format("; ".join(f"{method} → {resolved}" for method, resolved in overrides.items()))
	print(message)
	frappe.log_error(title=_("Contrôles de trade_import contournés"), message=message)


# Payment Entries
# ---------------


def _hides_supplier_payments(user: str) -> bool:
	if not cint(frappe.get_cached_doc(SETTINGS_DOCTYPE).get("masquer_paiements_fournisseurs")):
		return False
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


# Buying prices
# -------------


def _is_buying_price(price) -> bool:
	return bool(cint(price.get("buying")) and not cint(price.get("selling")))


def item_price_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	return not _is_buying_price(doc) or not _hides_supplier_payments(user)


def item_price_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if not _hides_supplier_payments(user):
		return ""
	return "not (ifnull(`tabItem Price`.`buying`, 0) = 1 and ifnull(`tabItem Price`.`selling`, 0) = 0)"


def validate_buying_price(doc, method=None) -> None:
	"""Item Price validate: a new price's list (and so its buying flag) is only known here, after the
	create check, and a saved price may be moved to a buying list."""
	user = frappe.session.user
	if user == "Administrator" or not _hides_supplier_payments(user):
		return
	before = doc.get_doc_before_save()
	if _is_buying_price(doc) or (before and _is_buying_price(before)):
		frappe.throw(
			_("Les prix d'achat sont réservés aux utilisateurs qui ont accès aux fournisseurs."),
			frappe.PermissionError,
			title=_("Prix d'achat"),
		)
