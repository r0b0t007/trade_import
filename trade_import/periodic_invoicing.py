"""Periodic invoicing of delivery notes (CHW-388).

A client is invoiced at each delivery or once per period: « Mode de facturation » on the client
(Custom Field, « À la livraison » by default). Whatever the mode, « Facturer les BL » makes one
draft Sales Invoice from the client's submitted delivery notes that are not invoiced yet, up to a
date. The draft is reviewed and submitted by hand: nothing is posted here.

What goes on the invoice:
- delivery notes of the client and the company, submitted, not closed, not returns, dated up to
  the end date, with a quantity left to invoice (delivered, less invoiced, less returned), as
  ERPNext's own « Sales Invoice from Delivery Note » counts it;
- delivery notes are put on the same invoice only when the invoice can stand for each of them:
  same currency and exchange rate, same tax rows (charge type, account, rate, tax category) and
  same header discount percentage;
- a fixed charge (an « Actual » tax row, such as a transport amount per delivery) is added up:
  three notes with 50 of transport each give one invoice with 150. ERPNext alone would keep the
  last note's 50. The charge of a note that is already partly invoiced is left out: it went on
  that note's first invoice;
- a delivery note with a fixed discount amount gets an invoice of its own: the amount cannot be
  spread over the other notes;
- the other header fields (price list, cost centre, project, addresses, sales partner, payment
  terms) are those of the last delivery note of the invoice, as when ERPNext's « Get Items From »
  adds several notes to an invoice;
- the invoice date is the one asked for (today by default) and the due date is counted from it;
- a delivery note already on a draft invoice is left out and reported, so running the action twice
  does not invoice it twice;
- the remarks of the invoice list each delivery note with its date.

Return delivery notes are not invoiced here: a return made before the invoice lowers the quantity
invoiced, a return made after it needs its credit note.

The batch run does the same for every client in « Périodique » mode the user can read. A client
whose invoice is refused (a validation of ERPNext or of another app) is reported and does not stop
the others.

The two actions hold a lock per site while they run, so two users do not make two drafts of the
same delivery notes at the same moment (ERPNext would refuse the second at submission anyway).

A hand-made invoice from a delivery note of a « Périodique » client gets a warning when it leaves
other delivery notes of the client uninvoiced. It never blocks: the same client can be invoiced
both ways.

Permissions: the user needs to create Sales Invoices and to read the client, so a salesperson
limited to their own clients (trade_import.sales_controls) only invoices those.
"""

import frappe
from erpnext.stock.doctype.delivery_note.delivery_note import (
	get_invoiced_qty_map,
	get_returned_qty_map,
	make_sales_invoice,
)
from frappe import _
from frappe.utils import flt, format_date, getdate, nowdate, strip_html
from frappe.utils.synchronization import filelock

MODE_FIELD = "mode_facturation"
PERIOD_FIELD = "periode_facturation"
PERIODIC = "Périodique"


def is_periodic(customer: str | None) -> bool:
	if not customer:
		return False
	return frappe.get_cached_doc("Customer", customer).get(MODE_FIELD) == PERIODIC


def _has_quantity_to_invoice(delivery_note: str) -> bool:
	invoiced = get_invoiced_qty_map(delivery_note)
	returned = get_returned_qty_map(delivery_note)
	rows = frappe.get_all(
		"Delivery Note Item",
		filters={"parent": delivery_note, "parenttype": "Delivery Note"},
		fields=["name", "qty", "si_detail"],
	)
	return any(
		not row.si_detail and flt(row.qty) - flt(invoiced.get(row.name)) - flt(returned.get(row.name)) > 0
		for row in rows
	)


def get_unbilled_delivery_notes(customer: str, company: str, to_date=None) -> list[frappe._dict]:
	"""The client's delivery notes with a quantity left to invoice, oldest first."""
	delivery_note = frappe.qb.DocType("Delivery Note")
	query = (
		frappe.qb.from_(delivery_note)
		.select(
			delivery_note.name,
			delivery_note.posting_date,
			delivery_note.currency,
			delivery_note.conversion_rate,
			delivery_note.per_billed,
			delivery_note.tax_category,
			delivery_note.apply_discount_on,
			delivery_note.additional_discount_percentage,
			delivery_note.discount_amount,
		)
		.where(delivery_note.docstatus == 1)
		.where(delivery_note.customer == customer)
		.where(delivery_note.company == company)
		.where(delivery_note.is_return == 0)
		.where(delivery_note.status != "Closed")
		.where(delivery_note.per_billed < 100)
		.orderby(delivery_note.posting_date)
		.orderby(delivery_note.posting_time)
		.orderby(delivery_note.name)
	)
	if to_date:
		query = query.where(delivery_note.posting_date <= getdate(to_date))
	return [row for row in query.run(as_dict=True) if _has_quantity_to_invoice(row.name)]


def _draft_invoices(delivery_notes: list[str], exclude: str | None = None) -> dict[str, str]:
	"""Delivery note -> a draft Sales Invoice that already holds one of its rows."""
	if not delivery_notes:
		return {}
	filters = {"docstatus": 0, "parenttype": "Sales Invoice", "delivery_note": ("in", delivery_notes)}
	if exclude:
		filters["parent"] = ("!=", exclude)
	rows = frappe.get_all("Sales Invoice Item", filters=filters, fields=["delivery_note", "parent"])
	return {row.delivery_note: row.parent for row in rows}


def _remarks(delivery_notes: list[frappe._dict]) -> str:
	listed = ", ".join(
		_("{0} du {1}").format(row.name, format_date(row.posting_date)) for row in delivery_notes
	)
	return _("Bons de livraison facturés : {0}").format(listed)


def _group_keys(delivery_notes: list[frappe._dict]) -> dict[str, tuple]:
	"""Delivery note -> what it must share with another note to be on the same invoice."""
	taxes: dict[str, list] = {}
	if delivery_notes:
		for tax in frappe.get_all(
			"Sales Taxes and Charges",
			filters={"parenttype": "Delivery Note", "parent": ("in", [row.name for row in delivery_notes])},
			fields=[
				"parent",
				"charge_type",
				"account_head",
				"cost_center",
				"rate",
				"included_in_print_rate",
				"row_id",
			],
			order_by="parent, idx",
		):
			# the amount of a fixed charge is not part of the key: it is added up on the invoice
			taxes.setdefault(tax.parent, []).append(
				(
					tax.charge_type,
					tax.account_head,
					tax.cost_center,
					flt(tax.rate),
					tax.included_in_print_rate,
					tax.row_id,
				)
			)
	keys = {}
	for row in delivery_notes:
		percentage = flt(row.additional_discount_percentage)
		if flt(row.discount_amount) and not percentage:
			keys[row.name] = ("alone", row.name)
			continue
		keys[row.name] = (
			row.currency,
			flt(row.conversion_rate, 9),
			row.tax_category or "",
			tuple(taxes.get(row.name, [])),
			(row.apply_discount_on, percentage) if percentage else None,
		)
	return keys


def _add_up_fixed_charges(invoice, delivery_notes: list[frappe._dict]) -> None:
	"""The invoice has the tax rows of the last note mapped. Its fixed charges become the sum of
	those of every note of the invoice (same rows, by `_group_keys`), a note already partly invoiced
	left out: its charge went on its first invoice."""
	rows = [tax for tax in invoice.get("taxes") or [] if tax.charge_type == "Actual"]
	if not rows:
		return
	fresh = [row.name for row in delivery_notes if not flt(row.per_billed)]
	totals: dict[int, float] = {}
	if fresh:
		for tax in frappe.get_all(
			"Sales Taxes and Charges",
			filters={"parenttype": "Delivery Note", "parent": ("in", fresh), "charge_type": "Actual"},
			fields=["idx", "tax_amount"],
		):
			totals[tax.idx] = totals.get(tax.idx, 0.0) + flt(tax.tax_amount)
	for tax in rows:
		tax.tax_amount = flt(totals.get(tax.idx), tax.precision("tax_amount"))


def _make_invoice(delivery_notes: list[frappe._dict], posting_date) -> str:
	invoice = None
	for row in delivery_notes:
		invoice = make_sales_invoice(row.name, invoice)
	_add_up_fixed_charges(invoice, delivery_notes)
	invoice.flags.periodic_invoicing = True
	invoice.set_posting_time = 1
	invoice.posting_date = posting_date
	# counted again from the invoice date, at validation
	invoice.due_date = None
	invoice.set("payment_schedule", [])
	invoice.remarks = _remarks(delivery_notes)
	invoice.insert()
	return invoice.name


def _invoice_customer(customer: str, company: str, to_date, posting_date) -> frappe._dict:
	result = frappe._dict(customer=customer, invoices=[], delivery_notes=[], skipped=[], error=None)
	pending = get_unbilled_delivery_notes(customer, company, to_date)
	drafts = _draft_invoices([row.name for row in pending])
	keys = _group_keys(pending)
	groups: dict[tuple, list] = {}
	for row in pending:
		if row.name in drafts:
			result.skipped.append({"delivery_note": row.name, "sales_invoice": drafts[row.name]})
			continue
		groups.setdefault(keys[row.name], []).append(row)
	for rows in groups.values():
		result.invoices.append(_make_invoice(rows, posting_date))
		result.delivery_notes += [row.name for row in rows]
	return result


def _lock():
	return filelock("trade_import_periodic_invoicing", timeout=60)


def _company(company: str | None) -> str:
	company = company or frappe.defaults.get_user_default("company")
	if not company:
		frappe.throw(_("Choisissez la société à facturer."))
	return company


@frappe.whitelist()
def make_periodic_invoice(
	customer: str,
	to_date: str | None = None,
	company: str | None = None,
	posting_date: str | None = None,
) -> dict:
	"""Draft Sales Invoices from the client's uninvoiced delivery notes dated up to `to_date`
	(today when empty), dated `posting_date` (today when empty). One invoice unless the delivery
	notes cannot share one (see the module's note)."""
	frappe.has_permission("Sales Invoice", "create", throw=True)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	company = _company(company)
	with _lock():
		return _invoice_customer(
			customer, company, getdate(to_date or nowdate()), getdate(posting_date or nowdate())
		)


@frappe.whitelist()
def make_periodic_invoices(
	to_date: str | None = None,
	company: str | None = None,
	periode: str | None = None,
	posting_date: str | None = None,
) -> list[dict]:
	"""`make_periodic_invoice` for every « Périodique » client the user can read, optionally only
	those of one period. Clients with nothing to invoice are left out of the result."""
	frappe.has_permission("Sales Invoice", "create", throw=True)
	company = _company(company)
	to_date = getdate(to_date or nowdate())
	posting_date = getdate(posting_date or nowdate())
	filters = {MODE_FIELD: PERIODIC, "disabled": 0}
	if periode:
		filters[PERIOD_FIELD] = periode
	results = []
	savepoint = "periodic_invoice"
	with _lock():
		for customer in frappe.get_list("Customer", filters=filters, pluck="name", order_by="name", limit=0):
			messages = len(frappe.local.message_log)
			frappe.db.savepoint(savepoint)
			try:
				result = _invoice_customer(customer, company, to_date, posting_date)
			except (frappe.ValidationError, frappe.PermissionError) as error:
				# one client's refused invoice is reported, the others are still invoiced
				frappe.db.rollback(save_point=savepoint)
				del frappe.local.message_log[messages:]
				result = frappe._dict(
					customer=customer,
					invoices=[],
					delivery_notes=[],
					skipped=[],
					error=strip_html(str(error)) or _("Facture refusée."),
				)
			if result.invoices or result.skipped or result.error:
				results.append(result)
	return results


def warn_other_unbilled_delivery_notes(doc, method=None):
	"""validate of Sales Invoice: a new invoice made by hand from delivery notes of a « Périodique »
	client, while other delivery notes of the client are not invoiced. A warning, never a refusal."""
	if not doc.is_new() or doc.flags.periodic_invoicing or doc.get("is_return"):
		return
	invoiced = {row.delivery_note for row in doc.get("items") or [] if row.get("delivery_note")}
	if not invoiced or not is_periodic(doc.get("customer")):
		return
	others = [
		row.name
		for row in get_unbilled_delivery_notes(doc.customer, doc.company, doc.get("posting_date"))
		if row.name not in invoiced
	]
	drafts = _draft_invoices(others)
	others = [name for name in others if name not in drafts]
	if not others:
		return
	frappe.msgprint(
		_(
			"Ce client est en facturation périodique et {0} autre(s) bon(s) de livraison ne sont pas"
			" facturés : {1}. Pour les facturer ensemble, utilisez « Facturer les BL » sur la fiche"
			" du client."
		).format(len(others), ", ".join(others)),
		title=_("Facturation périodique"),
		indicator="orange",
	)
