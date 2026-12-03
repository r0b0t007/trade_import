"""Two sales controls driven by Trade Import Settings (section « Ventes »), both off by default.

A. Selling below the reference price needs an approving role. When `role_vente_sous_prix_liste` is
   set, a Quotation, Sales Order, Sales Invoice or POS Invoice can only be submitted by a user with
   that role when:
   - an item's rate is below its reference price by more than one smallest unit of the rate
     precision (0.01 for 2 decimals);
   - an item has no reference price and `prix_absent_exige_validation` is on (default);
   - the document has a header discount.
   Saving a draft stays allowed: a salesperson prepares the document and the approver submits it.
   System Manager is not exempt: only the role set here approves.

   Reference price: the item's price on `liste_prix_reference` when set. When empty, on the
   customer's default price list (customer, then customer group, as ERPNext picks it), then the
   Selling Settings default, then the document's own list. Either way the price is read from Item
   Price with ERPNext's own lookup (UOM and packing unit, party price, variant template) and
   converted to the document's currency: the document's `price_list_rate` (which the client can
   send) and its choice of price list prove nothing. A document on a cheaper list than the
   customer's therefore needs approval.

   Not checked:
   - returns and credit notes: they give back what was sold, at the price it was sold;
   - Sales Invoices consolidated from POS Invoices: built by the POS merge log from POS Invoices
     already checked at their own submission;
   - Delivery Notes: prices are approved on the order or the invoice, the invoice of a delivery
     note is checked;
   - free items of a product-discount pricing rule.

   A row made with a pricing rule passes when its rate is at least what the rules named on the row
   give (Rate rules, discount percentages and amounts read from the rules, in their most
   favourable reading when several apply). A row made from a submitted source document (an
   order's row in `so_detail`, a quotation's in `quotation_item`) passes when the source is for
   the same customer, item and UOM and the rate is the same or higher: the source was submitted,
   so approved if it needed approval. A header discount passes when every row comes from such
   sources and none had a smaller one.

   POS Invoice: checked like a Sales Invoice, so a cashier who sells below the reference needs the
   role. To keep cashiers at list price, disable rate and discount changes in the POS Profile.

   « Mise à jour des articles » on a submitted Quotation or Sales Order (ERPNext
   update_child_qty_rate) changes rates without a new submission: it is overridden to re-check
   every new row and every row whose rate went down, after ERPNext's update, in the same
   transaction.

B. Salespeople limited to their own customers. When `limiter_commerciaux` is on, a user with
   `role_commercial_limite` sees only the customers whose sales team holds one of their sales
   persons, and only the quotations, orders, delivery notes, invoices, POS invoices, customer
   payment entries, contacts and addresses of those customers, or that they created. A customer
   created by such a user (quick entry, or from a lead's quotation) gets their sales person in its
   sales team. System Manager is exempt from this restriction (not from A). Script reports
   (Accounts Receivable, Sales Analytics, Sales Register...) do not go through these rules:
   restrict them by report roles.

Every permission rule here only denies, on top of Frappe's and ERPNext's own: Frappe ANDs the
`permission_query_conditions` of all apps (frappe/database/query.py), and refuses a document as
soon as one `has_permission` hook returns a falsy value (frappe.permissions.has_controller_permissions).
"""

import frappe
from erpnext import get_company_currency
from erpnext.accounts.doctype.pricing_rule.utils import get_applied_pricing_rules
from erpnext.accounts.party import get_default_price_list
from erpnext.controllers import accounts_controller
from erpnext.selling.doctype.quotation.quotation import get_existing_customer_name
from erpnext.setup.utils import get_exchange_rate
from erpnext.stock.get_item_details import get_price_list_rate_for
from frappe import _
from frappe.utils import cint, flt, fmt_money, getdate
from frappe.utils.caching import request_cache

SETTINGS_DOCTYPE = "Trade Import Settings"
EXEMPT_ROLE = "System Manager"


class BelowPriceListError(frappe.ValidationError):
	pass


def _settings():
	# cached: the permission hooks below run on every list and every document read
	return frappe.get_cached_doc(SETTINGS_DOCTYPE)


def _document_customer(doc) -> str | None:
	"""The customer of a selling document; a quotation to a lead or prospect has none yet."""
	if doc.doctype == "Quotation":
		return doc.get("party_name") if doc.get("quotation_to") == "Customer" else None
	return doc.get("customer")


# A. Selling below the reference price
# ------------------------------------

# Row link to the submitted source row, the source row DocType and its parent DocType.
SOURCE_ROWS = {
	"Sales Order": ("quotation_item", "Quotation Item", "Quotation"),
	"Sales Invoice": ("so_detail", "Sales Order Item", "Sales Order"),
	"POS Invoice": ("so_detail", "Sales Order Item", "Sales Order"),
}


def _below(floor: float, rate: float, precision: int) -> bool:
	"""True when `rate` is under `floor` by more than one smallest unit of `precision`."""
	return flt(floor - rate, precision) > flt(1 / 10**precision, precision)


def _reference_price_list(doc) -> str | None:
	if reference := _settings().get("liste_prix_reference"):
		return reference
	customer = _document_customer(doc)
	if customer and (price_list := get_default_price_list(frappe.get_cached_doc("Customer", customer))):
		return price_list
	return frappe.db.get_single_value("Selling Settings", "selling_price_list") or doc.get(
		"selling_price_list"
	)


def _to_document_currency(doc, currency: str | None) -> float:
	"""Factor that turns an amount in `currency` into the document's currency."""
	if not currency or currency == doc.get("currency"):
		return 1.0
	conversion_rate = flt(doc.get("conversion_rate")) or 1.0
	if currency == doc.get("price_list_currency") and flt(doc.get("plc_conversion_rate")):
		return flt(doc.plc_conversion_rate) / conversion_rate
	if currency == get_company_currency(doc.company):
		return 1.0 / conversion_rate
	date = doc.get("transaction_date") or doc.get("posting_date")
	return flt(get_exchange_rate(currency, doc.currency, date, "for_selling")) or 1.0


def _reference_rate(doc, item, price_list: str | None) -> float:
	"""The item's price on `price_list`, in the row's UOM and the document's currency; 0 if none."""
	if not price_list:
		return 0.0
	ctx = frappe._dict(
		price_list=price_list,
		customer=_document_customer(doc),
		uom=item.get("uom"),
		stock_uom=item.get("stock_uom"),
		conversion_factor=flt(item.get("conversion_factor")) or 1.0,
		qty=item.get("qty"),
		transaction_date=doc.get("transaction_date") or doc.get("posting_date"),
		batch_no=item.get("batch_no"),
		price_list_uom_dependant=frappe.get_cached_value("Price List", price_list, "price_not_uom_dependent"),
	)
	rate = get_price_list_rate_for(ctx, item.item_code)
	if rate is None and (template := frappe.get_cached_value("Item", item.item_code, "variant_of")):
		rate = get_price_list_rate_for(ctx, template)
	currency = frappe.get_cached_value("Price List", price_list, "currency")
	return flt(rate) * _to_document_currency(doc, currency)


def _pricing_rule_floor(doc, item, list_rate: float) -> float | None:
	"""The lowest rate the pricing rules named on the row give, or None when none applies.

	Rate rules give their rate (per the rule's UOM, as ERPNext applies it), discount rules take
	their percentage and amount off the reference price. Several rules are read in the way most
	favourable to the customer: the lowest rate, all discounts added up.
	"""
	date = getdate(doc.get("transaction_date") or doc.get("posting_date"))
	rates, percentage, amount, found = [], 0.0, 0.0, False
	for name in get_applied_pricing_rules(item.get("pricing_rules")):
		rule = frappe.db.get_value(
			"Pricing Rule",
			name.strip(),
			[
				"disable",
				"selling",
				"price_or_product_discount",
				"rate_or_discount",
				"rate",
				"discount_percentage",
				"discount_amount",
				"currency",
				"valid_from",
				"valid_upto",
			],
			as_dict=True,
		)
		if not rule or rule.disable or not rule.selling or rule.price_or_product_discount != "Price":
			continue
		if (rule.valid_from and getdate(rule.valid_from) > date) or (
			rule.valid_upto and getdate(rule.valid_upto) < date
		):
			continue
		if rule.rate_or_discount == "Rate":
			if rule.currency and rule.currency != doc.get("currency"):
				continue  # ERPNext ignores such a rate too
			uom = frappe.db.get_value(
				"Pricing Rule Item Code", {"parent": name.strip(), "item_code": item.item_code}, "uom"
			)
			factor = 1.0 if uom and uom == item.get("uom") else flt(item.get("conversion_factor")) or 1.0
			rates.append(flt(rule.rate) * factor)
		elif rule.rate_or_discount == "Discount Percentage":
			percentage += flt(rule.discount_percentage)
		elif rule.rate_or_discount == "Discount Amount":
			amount += flt(rule.discount_amount) * _to_document_currency(doc, rule.currency)
		else:
			continue
		found = True
	if not found:
		return None
	base = min(rates) if rates else list_rate
	if not base:
		return None
	return base * (1 - percentage / 100) - amount


def _source_rows(doc) -> dict[str, frappe._dict]:
	"""The submitted source rows this document's rows were made from, by name, with the source's
	customer."""
	link = SOURCE_ROWS.get(doc.doctype)
	if not link:
		return {}
	link_field, row_doctype, parent_doctype = link
	names = list({item.get(link_field) for item in doc.items if item.get(link_field)})
	if not names:
		return {}
	rows = frappe.get_all(
		row_doctype,
		filters={"name": ("in", names), "docstatus": 1},
		fields=["name", "parent", "item_code", "uom", "rate"],
	)
	customers = {}
	for parent in {row.parent for row in rows}:
		if parent_doctype == "Quotation":
			source = frappe.db.get_value("Quotation", parent, ["quotation_to", "party_name"], as_dict=True)
			customers[parent] = get_existing_customer_name(source.quotation_to, source.party_name)
		else:
			customers[parent] = frappe.db.get_value(parent_doctype, parent, "customer")
	for row in rows:
		row.customer = customers.get(row.parent)
	return {row.name: row for row in rows}


def _carried_from_source(doc, item, sources: dict, precision: int) -> bool:
	"""True when the row repeats an approved source row of the same customer, item and UOM, at the
	same rate or higher."""
	link_field = SOURCE_ROWS.get(doc.doctype, (None,))[0]
	source = sources.get(item.get(link_field)) if link_field else None
	return bool(
		source
		and source.customer
		and source.customer == _document_customer(doc)
		and source.item_code == item.item_code
		and source.uom == item.get("uom")
		and not _below(flt(source.rate, precision), flt(item.rate, precision), precision)
	)


def _below_reference_items(doc, items=None) -> list[str]:
	"""One line per row sold under its reference price, or without one when that needs approval."""
	price_list = _reference_price_list(doc)
	missing_needs_approval = cint(_settings().get("prix_absent_exige_validation"))
	sources = _source_rows(doc)
	lines = []
	for item in doc.items if items is None else items:
		if cint(item.get("is_free_item")):
			continue  # given by a product-discount pricing rule
		precision = item.precision("rate")
		rate = flt(item.rate, precision)
		if _carried_from_source(doc, item, sources, precision):
			continue
		list_rate = flt(_reference_rate(doc, item, price_list), precision)
		floor = list_rate
		if (item.get("pricing_rules") or "").strip():
			rule_floor = _pricing_rule_floor(doc, item, list_rate)
			if rule_floor is not None:
				floor = flt(min(floor, rule_floor) if floor else rule_floor, precision)
		if not floor:
			if missing_needs_approval:
				lines.append(
					_("{0} : aucun prix sur la liste {1}, prix {2}").format(
						item.item_code, price_list or "", fmt_money(rate, precision, doc.currency)
					)
				)
			continue
		if _below(floor, rate, precision):
			lines.append(
				_("{0} : prix de référence {1}, prix {2}").format(
					item.item_code,
					fmt_money(floor, precision, doc.currency),
					fmt_money(rate, precision, doc.currency),
				)
			)
	return lines


def _header_discount_carried(doc) -> bool:
	"""True when every row comes from a submitted source document of the same customer with at
	least this header discount."""
	link = SOURCE_ROWS.get(doc.doctype)
	if not link:
		return False
	link_field, _row_doctype, parent_doctype = link
	sources = _source_rows(doc)
	rows = [sources.get(item.get(link_field)) for item in doc.items]
	if not rows or not all(rows):
		return False
	customer = _document_customer(doc)
	if any(row.customer != customer for row in rows):
		return False
	parents = list({row.parent for row in rows})
	source_docs = frappe.get_all(
		parent_doctype,
		filters={"name": ("in", parents), "docstatus": 1},
		fields=["additional_discount_percentage", "discount_amount"],
	)
	if len(source_docs) != len(parents):
		return False
	percentage = flt(doc.get("additional_discount_percentage"))
	if percentage:
		# the same discount as the approved source, or a smaller one
		pct_precision = doc.precision("additional_discount_percentage")
		return all(
			flt(percentage - flt(source.additional_discount_percentage), pct_precision) <= 0
			for source in source_docs
		)
	# an amount: a partial invoice of the order carries a share of it, never more
	precision = doc.precision("discount_amount")
	return flt(flt(doc.discount_amount) - sum(flt(s.discount_amount) for s in source_docs), precision) <= 0


def _approval_needed(doc) -> bool:
	"""True when the check is on, applies to this document and the user lacks the role."""
	role = _settings().get("role_vente_sous_prix_liste")
	if not role or cint(doc.get("is_return")) or cint(doc.get("is_consolidated")):
		return False
	return role not in frappe.get_roles(frappe.session.user)


def _refuse(problems: list[str]) -> None:
	role = _settings().get("role_vente_sous_prix_liste")
	problems.append(_("Un utilisateur avec le rôle {0} doit valider ce document.").format(_(role)))
	frappe.throw("<br>".join(problems), BelowPriceListError, title=_("Validation requise"))


def check_price_list_approval(doc, method=None):
	"""before_submit of Quotation, Sales Order, Sales Invoice and POS Invoice."""
	if not _approval_needed(doc):
		return
	problems = []
	if lines := _below_reference_items(doc):
		problems.append(_("Prix sous la référence pour : {0}.").format("; ".join(lines)))
	has_header_discount = (
		flt(doc.get("discount_amount")) > 0 or flt(doc.get("additional_discount_percentage")) > 0
	)
	if has_header_discount and not _header_discount_carried(doc):
		problems.append(_("Remise globale sur le document."))
	if problems:
		_refuse(problems)


@frappe.whitelist()
def update_child_qty_rate(
	parent_doctype: str, trans_items: str, parent_doctype_name: str, child_docname: str = "items"
):
	"""« Mise à jour des articles » of a submitted document (override of ERPNext's method).

	ERPNext saves each changed row, then the document, without a submission: the rows' previous
	rates are gone by the time any document hook runs. They are read here first; once ERPNext has
	updated the document, every new row and every row whose rate went down is checked as at
	submission. A refusal rolls the whole update back with the request.
	"""
	guarded = parent_doctype in ("Quotation", "Sales Order") and child_docname == "items"
	previous = {}
	if guarded:
		previous = dict(
			frappe.get_all(
				f"{parent_doctype} Item",
				filters={"parenttype": parent_doctype, "parent": parent_doctype_name},
				fields=["name", "rate"],
				as_list=True,
			)
		)
	result = accounts_controller.update_child_qty_rate(
		parent_doctype, trans_items, parent_doctype_name, child_docname
	)
	if guarded:
		doc = frappe.get_doc(parent_doctype, parent_doctype_name)
		if _approval_needed(doc):
			changed = [
				item
				for item in doc.items
				if item.name not in previous
				or _below(flt(previous[item.name]), flt(item.rate), item.precision("rate"))
			]
			if changed and (lines := _below_reference_items(doc, changed)):
				_refuse([_("Prix sous la référence pour : {0}.").format("; ".join(lines))])
	return result


# B. Salespeople limited to their own customers
# ---------------------------------------------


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


@request_cache
def _user_sales_persons(user: str) -> tuple[str, ...]:
	"""The enabled Sales Persons linked to an Employee whose `user_id` is the user (in ERPNext v16
	a Sales Person has no direct link to a User). Read once per request."""
	return tuple(
		frappe.db.sql_list(
			"""
			select sp.name from `tabSales Person` sp
			inner join `tabEmployee` emp on emp.name = sp.employee
			where sp.enabled = 1 and emp.user_id = %s
			order by sp.name
			""",
			user,
		)
	)


def _customer_in(column: str, user: str) -> str:
	"""`column` is a customer whose sales team holds one of the user's sales persons. A user
	without any sales person has no customer."""
	sales_persons = _user_sales_persons(user)
	if not sales_persons:
		return "1 = 0"
	literals = ", ".join(frappe.db.escape(name) for name in sales_persons)
	return (
		f"{column} in (select st.parent from `tabSales Team` st"
		f" where st.parenttype = 'Customer' and st.sales_person in ({literals}))"
	)


def _owned(doctype: str, user: str) -> str:
	return f"`tab{doctype}`.`owner` = {frappe.db.escape(user)}"


def _linked_customer_condition(doctype: str, user: str) -> str:
	"""Contact and Address: no link to a Customer, a link to one of the user's customers, or
	created by the user."""
	links = (
		f"select 1 from `tabDynamic Link` dl where dl.parenttype = {frappe.db.escape(doctype)}"
		f" and dl.parent = `tab{doctype}`.`name` and dl.link_doctype = 'Customer'"
	)
	return (
		f"({_owned(doctype, user)} or not exists ({links})"
		f" or exists ({links} and {_customer_in('dl.link_name', user)}))"
	)


def _condition(doctype: str, user: str) -> str:
	if doctype == "Customer":
		return _customer_in("`tabCustomer`.`name`", user)
	if doctype == "Quotation":
		return (
			f"((`tabQuotation`.`quotation_to` = 'Customer'"
			f" and {_customer_in('`tabQuotation`.`party_name`', user)}) or {_owned(doctype, user)})"
		)
	if doctype == "Payment Entry":
		return (
			f"(ifnull(`tabPayment Entry`.`party_type`, '') != 'Customer'"
			f" or {_customer_in('`tabPayment Entry`.`party`', user)} or {_owned(doctype, user)})"
		)
	if doctype in ("Contact", "Address"):
		return _linked_customer_condition(doctype, user)
	# Sales Order, Sales Invoice, Delivery Note, POS Invoice
	return f"({_customer_in(f'`tab{doctype}`.`customer`', user)} or {_owned(doctype, user)})"


def _query_conditions(doctype: str, user=None) -> str:
	user = user or frappe.session.user
	return _condition(doctype, user) if _is_limited(user) else ""


def customer_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Customer", user)


def quotation_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Quotation", user)


def sales_order_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Sales Order", user)


def sales_invoice_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Sales Invoice", user)


def delivery_note_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Delivery Note", user)


def pos_invoice_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("POS Invoice", user)


def payment_entry_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Payment Entry", user)


def contact_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Contact", user)


def address_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Address", user)


def has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	"""has_permission of every DocType above: a saved document passes when its row meets the same
	condition as the list; a new one when the user creates it for themselves."""
	user = user or frappe.session.user
	if not _is_limited(user):
		return True
	if doc.is_new() if hasattr(doc, "is_new") else doc.get("__islocal"):
		if doc.doctype == "Customer":
			# allowed when its sales team is empty (the user's sales person is added before insert)
			# or holds one of theirs; otherwise they could not open it once saved
			team = {row.sales_person for row in doc.get("sales_team") or []}
			sales_persons = set(_user_sales_persons(user))
			return bool(sales_persons) and (not team or bool(team & sales_persons))
		# Frappe sets the owner of a new document before checking "create"
		return (doc.get("owner") or user) == user
	return bool(
		frappe.db.sql(
			f"select 1 from `tab{doc.doctype}` where `tab{doc.doctype}`.`name` = %s"
			f" and {_condition(doc.doctype, user)} limit 1",
			doc.name,
		)
	)


def add_sales_person_to_new_customer(doc, method=None):
	"""before_insert of Customer: a limited salesperson's new customer (quick entry, or made from
	a lead's quotation with permissions ignored) gets their sales person, so it stays theirs."""
	user = frappe.session.user
	if doc.get("sales_team") or not _is_limited(user):
		return
	if sales_persons := _user_sales_persons(user):
		doc.append("sales_team", {"sales_person": sales_persons[0], "allocated_percentage": 100})
