"""Relevé de compte client (CHW-390): a client's ledger for a period, as a French PDF.

The figures are ERPNext's: the General Ledger of the client (opening balance, entries, total,
closing balance) and the ageing of what it owes, as « Process Statement Of Accounts » computes
them. This module adds the French layout (Print Format « Releve de compte client », which can also
be chosen on a Process Statement Of Accounts) and the « Relevé de compte » button of the client
form, which gives the statement of one client without preparing a batch.

Unlike the batch, the button also gives a statement for a period without any entry: the opening
balance is then what the client is told it owes.

Permissions: the user needs to read the client, so a salesperson limited to their own clients
(trade_import.sales_controls) only gets theirs, the company, and the General Ledger's entries
(GL Entry: the accounting roles). ERPNext's General Ledger applies the user's own permissions to
the rows, so the button asks for that right up front instead of ending on a refusal. « Select » on
GL Entry is enough: a role that should print statements without opening the ledger itself (its
cost of goods sold lines among others) gets select only. The ageing under the balance is
ERPNext's Accounts Receivable, which lists the Journal Entries with the user's permissions: select
on Journal Entry is asked for too, for the same reason. A salesperson
without them asks accounting for the statement. A user whose permissions hide some of the client's
entries (a cost centre, a project) is refused too: the balance would leave them out while the
ageing counts them, and the client would get a statement that does not add up.

Not covered: an entry posted to a finance book. ERPNext's General Ledger leaves it out here, as on
its own statement, while the ageing counts it. Finance books are for depreciation, not for clients.

The layout lives in the print format's .html file. Frappe reads that file when it prints a document,
but ERPNext's statement reads the `html` field of the Print Format record, which a standard print
format leaves empty: `sync_print_format_html` copies the file into the record after each migration
and at installation.

PDF: made with Chromium, the generator set on the print format.
"""

import re
import unicodedata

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
from erpnext.accounts.report.utils import has_gl_entry_restrictions
from frappe import _
from frappe.utils import escape_html, get_first_day, getdate, nowdate
from frappe.utils.pdf import get_chrome_pdf

PRINT_FORMAT = "Releve de compte client"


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
	# a fixed path inside this app, read with Frappe's own reader
	html = frappe.read_file(path, raise_not_found=True)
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
	doc.append(
		"customers",
		{
			"customer": customer,
			"customer_name": frappe.db.get_value("Customer", customer, "customer_name"),
		},
	)
	return doc


def get_statement_html(
	customer: str, company: str, from_date, to_date, categorize_by: str | None = None
) -> str:
	doc = _statement_doc(customer, company, getdate(from_date), getdate(to_date))
	if categorize_by:
		doc.categorize_by = categorize_by
	entry = doc.customers[0]
	currency = get_party_account_currency("Customer", customer, company) or get_company_currency(company)
	filters = get_common_filters(doc)
	filters.update(get_gl_filters(doc, entry, frappe.db.get_value("Customer", customer, "tax_id"), currency))
	columns, rows = general_ledger(filters)[:2]
	ageing = set_ageing(doc, entry)
	return get_html(_for_letter_head(doc), filters, entry, columns, rows, ageing)


def _for_letter_head(doc):
	"""ERPNext renders the letter head with the statement as `doc`. A letter head that names the
	document it heads (ERPNext's own prints `{{ doc.doctype }}` and `{{ doc.name }}`) would print
	« Process Statement Of Accounts », in English, as the title. A plain copy whose type reads
	« Relevé de compte » and whose name is the client's: `get_html` only reads settings off it
	(report, print format, letter head, ageing, terms).

	For a tenant's own letter head: `doc.doctype` and `doc.name` are display text, already escaped
	(Frappe's templates do not escape), so do not pipe them through `e` again; look the client up
	with `doc.customers[0].customer`, not `doc.name`."""
	copy = doc.as_dict()
	row = doc.customers[0]
	copy.doctype = escape_html(_("Relevé de compte"))
	copy.name = escape_html(row.customer_name or row.customer)
	return copy


def _check_permission(customer: str, company: str) -> None:
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	frappe.has_permission("Company", "read", doc=company, throw=True)
	if not all(_can_list(doctype) for doctype in ("GL Entry", "Journal Entry")):
		raise frappe.PermissionError(
			_(
				"Le relevé de compte demande l'accès au grand livre et aux écritures de journal :"
				" demandez-le à la comptabilité."
			)
		)
	if has_gl_entry_restrictions() and _hidden_entries(customer, company):
		raise frappe.PermissionError(
			_(
				"Votre accès au grand livre est restreint (centre de coût, projet…) et ne couvre pas"
				" toutes les écritures de ce client : le relevé serait incomplet. Demandez-le à un"
				" utilisateur de la comptabilité sans cette restriction."
			)
		)


def _can_list(doctype: str) -> bool:
	return bool(frappe.has_permission(doctype, "read") or frappe.has_permission(doctype, "select"))


def _hidden_entries(customer: str, company: str) -> int:
	"""How many of the client's ledger entries the user's own permissions hide. ERPNext's General
	Ledger leaves those out of the balance, while the ageing below it counts everything."""
	filters = {"party_type": "Customer", "party": customer, "company": company, "is_cancelled": 0}
	visible = frappe.get_list("GL Entry", filters=filters, pluck="name", limit=0)
	return frappe.db.count("GL Entry", filters) - len(visible)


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
	return get_chrome_pdf(
		print_format=PRINT_FORMAT,
		html=html,
		options={"orientation": "Portrait"},
		output=None,
		pdf_generator="chrome",
	)


def statement_filename(customer: str, to_date) -> str:
	"""ASCII letters, digits and dashes only: Frappe's PDF response mangles accents, and a client id
	can hold anything, a line break included."""
	plain = unicodedata.normalize("NFKD", customer).encode("ascii", "ignore").decode()
	slug = re.sub(r"[^A-Za-z0-9]+", "-", plain).strip("-").lower()[:60] or "client"
	return f"releve-de-compte-{slug}-{to_date}.pdf"


@frappe.whitelist()
def download_statement(
	customer: str, company: str | None = None, from_date: str | None = None, to_date: str | None = None
):
	"""The client's statement as a PDF, from the first day of the year of `to_date` (today) when
	no start date is given."""
	company = _company(company)
	_check_permission(customer, company)
	from_date, to_date = _dates(from_date, to_date)
	pdf = get_statement_pdf(customer, company, from_date, to_date)
	frappe.local.response.filename = statement_filename(customer, to_date)
	frappe.local.response.filecontent = pdf
	frappe.local.response.type = "pdf"
