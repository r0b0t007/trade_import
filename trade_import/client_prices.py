"""Client prices and the standard price shown beside them (CHW-387).

A client price is an ERPNext Item Price with a customer: on a sales document of that customer,
ERPNext takes it before the list's standard price (the price with no customer) of the same item,
while its dates cover the document's date. Every other item keeps the standard price.

A. Item Price rules, from Trade Import Settings (section « Ventes »), on selling prices only:
   - `prix_client_date_fin_obligatoire`: a client price needs an end date (« Valable jusqu'au »).
   - `duree_max_prix_client`: a client price lasts at most this many months from its start (today
     when it has none). Checked when the price is created or its terms change.
   - `role_prix_standard`: only this role creates, changes or deletes a standard price, so a role
     given Item Price rights for client prices cannot change the list itself. Turning a standard
     price into a client price, or back, is a change to a standard price. Only Administrator is
     exempt: code that writes with ignore_permissions (the Dossier's price update) checks the role
     itself. ERPNext's Item « Taux standard de vente » creates a standard price, so it also needs
     the role. Stock Settings' auto insert and update of item prices, which write standard prices
     from sales documents for any Item Price writer (the update without any validation), are kept
     off while the role is set.
   - `role_vente_sous_prix_liste` (the below-price approval, sales_controls part A): a client price
     is a reference price there, so it is an approval given in advance. Below the highest standard
     price of its item, list, unit and batch while it is valid (or without one), only that role
     creates it or changes its price, dates, unit, item, list or client. A standard price raised
     after the client price was set does not undo that approval: the client price ends by its date.

B. « Prix standard » on the rows of quotations, sales orders, delivery notes and sales invoices:
   the item's standard price on the document's price list, in the row's UOM and the document's
   currency, read only and never printed. Set on validate and, in the form, when a row's list
   price changes (public/js/prix_standard.js). A row whose list price differs from it carries a
   client price.
"""

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.meta import get_field_precision
from frappe.query_builder.functions import IfNull, Max
from frappe.utils import add_months, cint, flt, getdate, nowdate

from trade_import.sales_controls import _reference_price_list, list_price

SETTINGS_DOCTYPE = "Trade Import Settings"
PRIX_STANDARD = "prix_standard"
DOCTYPES = ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice")


def _settings():
	return frappe.get_cached_doc(SETTINGS_DOCTYPE)


# A. Item Price rules
# -------------------


def _is_standard(price) -> bool:
	return bool(price and price.get("selling") and not price.get("customer"))


# what makes a client price: changing any of these is a new approval
PRICE_TERMS = (
	"price_list_rate",
	"valid_from",
	"valid_upto",
	"uom",
	"item_code",
	"price_list",
	"customer",
	"packing_unit",
	"batch_no",
)


def may_manage_standard_prices(user: str | None = None) -> bool:
	"""Whether `user` may create, change or delete a standard selling price."""
	user = user or frappe.session.user
	role = _settings().get("role_prix_standard")
	return not role or user == "Administrator" or role in frappe.get_roles(user)


def _refuse_standard(doc) -> None:
	frappe.throw(
		_(
			"Le prix standard de {0} sur la liste {1} ne peut être géré que par le rôle {2}. "
			"Pour un prix réservé à un client, renseignez le champ Client."
		).format(doc.item_code, doc.price_list, _(_settings().role_prix_standard)),
		frappe.PermissionError,
		title=_("Prix standard"),
	)


DATE_TERMS = ("valid_from", "valid_upto")
NUMBER_TERMS = ("price_list_rate", "packing_unit")


def _term(field, value):
	"""A term as compared: the Desk sends dates as text, a saved price holds dates; empty is None."""
	if field in DATE_TERMS:
		return getdate(value) if value else None
	if field in NUMBER_TERMS:
		return flt(value)
	return value or None


def _terms_changed(doc) -> bool:
	before = doc.get_doc_before_save()
	return not before or any(
		_term(field, doc.get(field)) != _term(field, before.get(field)) for field in PRICE_TERMS
	)


def _start(doc):
	return getdate(doc.valid_from or nowdate())


def standard_price_for(doc) -> float | None:
	"""The highest standard price of the client price's item, list, unit and batch while the client
	price is valid (from its start, or today, to its end): a promotion today or a rise already
	planned does not let it slip under the standard price. None when there is none."""
	ip = frappe.qb.DocType("Item Price")
	query = (
		frappe.qb.from_(ip)
		.select(Max(ip.price_list_rate))
		.where(
			(ip.item_code == doc.item_code)
			& (ip.price_list == doc.price_list)
			& (IfNull(ip.uom, "").isin(["", doc.uom or ""]))
			& (IfNull(ip.batch_no, "").isin(["", doc.batch_no or ""]))
			& (IfNull(ip.customer, "") == "")
			& (IfNull(ip.supplier, "") == "")
			& (IfNull(ip.valid_upto, "2500-12-31") >= _start(doc))
		)
	)
	if doc.valid_upto:
		query = query.where(IfNull(ip.valid_from, "2000-01-01") <= getdate(doc.valid_upto))
	rate = query.run()[0][0]
	return flt(rate) if rate is not None else None


def _check_client_price(doc) -> None:
	settings = _settings()
	if doc.valid_upto and (months := cint(settings.get("duree_max_prix_client"))) > 0:
		end = add_months(_start(doc), months)
		if getdate(doc.valid_upto) > getdate(end):
			frappe.throw(
				_(
					"Un prix client dure au plus {0} mois : la date de fin doit être au plus tard le {1}."
				).format(months, frappe.format(end, {"fieldtype": "Date"})),
				title=_("Prix client trop long"),
			)
	approver = settings.get("role_vente_sous_prix_liste")
	if not approver or frappe.session.user == "Administrator" or approver in frappe.get_roles():
		return
	standard = standard_price_for(doc)
	precision = doc.precision("price_list_rate")
	if standard is None or flt(doc.price_list_rate, precision) < flt(standard, precision):
		frappe.throw(
			_(
				"Un prix client sous le prix standard ({0}) de {1} sur la liste {2} ne peut être fixé "
				"que par le rôle {3}, qui valide les ventes sous le prix de la liste."
			).format(
				frappe.format(standard, {"fieldtype": "Currency", "options": doc.currency})
				if standard is not None
				else _("aucun"),
				doc.item_code,
				doc.price_list,
				_(approver),
			),
			frappe.PermissionError,
			title=_("Prix client"),
		)


def validate_item_price(doc, method=None):
	"""Item Price validate: who touches a standard price (also one moved to a buying list), and the
	client price rules."""
	if (_is_standard(doc) or _is_standard(doc.get_doc_before_save())) and not may_manage_standard_prices():
		_refuse_standard(doc)
	if not doc.selling:
		return
	if doc.customer:
		if not doc.valid_upto and _settings().get("prix_client_date_fin_obligatoire"):
			frappe.throw(
				_("Un prix client doit avoir une date de fin (Valable jusqu'au) : {0} pour {1}.").format(
					doc.item_code, doc.customer
				),
				title=_("Date de fin manquante"),
			)
		if _terms_changed(doc):
			_check_client_price(doc)


AUTO_PRICE_FIELDS = ("auto_insert_price_list_rate_if_missing", "update_existing_price_list_rate")


def _auto_price_message(settings, stock_meta) -> str:
	return _(
		"« {0} » et « {1} » restent désactivés dans les paramètres de stock : ils écriraient des prix "
		"standard depuis les documents de vente, réservés au rôle {2}."
	).format(*(_(stock_meta.get_label(f)) for f in AUTO_PRICE_FIELDS), _(settings.role_prix_standard))


def keep_auto_insert_off(settings=None, *args):
	"""With `role_prix_standard` set, switch off Stock Settings' auto insert and update of item
	prices. Runs when Trade Import Settings are saved (also at each fixture sync) and after the
	setup wizard, which switches auto insert on (setup_wizard_complete passes the wizard's
	arguments); Stock Settings' own validate keeps them off afterwards."""
	if not isinstance(settings, Document):
		settings = _settings()
	if not settings.get("role_prix_standard"):
		return
	on = [field for field in AUTO_PRICE_FIELDS if frappe.db.get_single_value("Stock Settings", field)]
	for field in on:
		frappe.db.set_single_value("Stock Settings", field, 0)
	if on:
		frappe.msgprint(_auto_price_message(settings, frappe.get_meta("Stock Settings")), alert=True)


def stock_settings_validate(doc, method=None):
	"""Stock Settings validate: auto insert and update of item prices stay off with role_prix_standard."""
	settings = _settings()
	if not settings.get("role_prix_standard"):
		return
	if any(cint(doc.get(field)) for field in AUTO_PRICE_FIELDS):
		for field in AUTO_PRICE_FIELDS:
			doc.set(field, 0)
		frappe.msgprint(_auto_price_message(settings, doc.meta), indicator="orange")


def item_price_on_trash(doc, method=None):
	if _is_standard(doc) and not may_manage_standard_prices():
		_refuse_standard(doc)


# B. « Prix standard » on the sales rows
# --------------------------------------


def _standard_rate(doc, item) -> float:
	"""The row's standard price in the document's currency, as ERPNext converts its list price: with
	the document's own rates (display only, never a control)."""
	price_list = doc.get("selling_price_list")
	if not (price_list and item.get("item_code")):
		return 0.0
	rate = flt(list_price(doc, item, price_list, None))
	if frappe.get_cached_value("Price List", price_list, "currency") == doc.get("currency"):
		# same currency: ERPNext's two rates cancel out
		return rate
	conversion_rate, plc_conversion_rate = (
		flt(doc.get("conversion_rate")),
		flt(doc.get("plc_conversion_rate")),
	)
	if not (conversion_rate and plc_conversion_rate):
		return 0.0  # not converted yet: unknown rather than wrong
	return rate * plc_conversion_rate / conversion_rate


def set_prix_standard(doc, method=None):
	"""Sales document validate: fill « Prix standard » on every row."""
	if not doc.meta.get_field("items") or not frappe.get_meta(doc.meta.get_field("items").options).has_field(
		PRIX_STANDARD
	):
		return
	for item in doc.get("items"):
		item.set(PRIX_STANDARD, flt(_standard_rate(doc, item), item.precision(PRIX_STANDARD)))


MAX_ROWS = 500


def _child_meta(doctype: str):
	return frappe.get_meta(frappe.get_meta(doctype).get_field("items").options)


def _may_read_prix_standard(doctype: str) -> bool:
	"""Read access to the levels of « Prix standard » and of the row's list price (a tenant may hide
	selling prices from some roles, by field name or with a wildcard)."""
	meta = _child_meta(doctype)
	levels = meta.get_permlevel_access("read", parenttype=doctype)
	fields = [meta.get_field(PRIX_STANDARD), meta.get_field("price_list_rate")]
	return all(field and field.permlevel in levels for field in fields)


def _text(value) -> str | None:
	return value if isinstance(value, str) and value else None


@frappe.whitelist()
def get_prix_standard(doc: str | dict) -> dict[str, float]:
	"""The standard price of each row of a sales document being edited, by row name. Needs write
	access to that kind of document, read access to the price fields' permission levels and an
	enabled selling price list: the user sees what the form shows."""
	doc = frappe._dict(json.loads(doc) if isinstance(doc, str) else doc)
	if doc.get("doctype") not in DOCTYPES:
		frappe.throw(_("Document non pris en charge."))
	frappe.has_permission(doc.doctype, "write", throw=True)
	if not _may_read_prix_standard(doc.doctype):
		return {}
	price_list = _text(doc.get("selling_price_list"))
	if not price_list or not frappe.db.exists("Price List", {"name": price_list, "selling": 1, "enabled": 1}):
		return {}
	items = doc.get("items") or []
	if not isinstance(items, list) or len(items) > MAX_ROWS:
		frappe.throw(_("Trop de lignes."))
	doc.currency = _text(doc.get("currency"))
	for field in ("transaction_date", "posting_date"):
		doc[field] = _text(doc.get(field))
	field = _child_meta(doc.doctype).get_field(PRIX_STANDARD)
	precision = get_field_precision(field, frappe._dict(currency=doc.currency))
	rows = {}
	for sent in items:
		if not isinstance(sent, dict):
			continue
		row = frappe._dict(
			{f: _text(sent.get(f)) for f in ("name", "item_code", "uom", "stock_uom", "batch_no")}
		)
		if not (row.name and row.item_code) or not frappe.has_permission("Item", "read", row.item_code):
			continue
		row.stock_uom = row.stock_uom or frappe.get_cached_value("Item", row.item_code, "stock_uom")
		row.uom = row.uom or row.stock_uom
		row.conversion_factor = flt(sent.get("conversion_factor")) or 1.0
		row.qty = flt(sent.get("qty"))
		rows[row.name] = flt(_standard_rate(doc, row), precision)
	return rows


# Client form
# -----------


def customer_dashboard(data):
	"""The client's prices in the Connexions of the client form, beside its pricing rules."""
	for group in data.get("transactions", []):
		if group.get("label") == _("Pricing"):
			if "Item Price" not in group["items"]:
				group["items"].append("Item Price")
			return data
	data.setdefault("transactions", []).append({"label": _("Pricing"), "items": ["Item Price"]})
	return data


@frappe.whitelist()
def new_client_price_defaults(customer: str) -> dict:
	"""What a new client price starts with: the list the below-price approval compares with (the
	reference list of the settings, else the client's, its group's or the selling default), so the
	client price counts there, and today as its start."""
	frappe.has_permission("Item Price", "create", throw=True)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	price_list = _reference_price_list(frappe._dict(doctype="Sales Order", customer=customer))
	return {"customer": customer, "price_list": price_list, "valid_from": nowdate()}


@frappe.whitelist()
def client_price_settings() -> dict:
	"""For the Item Price form: whether a client price needs an end date."""
	return {"date_fin_obligatoire": bool(_settings().get("prix_client_date_fin_obligatoire"))}
