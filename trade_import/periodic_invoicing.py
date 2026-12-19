"""Periodic invoicing of delivery notes (CHW-388).

A client is invoiced at each delivery or once per period: « Mode de facturation » on the client
(Custom Field, « À la livraison » by default). Whatever the mode, « Facturer les BL » makes one
draft Sales Invoice from the client's submitted delivery notes that are not invoiced yet, up to a
date. The draft is reviewed and submitted by hand: nothing is posted here.

What goes on the invoice:
- delivery notes of the client and the company, submitted, not closed, not returns, dated up to
  the end date, with a quantity left to invoice (delivered, less invoiced, less returned), as
  ERPNext's own « Sales Invoice from Delivery Note » counts it;
- one invoice per currency and per sales taxes template: an invoice has one of each;
- a delivery note already on a draft invoice is left out and reported, so running the action twice
  does not invoice it twice;
- the remarks of the invoice list each delivery note with its date.

Return delivery notes are not invoiced here: a return made before the invoice lowers the quantity
invoiced, a return made after it needs its credit note.

The batch run does the same for every client in « Périodique » mode the user can read. A client
whose invoice is refused (a validation of ERPNext or of another app) is reported and does not stop
the others.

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
from frappe.utils import flt, format_date, getdate, nowdate
from frappe.utils.messages import clear_last_message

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
			delivery_note.taxes_and_charges,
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


def _make_invoice(delivery_notes: list[frappe._dict]) -> str:
	invoice = None
	for row in delivery_notes:
		invoice = make_sales_invoice(row.name, invoice)
	invoice.flags.periodic_invoicing = True
	invoice.remarks = _remarks(delivery_notes)
	invoice.insert()
	return invoice.name


def _invoice_customer(customer: str, company: str, to_date) -> frappe._dict:
	result = frappe._dict(customer=customer, invoices=[], delivery_notes=[], skipped=[], error=None)
	pending = get_unbilled_delivery_notes(customer, company, to_date)
	drafts = _draft_invoices([row.name for row in pending])
	groups: dict[tuple, list] = {}
	for row in pending:
		if row.name in drafts:
			result.skipped.append({"delivery_note": row.name, "sales_invoice": drafts[row.name]})
			continue
		groups.setdefault((row.currency, row.taxes_and_charges or ""), []).append(row)
	for rows in groups.values():
		result.invoices.append(_make_invoice(rows))
		result.delivery_notes += [row.name for row in rows]
	return result


def _company(company: str | None) -> str:
	company = company or frappe.defaults.get_user_default("company")
	if not company:
		frappe.throw(_("Choisissez la société à facturer."))
	return company


@frappe.whitelist()
def make_periodic_invoice(customer: str, to_date: str | None = None, company: str | None = None) -> dict:
	"""One draft Sales Invoice (one per currency and taxes template) from the client's uninvoiced
	delivery notes dated up to `to_date` (today when empty)."""
	frappe.has_permission("Sales Invoice", "create", throw=True)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	return _invoice_customer(customer, _company(company), getdate(to_date or nowdate()))


@frappe.whitelist()
def make_periodic_invoices(
	to_date: str | None = None, company: str | None = None, periode: str | None = None
) -> list[dict]:
	"""`make_periodic_invoice` for every « Périodique » client the user can read, optionally only
	those of one period. Clients with nothing to invoice are left out of the result."""
	frappe.has_permission("Sales Invoice", "create", throw=True)
	company = _company(company)
	to_date = getdate(to_date or nowdate())
	filters = {MODE_FIELD: PERIODIC, "disabled": 0}
	if periode:
		filters[PERIOD_FIELD] = periode
	results = []
	for customer in frappe.get_list("Customer", filters=filters, pluck="name", order_by="name", limit=0):
		savepoint = "periodic_invoice"
		frappe.db.savepoint(savepoint)
		try:
			result = _invoice_customer(customer, company, to_date)
		except frappe.ValidationError as error:
			# one client's refused invoice is reported, the others are still invoiced
			frappe.db.rollback(save_point=savepoint)
			clear_last_message()
			result = frappe._dict(
				customer=customer, invoices=[], delivery_notes=[], skipped=[], error=str(error)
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
	others = [name for name in others if name not in _draft_invoices(others)]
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
