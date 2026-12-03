"""Two sales controls driven by Trade Import Settings (section « Ventes »), both off by default.

A. Selling below the price list needs an approving role. When `role_vente_sous_prix_liste` is set,
   a Quotation, Sales Order or Sales Invoice with an item sold under its list price, or with a
   header discount, can only be submitted by a user with that role. Saving a draft stays allowed:
   a salesperson prepares the document and the approver submits it.

B. Salespeople limited to their own customers. When `limiter_commerciaux` is on, a user with
   `role_commercial_limite` sees only the customers whose sales team holds one of their sales
   persons, and only the quotations, orders and invoices of those customers or that they created.

Every permission rule here only denies, on top of Frappe's and ERPNext's own: Frappe ANDs the
`permission_query_conditions` of all apps (frappe/database/query.py), and refuses a document as
soon as one `has_permission` hook returns a falsy value (frappe.permissions.has_controller_permissions).
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money

SETTINGS_DOCTYPE = "Trade Import Settings"
EXEMPT_ROLE = "System Manager"


class BelowPriceListError(frappe.ValidationError):
	pass


def _settings():
	# cached: the permission hooks below run on every list and every document read
	return frappe.get_cached_doc(SETTINGS_DOCTYPE)


# A. Selling below the price list
# -------------------------------

# A row made from a submitted source document carries the rate that document was submitted with,
# so an approver (or nobody, if no approval was needed) already accepted it. Such a row is skipped
# when its rate is unchanged (or higher), and checked like any other row when it was lowered. The
# same goes for a header discount no larger than the source's. Only documents under this control are
# sources: a Delivery Note is not checked, so its rate proves nothing; an invoice made from a
# Delivery Note still carries the Sales Order row in `so_detail`.
SOURCE_ROWS = {
	"Sales Order": ("quotation_item", "Quotation Item", "Quotation"),
	"Sales Invoice": ("so_detail", "Sales Order Item", "Sales Order"),
}


def _units(value: float, precision: int) -> int:
	"""`value` in smallest units of the field precision (0.01 for 2 decimals)."""
	return round(flt(value, precision) * 10**precision)


def _source_rates(doc) -> dict[str, float]:
	"""Rate of each submitted source row this document's rows were made from, by source row name."""
	link = SOURCE_ROWS.get(doc.doctype)
	if not link:
		return {}
	link_field, row_doctype, _parent = link
	names = list({item.get(link_field) for item in doc.items if item.get(link_field)})
	if not names:
		return {}
	rows = frappe.get_all(
		row_doctype, filters={"name": ("in", names), "docstatus": 1}, fields=["name", "rate"]
	)
	return {row.name: row.rate for row in rows}


def _below_list_items(doc) -> list[str]:
	"""One line per item sold under its list price, beyond one smallest unit of the rate."""
	link_field = SOURCE_ROWS.get(doc.doctype, (None,))[0]
	source_rates = _source_rates(doc)
	lines = []
	for item in doc.items:
		precision = item.precision("rate")
		list_rate, rate = flt(item.price_list_rate, precision), flt(item.rate, precision)
		if list_rate <= 0 or _units(list_rate, precision) - _units(rate, precision) <= 1:
			continue
		source = item.get(link_field) if link_field else None
		if source in source_rates and _units(rate, precision) >= _units(source_rates[source], precision) - 1:
			continue
		if (item.get("pricing_rules") or "").strip():
			# a configured promotion, already approved; ERPNext reloads each named rule at validate,
			# so a made-up name cannot be saved
			continue
		lines.append(
			_("{0} : prix de liste {1}, prix {2}").format(
				item.item_code,
				fmt_money(list_rate, precision, doc.currency),
				fmt_money(rate, precision, doc.currency),
			)
		)
	return lines


def _header_discount_carried(doc) -> bool:
	"""True when every row comes from a submitted source document with at least this header discount."""
	link = SOURCE_ROWS.get(doc.doctype)
	if not link:
		return False
	link_field, row_doctype, parent_doctype = link
	source_rows = [item.get(link_field) for item in doc.items]
	if not source_rows or not all(source_rows):
		return False
	parents = set(
		frappe.get_all(
			row_doctype, filters={"name": ("in", list(set(source_rows))), "docstatus": 1}, pluck="parent"
		)
	)
	if not parents:
		return False
	sources = frappe.get_all(
		parent_doctype,
		filters={"name": ("in", list(parents)), "docstatus": 1},
		fields=["additional_discount_percentage", "discount_amount"],
	)
	if len(sources) != len(parents):
		return False
	percentage = flt(doc.additional_discount_percentage)
	if percentage:
		# the same discount as the approved source, or a smaller one
		return all(percentage <= flt(source.additional_discount_percentage) + 1e-6 for source in sources)
	# an amount: a partial invoice of the order carries a share of it, never more
	precision = doc.precision("discount_amount")
	return _units(doc.discount_amount, precision) <= _units(
		sum(flt(source.discount_amount) for source in sources), precision
	)


def check_price_list_approval(doc, method=None):
	"""before_submit of Quotation, Sales Order and Sales Invoice.

	Off while `role_vente_sous_prix_liste` is empty. Returns and credit notes are skipped: they give
	back what was sold, at the price it was sold.
	"""
	role = _settings().get("role_vente_sous_prix_liste")
	if not role or cint(doc.get("is_return")):
		return
	if role in frappe.get_roles(frappe.session.user):
		return

	problems = []
	if lines := _below_list_items(doc):
		problems.append(_("Prix sous la liste pour : {0}.").format("; ".join(lines)))
	has_header_discount = (
		flt(doc.get("discount_amount")) > 0 or flt(doc.get("additional_discount_percentage")) > 0
	)
	if has_header_discount and not _header_discount_carried(doc):
		problems.append(_("Remise globale sur le document."))
	if not problems:
		return

	problems.append(_("Un utilisateur avec le rôle {0} doit valider ce document.").format(_(role)))
	frappe.throw(
		"<br>".join(problems),
		BelowPriceListError,
		title=_("Validation requise"),
	)


# B. Salespeople limited to their own customers
# ---------------------------------------------

# A user's sales persons are the enabled Sales Person records linked to an Employee whose `user_id`
# is the user: in ERPNext v16 a Sales Person has no direct link to a User, only `employee`.
_USER_SALES_PERSONS = """
	select sp.name from `tabSales Person` sp
	inner join `tabEmployee` emp on emp.name = sp.employee
	where sp.enabled = 1 and emp.user_id = {user}
"""

# Customers whose sales team holds one of those sales persons. A user without any sales person gets
# an empty list here: they see no customer, and only the documents they created.
_ALLOWED_CUSTOMERS = """
	select st.parent from `tabSales Team` st
	where st.parenttype = 'Customer' and st.sales_person in ({sales_persons})
"""


def _is_limited(user: str) -> bool:
	"""True when the setting is on and the user has the limited role and is not exempt."""
	settings = _settings()
	if not cint(settings.get("limiter_commerciaux")):
		return False
	role = settings.get("role_commercial_limite")
	if not role or user == "Administrator":
		return False
	roles = frappe.get_roles(user)
	return role in roles and EXEMPT_ROLE not in roles


def _allowed_customers_sql(user: str) -> str:
	return _ALLOWED_CUSTOMERS.format(sales_persons=_USER_SALES_PERSONS.format(user=frappe.db.escape(user)))


def _customer_allowed(customer: str | None, user: str) -> bool:
	if not customer:
		return False
	return bool(
		frappe.db.sql(
			f"select 1 from ({_allowed_customers_sql(user)}) allowed where allowed.parent = %s limit 1",
			(customer,),
		)
	)


def _user_sales_persons(user: str) -> set[str]:
	return {row[0] for row in frappe.db.sql(_USER_SALES_PERSONS.format(user=frappe.db.escape(user)))}


def _owned_by(doc, user: str) -> bool:
	# Frappe sets the owner of a new document before checking "create"
	return (doc.get("owner") or user) == user


# Customer


def customer_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if not _is_limited(user):
		return ""
	return f"`tabCustomer`.`name` in ({_allowed_customers_sql(user)})"


def customer_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	if not _is_limited(user):
		return True
	if doc.get("__islocal"):
		# a new customer: allowed when the user puts one of their sales persons in its sales team,
		# otherwise they could not open it once saved
		return bool({row.sales_person for row in doc.get("sales_team") or []} & _user_sales_persons(user))
	return _customer_allowed(doc.get("name"), user)


# Quotation, Sales Order, Sales Invoice


def quotation_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if not _is_limited(user):
		return ""
	return (
		f"((`tabQuotation`.`quotation_to` = 'Customer' and `tabQuotation`.`party_name` in ({_allowed_customers_sql(user)}))"
		f" or `tabQuotation`.`owner` = {frappe.db.escape(user)})"
	)


def quotation_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	if not _is_limited(user) or _owned_by(doc, user):
		return True
	return doc.get("quotation_to") == "Customer" and _customer_allowed(doc.get("party_name"), user)


def _customer_document_conditions(doctype: str, user: str) -> str:
	if not _is_limited(user):
		return ""
	return (
		f"(`tab{doctype}`.`customer` in ({_allowed_customers_sql(user)})"
		f" or `tab{doctype}`.`owner` = {frappe.db.escape(user)})"
	)


def sales_order_query_conditions(user=None, doctype=None) -> str:
	return _customer_document_conditions("Sales Order", user or frappe.session.user)


def sales_invoice_query_conditions(user=None, doctype=None) -> str:
	return _customer_document_conditions("Sales Invoice", user or frappe.session.user)


def customer_document_has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	"""has_permission of Sales Order and Sales Invoice."""
	user = user or frappe.session.user
	if not _is_limited(user) or _owned_by(doc, user):
		return True
	return _customer_allowed(doc.get("customer"), user)
