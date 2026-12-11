"""Two sales controls driven by Trade Import Settings (section « Ventes »), both off by default.

A. Selling below the reference price needs an approving role. When `role_vente_sous_prix_liste` is
   set, a Quotation, Sales Order, Sales Invoice or POS Invoice can only be submitted by a user with
   that role when:
   - an item's rate is below its reference price by more than one smallest unit of the rate
     precision (0.01 for 2 decimals);
   - an item has no reference price, unless `autoriser_vente_sans_prix_reference` is on (an
     opt-out, so an unset field or a tenant fixture without it keeps the approval);
   - the document has a header discount.
   Saving a draft stays allowed: a salesperson prepares the document and the approver submits it.
   System Manager is not exempt: only the role set here approves.

   Reference price: the item's price on `liste_prix_reference` when set. When empty, on the
   customer's default price list (customer, then customer group, as ERPNext picks it), then the
   Selling Settings default, then the document's own list. Either way the price is read from Item
   Price with ERPNext's own lookup (UOM and packing unit, party price, variant template) and
   converted to the document's currency at the system exchange rate of the document's date
   (Currency Exchange, ERPNext's get_exchange_rate for selling), never with the document's own
   editable conversion rates; without such a rate the document is refused. When no Currency
   Exchange record covers the date, ERPNext's get_exchange_rate may call the external provider set
   in Currency Exchange Settings, from inside before_submit; a failure is logged and refused. The document's
   `price_list_rate` (which the client can send) and its choice of price list prove nothing. A
   document on a cheaper list than the customer's therefore needs approval. The customer's own
   price (a client price, trade_import.client_prices) is the reference while it is valid; on a
   document dated before today, a client price that has ended or gone up since gives way to the
   higher of the customer's price then and today.

   Taxes: ERPNext has no HT/TTC flag on a price list. `liste_prix_reference_ttc` says the
   reference prices include VAT. A row's rate includes VAT when the document has taxes "included in
   the printed rate". The comparison is made HT with HT or TTC with TTC, from the document's "On Net
   Total" taxes (with the item's own tax template rates). With an included tax of another charge
   type, ERPNext's net rate of the row is used as the HT rate; it also takes the header discount
   off, which can only make the check stricter.

   Not checked:
   - returns and credit notes: they give back what was sold, at the price it was sold;
   - Sales Invoices consolidated from POS Invoices: built by the POS merge log from POS Invoices
     already checked at their own submission;
   - Delivery Notes: prices are approved on the order or the invoice, the invoice of a delivery
     note is checked;
   - free items of a product-discount pricing rule.

   A row made with a pricing rule passes when its rate is at least what the rules give (Rate
   rules, discount percentages and amounts read from the rules, in their most favourable reading
   when several apply). Only rules named on the row that ERPNext itself selects for that row
   (item, customer, quantity, company, dates, coupon) count, and none when the document ignores
   pricing rules: a rule name typed into the row proves nothing. A row made from a submitted
   source document (an order's row in `so_detail`, a quotation's in `quotation_item`) passes when
   the source is for the same customer, item and UOM and the rate is the same or higher: the source
   was submitted, so approved if it needed approval. A header discount passes when every row comes
   from such sources, with the same « appliquer la remise sur » and no smaller percentage; a
   discount amount is shared out: what other submitted documents made from the same sources
   already took is deducted.

   POS Invoice: checked like a Sales Invoice, so a cashier who sells below the reference needs the
   role. To keep cashiers at list price, disable rate and discount changes in the POS Profile.

   « Mise à jour des articles » on a submitted Quotation or Sales Order (ERPNext
   update_child_qty_rate) changes rows without a new submission: it is overridden to re-check,
   after ERPNext's update and in the same transaction, every new row and every row whose rate went
   down (by any amount: no tolerance, so it cannot be lowered a cent at a time), whose UOM or
   conversion factor changed, or whose quantity went up. An approval covers the quantity approved:
   raising it, or adding rows under a header discount, needs the role again.

B. Salespeople limited to their own customers. When `limiter_commerciaux` is on, a user with
   `role_commercial_limite` sees only the customers whose sales team holds one of their sales
   persons, and only the quotations, orders, delivery notes, invoices, POS invoices, customer
   payment entries, contacts and addresses of those customers, or that they created, and only the
   client prices (Item Price with a customer) of those customers or that they created. A customer
   created by such a user (quick entry, or from a lead's quotation) gets their sales person in its
   sales team. System Manager is exempt from this restriction (not from A). Script reports
   (Accounts Receivable, Sales Analytics, Sales Register...) do not go through these rules:
   restrict them by report roles.

Every permission rule here only denies, on top of Frappe's and ERPNext's own: Frappe ANDs the
`permission_query_conditions` of all apps (frappe/database/query.py), and refuses a document as
soon as one `has_permission` hook returns a falsy value (frappe.permissions.has_controller_permissions).
"""

import json

import frappe
from erpnext.accounts.doctype.pricing_rule.pricing_rule import update_args_for_pricing_rule
from erpnext.accounts.doctype.pricing_rule.utils import get_applied_pricing_rules, get_pricing_rules
from erpnext.accounts.party import get_default_price_list
from erpnext.controllers import accounts_controller
from erpnext.selling.doctype.quotation.quotation import get_existing_customer_name
from erpnext.setup.utils import get_exchange_rate
from erpnext.stock.get_item_details import get_price_list_rate_for
from frappe import _
from frappe.utils import cint, flt, fmt_money, format_date, getdate, nowdate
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


def _document_date(doc):
	return doc.get("transaction_date") or doc.get("posting_date") or nowdate()


def _to_document_currency(doc, currency: str | None) -> float:
	"""Factor that turns an amount in `currency` into the document's currency, at the system rate of
	the document's date. The document's own conversion rates are typed by the user, so they are not
	used. No rate: refused, the reference price cannot be known."""
	if not currency or currency == doc.get("currency"):
		return 1.0
	date = _document_date(doc)
	try:
		rate = flt(get_exchange_rate(currency, doc.currency, date, "for_selling"))
	except Exception:
		# refused below either way; keep the cause (an unreachable provider, a bad setting...)
		frappe.log_error(
			title=_("Taux de change introuvable pour le contrôle des prix"),
			message=frappe.get_traceback(),
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)
		rate = 0.0
	if rate <= 0:
		frappe.throw(
			_(
				"Aucun taux de change de {0} vers {1} au {2} : le prix de référence ne peut pas être "
				"converti. Enregistrez ce taux dans Change de devise, puis validez à nouveau."
			).format(currency, doc.currency, format_date(date)),
			BelowPriceListError,
			title=_("Validation requise"),
		)
	return rate


def list_price(doc, item, price_list: str, customer: str | None, date=None) -> float | None:
	"""The item's price on `price_list` in the row's UOM and the list's currency, at `date` (the
	document's by default); None if none.

	ERPNext's own lookup: dates, UOM and packing unit, variant template. With a `customer`, that
	customer's price comes first; without one, only the prices with no customer (the standard ones).
	"""
	ctx = frappe._dict(
		price_list=price_list,
		customer=customer,
		uom=item.get("uom"),
		stock_uom=item.get("stock_uom"),
		conversion_factor=flt(item.get("conversion_factor")) or 1.0,
		qty=item.get("qty"),
		transaction_date=date or _document_date(doc),
		batch_no=item.get("batch_no"),
		price_list_uom_dependant=frappe.get_cached_value("Price List", price_list, "price_not_uom_dependent"),
	)
	rate = get_price_list_rate_for(ctx, item.item_code)
	if rate is None and (template := frappe.get_cached_value("Item", item.item_code, "variant_of")):
		rate = get_price_list_rate_for(ctx, template)
	return rate


def _reference_rate(doc, item, price_list: str | None) -> float:
	"""The item's price on `price_list`, in the row's UOM and the document's currency; 0 if none."""
	if not price_list:
		return 0.0
	customer = _document_customer(doc)
	rate = list_price(doc, item, price_list, customer)
	if (
		customer
		and getdate(_document_date(doc)) < getdate(nowdate())
		and flt(rate) != flt(list_price(doc, item, price_list, None))
	):
		# A client price set the reference at the document's date. One that has ended (or gone up)
		# since approves nothing on a document dated back inside it: the higher of the client's
		# price then and now (the standard one when the client has none today).
		rate = max(flt(rate), flt(list_price(doc, item, price_list, customer, date=nowdate())))
	currency = frappe.get_cached_value("Price List", price_list, "currency")
	return flt(rate) * _to_document_currency(doc, currency)


def _selected_pricing_rules(doc, item, list_rate: float) -> set[str]:
	"""The pricing rules ERPNext itself selects for this row (item, customer, quantity, company,
	dates, coupon, conditions), whatever names the row carries. None when the document ignores
	pricing rules: ERPNext does not re-select them then, so the row's names were not checked."""
	if cint(doc.get("ignore_pricing_rule")) or not item.get("item_code"):
		return set()
	args = frappe._dict(
		doctype=doc.doctype,
		name=doc.name,
		parenttype=doc.doctype,
		parent=doc.name,
		child_docname=item.name,
		transaction_type="selling",
		item_code=item.item_code,
		qty=flt(item.get("qty")),
		stock_qty=flt(item.get("stock_qty"))
		or flt(item.get("qty")) * (flt(item.get("conversion_factor")) or 1),
		uom=item.get("uom"),
		stock_uom=item.get("stock_uom"),
		conversion_factor=flt(item.get("conversion_factor")) or 1.0,
		warehouse=item.get("warehouse"),
		# the reference price, not the row's price_list_rate the client may send
		price_list_rate=list_rate,
		customer=_document_customer(doc),
		quotation_to=doc.get("quotation_to"),
		customer_group=doc.get("customer_group"),
		territory=doc.get("territory"),
		company=doc.get("company"),
		currency=doc.get("currency"),
		conversion_rate=doc.get("conversion_rate"),
		price_list=doc.get("selling_price_list"),
		plc_conversion_rate=doc.get("plc_conversion_rate"),
		transaction_date=_document_date(doc),
		campaign=doc.get("campaign"),
		sales_partner=doc.get("sales_partner"),
		coupon_code=doc.get("coupon_code"),
	)
	update_args_for_pricing_rule(args)
	rules = get_pricing_rules(args, doc) or []
	return {rule if isinstance(rule, str) else rule.get("name") for rule in rules if rule}


def _pricing_rule_floor(doc, item, list_rate: float) -> float | None:
	"""The lowest rate the pricing rules of the row give, or None when none applies.

	Only the rules named on the row that ERPNext selects for it count. Rate rules give their rate
	(per the rule's UOM, as ERPNext applies it), discount rules take their percentage and amount off
	the reference price. Several rules are read in the way most favourable to the customer: the
	lowest rate, all discounts added up.
	"""
	named = {name.strip() for name in get_applied_pricing_rules(item.get("pricing_rules")) if name}
	names = named & _selected_pricing_rules(doc, item, list_rate) if named else set()
	date = getdate(_document_date(doc))
	rates, percentage, amount, found = [], 0.0, 0.0, False
	for name in sorted(names):
		rule = frappe.db.get_value(
			"Pricing Rule",
			name,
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
				"Pricing Rule Item Code", {"parent": name, "item_code": item.item_code}, "uom"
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


def _tax_fraction(doc, item, included: bool) -> float:
	"""The document's "On Net Total" tax rates for this row, included in the printed rate or not,
	as a fraction (0.2 for 20 %). The item's tax template rate wins over the row's, as in ERPNext."""
	try:
		item_rates = json.loads(item.get("item_tax_rate") or "{}") or {}
	except ValueError:
		item_rates = {}
	total = 0.0
	for tax in doc.get("taxes") or []:
		if (
			bool(cint(tax.get("included_in_print_rate"))) != included
			or tax.get("charge_type") != "On Net Total"
		):
			continue
		total += flt(
			item_rates[tax.account_head] if tax.get("account_head") in item_rates else tax.get("rate")
		)
	return total / 100


def _comparable_rate(doc, item, list_includes_tax: bool) -> float:
	"""The row's rate, HT when the reference list is HT and TTC when it is TTC."""
	rate = flt(item.rate)
	included = [tax for tax in doc.get("taxes") or [] if cint(tax.get("included_in_print_rate"))]
	if bool(included) == list_includes_tax:
		return rate
	if list_includes_tax:
		# an HT rate against a TTC list: add the document's taxes
		return rate * (1 + _tax_fraction(doc, item, included=False))
	if all(tax.get("charge_type") == "On Net Total" for tax in included):
		return rate / (1 + _tax_fraction(doc, item, included=True))
	# another kind of included tax: ERPNext's own HT rate (net of the header discount too)
	return flt(item.get("net_rate"))


def _below_reference_items(doc, items=None, use_sources=True) -> list[str]:
	"""One line per row sold under its reference price, or without one when that needs approval.

	With `use_sources` off, a row carried from an approved source is checked too (Update Items: a
	raised quantity was not part of that approval)."""
	settings = _settings()
	price_list = _reference_price_list(doc)
	missing_needs_approval = not cint(settings.get("autoriser_vente_sans_prix_reference"))
	list_includes_tax = bool(cint(settings.get("liste_prix_reference_ttc")))
	sources = _source_rows(doc) if use_sources else {}
	lines = []
	for item in doc.items if items is None else items:
		if cint(item.get("is_free_item")):
			continue  # given by a product-discount pricing rule
		precision = item.precision("rate")
		if _carried_from_source(doc, item, sources, precision):
			continue
		rate = flt(_comparable_rate(doc, item, list_includes_tax), precision)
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
		fields=["additional_discount_percentage", "discount_amount", "apply_discount_on"],
	)
	if len(source_docs) != len(parents):
		return False
	# 5 % of the grand total is not 5 % of the net total
	if any(
		(source.apply_discount_on or "") != (doc.get("apply_discount_on") or "") for source in source_docs
	):
		return False
	percentage = flt(doc.get("additional_discount_percentage"))
	if percentage:
		# the same discount as the approved source, or a smaller one
		pct_precision = doc.precision("additional_discount_percentage")
		return all(
			flt(percentage - flt(source.additional_discount_percentage), pct_precision) <= 0
			for source in source_docs
		)
	# an amount: what the sources granted, less what other documents made from them already took
	precision = doc.precision("discount_amount")
	left = sum(flt(source.discount_amount) for source in source_docs) - _discount_taken(doc, parents)
	return flt(flt(doc.discount_amount) - left, precision) <= 0


# Field of a row that names its source document, by DocType.
SOURCE_PARENT_FIELDS = {
	"Sales Order": "prevdoc_docname",
	"Sales Invoice": "sales_order",
	"POS Invoice": "sales_order",
}


def _discount_taken(doc, source_names: list[str]) -> float:
	"""Header discount amounts of the other submitted documents of this DocType made from the same
	source documents."""
	field = SOURCE_PARENT_FIELDS.get(doc.doctype)
	if not field or not source_names:
		return 0.0
	others = frappe.get_all(
		f"{doc.doctype} Item",
		filters={field: ("in", source_names), "docstatus": 1, "parent": ("!=", doc.name or "")},
		pluck="parent",
		distinct=True,
	)
	if not others:
		return 0.0
	filters = {"name": ("in", others), "docstatus": 1}
	if frappe.get_meta(doc.doctype).has_field("is_return"):
		filters["is_return"] = 0
	return sum(
		flt(amount) for amount in frappe.get_all(doc.doctype, filters=filters, pluck="discount_amount")
	)


def _has_header_discount(doc) -> bool:
	return flt(doc.get("discount_amount")) > 0 or flt(doc.get("additional_discount_percentage")) > 0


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
	if _has_header_discount(doc) and not _header_discount_carried(doc):
		problems.append(_("Remise globale sur le document."))
	if problems:
		_refuse(problems)


def _row_changed(item, before) -> bool:
	"""True when an Update Items call added the row, lowered its rate (by any amount), changed its UOM
	or conversion factor, or raised its quantity."""
	if not before:
		return True
	return (
		item.get("uom") != before.uom
		or flt(
			flt(item.get("conversion_factor")) - flt(before.conversion_factor),
			item.precision("conversion_factor"),
		)
		!= 0
		or flt(flt(item.rate) - flt(before.rate), item.precision("rate")) < 0
		or flt(flt(item.qty) - flt(before.qty), item.precision("qty")) > 0
	)


def _fixed_discount_spread_thinner(doc, previous: dict) -> bool:
	"""True when a fixed header discount (an amount, no percentage) now covers fewer goods: a row
	was deleted or a quantity lowered, so the same amount is a larger share of the total."""
	if not flt(doc.get("discount_amount")) or flt(doc.get("additional_discount_percentage")):
		return False
	current = {item.name: item for item in doc.items}
	for name, before in previous.items():
		item = current.get(name)
		if not item or flt(flt(item.qty) - flt(before.qty), item.precision("qty")) < 0:
			return True
	return False


@frappe.whitelist()
def update_child_qty_rate(
	parent_doctype: str, trans_items: str, parent_doctype_name: str, child_docname: str = "items"
):
	"""« Mise à jour des articles » of a submitted document (override of ERPNext's method).

	ERPNext saves each changed row, then the document, without a submission: the rows' previous
	values are gone by the time any document hook runs. They are read here first; once ERPNext has
	updated the document, every row it added or changed in a way that needs a new approval (see
	_row_changed) is checked as at submission. Added rows under a header discount, and deleted rows
	or lowered quantities under a fixed one (the same amount on fewer goods), need the role.
	A refusal rolls the whole update back with the request.
	"""
	guarded = parent_doctype in ("Quotation", "Sales Order") and child_docname == "items"
	previous = {}
	if guarded:
		previous = {
			row.name: row
			for row in frappe.get_all(
				f"{parent_doctype} Item",
				filters={"parenttype": parent_doctype, "parent": parent_doctype_name},
				fields=["name", "rate", "uom", "conversion_factor", "qty"],
			)
		}
	result = accounts_controller.update_child_qty_rate(
		parent_doctype, trans_items, parent_doctype_name, child_docname
	)
	if guarded:
		doc = frappe.get_doc(parent_doctype, parent_doctype_name)
		if _approval_needed(doc):
			changed = [item for item in doc.items if _row_changed(item, previous.get(item.name))]
			problems = []
			if changed and (lines := _below_reference_items(doc, changed, use_sources=False)):
				problems.append(_("Prix sous la référence pour : {0}.").format("; ".join(lines)))
			if any(item.name not in previous for item in doc.items) and _has_header_discount(doc):
				problems.append(_("Articles ajoutés sous une remise globale."))
			if _fixed_discount_spread_thinner(doc, previous):
				problems.append(
					_(
						"Remise globale fixe répartie sur moins d'articles (ligne supprimée ou quantité réduite)."
					)
				)
			if problems:
				_refuse(problems)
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
	if doctype == "Item Price":
		# standard prices stay visible; a client price only for the user's customers
		return (
			f"(ifnull(`tabItem Price`.`customer`, '') = ''"
			f" or {_customer_in('`tabItem Price`.`customer`', user)} or {_owned(doctype, user)})"
		)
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


def item_price_query_conditions(user=None, doctype=None) -> str:
	return _query_conditions("Item Price", user)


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
