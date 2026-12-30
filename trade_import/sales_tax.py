"""TVA des ventes: always the company's default sales tax template (CHW-395).

Driven by Trade Import Settings (section « Ventes »), off by default:
- `tva_ventes_par_defaut`: quotes, orders, delivery notes and sales invoices carry the TVA of the
  default Sales Taxes and Charges Template of their company (« Par défaut »).
- `role_modifier_tva_ventes`: the only role (with the Administrator) that may change it. Empty:
  nobody.

The TVA rows are the tax rows computed on a rate (every charge type but « Actual »), and fixed
amounts posted to a tax account. The other fixed amounts (« Actual »: transport, other charges) are
not TVA and are left as they are, including the charges that periodic invoicing adds up from the
delivery notes.

On save and on submit (before_validate, so ERPNext computes the totals with the rows set here):
- A document with no TVA row gets the default template's, for every user. ERPNext's form adds them
  on screen, but its server adds them only when Accounts Settings' « add taxes from template » is
  on; documents made by an import or by code would otherwise carry no TVA.
- For a user without the role, the TVA rows must be the default template's, or those the document
  already had in the database (a draft whose TVA the role changed keeps it). Anything else is put
  back, with a message. The form shows the template and the TVA rows read-only to that user
  (public/js/tva_ventes.js).
- A return or a debit note made against a document (return_against) is held to the TVA rows of that
  document instead of the template's: ERPNext copies them when it makes the return.
- A company without an enabled default template cannot save sales documents while the setting is
  on: its users could not add the TVA on the locked form.
- Not concerned: opening invoices, POS invoices and their consolidated invoice, internal transfers.

Submitting a draft with the rows it was saved with keeps them (a draft whose TVA the role changed).

Known limits: a document mapped from another (an invoice from a delivery note, a delivery note from
an order) and saved by a user without the role gets the default TVA rows, even when the role had
changed those of the source. The TVA rows go first and the fixed charges after them: a template
whose TVA is computed on a previous row (row_id) is not supported, and fixed charges bear no TVA
(re-billed transport is a service item line, inside the net total). The item tax template of a row
(from the item) is locked on the form only.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

SETTINGS_DOCTYPE = "Trade Import Settings"
TEMPLATE_DOCTYPE = "Sales Taxes and Charges Template"
FIXED = "Actual"

# What makes two TVA rows charge the same TVA.
ROW_KEYS = ("charge_type", "account_head", "row_id", "included_in_print_rate")
# Not copied from a document's tax row.
BOOKKEEPING = ("name", "parent", "parentfield", "parenttype", "idx", "docstatus", "creation", "modified")


def apply_default_sales_tax(doc, method=None) -> None:
	"""before_validate of Quotation, Sales Order, Delivery Note and Sales Invoice: runs on save and on
	submit (a submit may carry changed rows), never after."""
	if not cint(frappe.get_cached_doc(SETTINGS_DOCTYPE).get("tva_ventes_par_defaut")):
		return
	if _not_concerned(doc):
		return
	template = default_template(doc.company)
	if not template:
		frappe.throw(
			_(
				"La société {0} n'a pas de modèle de taxes de vente par défaut actif : la TVA des ventes "
				"ne peut pas être appliquée. Cochez « Par défaut » sur son modèle de TVA."
			).format(doc.company),
			title=_("TVA des ventes"),
		)
	source = doc.get("return_against") if (doc.get("is_return") or doc.get("is_debit_note")) else None

	if not _tva_rows(doc.get("taxes") or []):
		if source:
			_put_tva(doc, doc.get("taxes_and_charges"), _source_tva_rows(doc.doctype, source))
		else:
			chosen = doc.get("taxes_and_charges") if may_change_tax() else None
			template = _usable(chosen, doc.company) or template
			_put_tva(doc, template, _template_rows(template, all_rows=not doc.get("taxes")))
		return
	if may_change_tax():
		return

	if source:
		expected, name = _source_tva_rows(doc.doctype, source), doc.get("taxes_and_charges")
	else:
		expected, name = _tva_rows(_template_rows(template)), template
	if _same_rows(_tva_rows(doc.taxes), expected) and doc.get("taxes_and_charges") == name:
		return
	if not doc.is_new() and _unchanged(doc):
		return
	_put_tva(doc, name, expected)
	role = frappe.get_cached_doc(SETTINGS_DOCTYPE).get("role_modifier_tva_ventes")
	frappe.msgprint(
		_("La TVA du document a été remise à celle de {0}.").format(source or template)
		+ " "
		+ (
			_("Seul le rôle {0} peut la modifier.").format(_(role))
			if role
			else _("Personne ne peut la modifier.")
		),
		alert=True,
	)


def _not_concerned(doc) -> bool:
	"""Documents whose taxes are not a sale's TVA, or are already settled: opening invoices (their
	amount includes the tax; ERPNext's tool flags them), POS invoices and their consolidated invoice
	(the POS invoices' TVA summed as fixed amounts), internal transfers."""
	return bool(
		doc.flags.dont_auto_add_taxes
		or doc.get("is_opening") == "Yes"
		or doc.get("is_pos")
		or doc.get("is_consolidated")
		or doc.get("is_internal_customer")
	)


def default_template(company: str | None) -> str | None:
	if not company:
		return None
	return frappe.db.get_value(TEMPLATE_DOCTYPE, {"company": company, "is_default": 1, "disabled": 0}, "name")


def may_change_tax(user: str | None = None) -> bool:
	"""May the user change the TVA of a sales document? Always when the setting is off."""
	user = user or frappe.session.user
	settings = frappe.get_cached_doc(SETTINGS_DOCTYPE)
	if not cint(settings.get("tva_ventes_par_defaut")) or user == "Administrator":
		return True
	role = settings.get("role_modifier_tva_ventes")
	return bool(role) and role in frappe.get_roles(user)


def extend_bootinfo(bootinfo) -> None:
	"""Whether the four sales forms show the TVA read-only to this user (public/js/tva_ventes.js)."""
	bootinfo.trade_import_tva_ventes = {"verrouillee": not may_change_tax()}


def _usable(template: str | None, company: str) -> str | None:
	"""The template when it is an enabled sales template of the company."""
	if not template:
		return None
	owner, disabled = frappe.db.get_value(TEMPLATE_DOCTYPE, template, ["company", "disabled"]) or (None, 1)
	return template if owner == company and not disabled else None


def _put_tva(doc, template: str | None, tva_rows: list[dict]) -> None:
	"""The given TVA rows first, then the document's own fixed charges."""
	tva = {id(row) for row in _tva_rows(doc.get("taxes") or [])}
	charges = [row.as_dict() for row in doc.get("taxes") or [] if id(row) not in tva]
	doc.taxes_and_charges = template
	doc.set("taxes", [])
	for row in tva_rows + [_copy(row) for row in charges]:
		doc.append("taxes", row)


def _template_rows(template: str, all_rows: bool = False) -> list[dict]:
	"""The template's rows: all of them for a document without any tax row, else its TVA rows."""
	from erpnext.controllers.accounts_controller import _get_taxes_and_charges

	rows = _get_taxes_and_charges(TEMPLATE_DOCTYPE, template)
	return rows if all_rows else _tva_rows(rows)


def _source_tva_rows(doctype: str, name: str) -> list[dict]:
	"""The TVA rows of the document a return is made against."""
	source = frappe.get_doc(doctype, name)
	return [_copy(row.as_dict()) for row in _tva_rows(source.get("taxes") or [])]


def _copy(row: dict) -> dict:
	return {key: value for key, value in row.items() if key not in BOOKKEEPING}


def _tva_rows(rows) -> list:
	"""Rows computed on a rate, and fixed amounts posted to a tax account."""
	return [
		row
		for row in rows
		if row.get("charge_type") != FIXED
		or frappe.get_cached_value("Account", row.get("account_head"), "account_type") == "Tax"
	]


def _unchanged(doc) -> bool:
	"""The template and the TVA rows are those already saved (a draft whose TVA the role changed)."""
	saved = doc.get_doc_before_save() or frappe.get_doc(doc.doctype, doc.name)
	return saved.get("taxes_and_charges") == doc.get("taxes_and_charges") and _same_rows(
		_tva_rows(doc.taxes), _tva_rows(saved.get("taxes") or [])
	)


def _same_rows(rows, expected) -> bool:
	return len(rows) == len(expected) and all(
		_key(row) == _key(other) for row, other in zip(rows, expected, strict=True)
	)


def _key(row) -> tuple:
	"""Rows are documents (the document's) or dicts (a template's); both have get."""
	return (*(str(row.get(field) or "") for field in ROW_KEYS), flt(row.get("rate"), 6))
