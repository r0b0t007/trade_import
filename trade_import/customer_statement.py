"""Relevé de compte client (CHW-390): a client's ledger for a period, as a French PDF.

The figures are ERPNext's: the General Ledger of the client (opening balance, entries, total,
closing balance) and the ageing of what it owes, as « Process Statement Of Accounts » computes
them. This module adds the French layout (Print Format « Releve de compte client », which can also
be chosen on a Process Statement Of Accounts) and the « Relevé de compte » button of the client
form, which gives the statement of one client without preparing a batch.

Unlike the batch, the button also gives a statement for a period without any entry: the opening
balance is then what the client is told it owes.

Permissions: the user needs to read the client, so a salesperson limited to their own clients
(trade_import.sales_controls) only gets theirs, and to read Sales Invoices or Sales Orders (ERPNext
gives a salesperson the orders, not the invoices). The ledger rows are read for that one client
only, whatever the user's own access to the General Ledger report.

The layout lives in the print format's .html file. Frappe reads that file when it prints a document,
but ERPNext's statement reads the `html` field of the Print Format record, which a standard print
format leaves empty: `sync_print_format_html` copies the file into the record after each migration
and at installation.

PDF: with the generator set on the print format (Chromium); wkhtmltopdf only where a site has no
other generator.
"""

import frappe
from erpnext import get_company_currency
from erpnext.accounts.doctype.process_statement_of_accounts.process_statement_of_accounts import (
	get_common_filters,
	get_gl_filters,
	get_html,
	set_ageing,
)
from erpnext.accounts.party import get_party_account_currency
from erpnext.accounts.report.general_ledger.general_ledger import execute as general_ledger
from frappe import _
from frappe.utils import get_first_day, getdate, nowdate
from frappe.utils.pdf import get_chrome_pdf, get_pdf
from frappe.utils.print_utils import resolve_pdf_generator

PRINT_FORMAT = "Releve de compte client"
# reading either one makes the user someone who sells to the client or keeps its account
SELLING_DOCTYPES = ("Sales Invoice", "Sales Order")


def sync_print_format_html() -> None:
	"""after_migrate and after_install: the layout file into the Print Format record."""
	if not frappe.db.exists("Print Format", PRINT_FORMAT):
		return
	path = frappe.get_app_path(
		"trade_import",
		"trade_import",
		"print_format",
		"releve_de_compte_client",
		"releve_de_compte_client.html",
	)
	with open(path, encoding="utf-8") as file:
		html = file.read()
	if frappe.db.get_value("Print Format", PRINT_FORMAT, "html") != html:
		frappe.db.set_value("Print Format", PRINT_FORMAT, "html", html, update_modified=False)
		frappe.clear_document_cache("Print Format", PRINT_FORMAT)


def _statement_doc(customer: str, company: str, from_date, to_date):
	"""A Process Statement Of Accounts that is never saved: the settings ERPNext's own rendering
	reads, for one client."""
	doc = frappe.new_doc("Process Statement Of Accounts")
	doc.update(
		{
			"company": company,
			"report": "General Ledger",
			"from_date": from_date,
			"to_date": to_date,
			"categorize_by": "Categorize by Voucher (Consolidated)",
			"print_format": PRINT_FORMAT,
			"orientation": "Portrait",
			"include_ageing": 1,
			"ageing_based_on": "Due Date",
			"letter_head": frappe.db.get_value("Letter Head", {"is_default": 1, "disabled": 0}, "name"),
		}
	)
	# never saved, so never named: a letter head that prints the document's name gets the client
	doc.name = customer
	doc.append(
		"customers",
		{
			"customer": customer,
			"customer_name": frappe.db.get_value("Customer", customer, "customer_name"),
		},
	)
	return doc


def get_statement_html(customer: str, company: str, from_date, to_date) -> str:
	doc = _statement_doc(customer, company, getdate(from_date), getdate(to_date))
	entry = doc.customers[0]
	currency = get_party_account_currency("Customer", customer, company) or get_company_currency(company)
	filters = get_common_filters(doc)
	filters.update(get_gl_filters(doc, entry, frappe.db.get_value("Customer", customer, "tax_id"), currency))
	columns, rows = general_ledger(filters)[:2]
	return get_html(doc, filters, entry, columns, rows, set_ageing(doc, entry))


def _check_permission(customer: str) -> None:
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	if not any(frappe.has_permission(doctype, "read") for doctype in SELLING_DOCTYPES):
		raise frappe.PermissionError(_("Vous n'avez pas accès aux ventes de ce client."))


def _dates(from_date, to_date) -> tuple:
	to_date = getdate(to_date or nowdate())
	from_date = getdate(from_date) if from_date else get_first_day(to_date.replace(month=1))
	if from_date > to_date:
		frappe.throw(_("La date de début est après la date de fin."))
	return from_date, to_date


def _company(company: str | None) -> str:
	company = company or frappe.defaults.get_user_default("company")
	if not company:
		frappe.throw(_("Choisissez la société."))
	return company


def get_statement_pdf(customer: str, company: str, from_date, to_date) -> bytes:
	html = get_statement_html(customer, company, from_date, to_date)
	print_format = frappe.get_cached_doc("Print Format", PRINT_FORMAT)
	options = {"orientation": "Portrait"}
	if resolve_pdf_generator(print_format) == "chrome":
		return get_chrome_pdf(
			print_format=PRINT_FORMAT, html=html, options=options, output=None, pdf_generator="chrome"
		)
	return get_pdf(html, options)


@frappe.whitelist()
def download_statement(
	customer: str, company: str | None = None, from_date: str | None = None, to_date: str | None = None
):
	"""The client's statement as a PDF, from the first day of the year of `to_date` (today) when
	no start date is given."""
	_check_permission(customer)
	from_date, to_date = _dates(from_date, to_date)
	pdf = get_statement_pdf(customer, _company(company), from_date, to_date)
	frappe.local.response.filename = _("Relevé de compte {0} {1}.pdf").format(customer, to_date)
	frappe.local.response.filecontent = pdf
	frappe.local.response.type = "pdf"
