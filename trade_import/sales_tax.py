"""TVA des ventes: always the company's default sales tax template (CHW-395).

Driven by Trade Import Settings (section « Ventes »), off by default:
- `tva_ventes_par_defaut`: quotes, orders, delivery notes and sales invoices carry the TVA of the
  default Sales Taxes and Charges Template of their company (« Par défaut »).
- `role_modifier_tva_ventes`: the only role (with the Administrator) that may change it. Empty:
  nobody.

The TVA rows are the tax rows computed on a rate, and fixed amounts (« Réel », Actual) posted to a
tax account. The rows ERPNext adds for an item tax template (rate 0, set_by_item_tax_template) are
not compared: the item's rate comes from its item tax template, which is checked instead.

On save and on submit (before_validate, so ERPNext computes the totals with the rows set here):
- A document with no TVA row gets them, for every user, then the item tax template rows as ERPNext
  adds them. ERPNext's form adds them on screen, but its server only when Accounts Settings say so:
  documents made by an import or by code would otherwise carry no TVA.
- Fixed charges on an account that is not a tax account (transport, other charges, discounts) are
  refused, except on returns: they bear no TVA, and a charge re-billed to the client is part of the
  taxable base. Charges are invoiced as item lines (a service item). The default template must have
  TVA rows only.
- For a user without the role, the TVA is never rewritten: a document whose TVA differs from its
  reference is refused, on save as on submit. The reference is, in this order:
  - for a return or a debit note made against a document (return_against): that document's TVA,
    fixed amounts negated on a return, as ERPNext's return does;
  - for an amended document: the cancelled one's;
  - for a document made from others of the same client (an order from a quote, a delivery note from
    an order, an invoice from an order or a delivery note): one of those documents' TVA, so a TVA
    the role set on the order follows it;
  - otherwise the default template's.
  A draft saved with another TVA (by the role) keeps it on the next save or submit. The item tax
  template of each item row must be one set on the item or its item group, or the row's saved or
  source document's one. The form shows the template, the tax category, the tax rows and the item
  tax templates read-only to that user (public/js/tva_ventes.js).
- A return, amendment or mapped document whose source template has since been disabled keeps the
  source's rows without the template link (ERPNext refuses a disabled template).
- A company without an enabled default template cannot save sales documents while the setting is
  on: its users could not add the TVA on the locked form.
- An opening invoice (« Écriture d'ouverture », its amount includes the tax) is left alone, but only
  the role may save one. Not concerned: documents ERPNext's tools flag as settled (Opening Invoice
  Creation Tool), consolidated POS invoices (the POS invoices' TVA summed), internal transfers.

The role holder may choose another template (a 0 % one for an exempt sale); a document left without
any TVA row gets the default template's.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

SETTINGS_DOCTYPE = "Trade Import Settings"
TEMPLATE_DOCTYPE = "Sales Taxes and Charges Template"
FIXED = "Actual"

# What makes two TVA rows charge the same TVA (plus the rate, and the amount of a fixed row).
ROW_KEYS = ("charge_type", "account_head", "row_id", "included_in_print_rate")
# Not copied from a document's tax row.
BOOKKEEPING = ("name", "parent", "parentfield", "parenttype", "idx", "docstatus", "creation", "modified")
# Item row link -> the document it was made from, per sales doctype.
SOURCE_LINKS = {
	"Sales Order": (("prevdoc_docname", "Quotation"),),
	"Delivery Note": (("against_sales_order", "Sales Order"), ("against_sales_invoice", "Sales Invoice")),
	"Sales Invoice": (("sales_order", "Sales Order"), ("delivery_note", "Delivery Note")),
}


def apply_default_sales_tax(doc, method=None) -> None:
	"""before_validate of Quotation, Sales Order, Delivery Note and Sales Invoice: runs on save and on
	submit, never after."""
	if not cint(frappe.get_cached_doc(SETTINGS_DOCTYPE).get("tva_ventes_par_defaut")):
		return
	if _not_concerned(doc):
		return
	may_change = may_change_tax()
	if doc.get("is_opening") == "Yes":
		if may_change:
			return
		frappe.throw(
			_("Une facture d'ouverture ne porte pas la TVA du modèle par défaut.") + " " + _who_may(),
			title=_("TVA des ventes"),
		)
	template = _checked_default_template(doc.company)
	sources = _sources(doc)
	_drop_disabled_template(doc, sources)
	references = _references(doc, template, sources)

	if not _tva_rows(doc.get("taxes") or []):
		chosen = _usable(doc.get("taxes_and_charges"), doc.company) if may_change else None
		name, rows = (chosen, _template_rows(chosen)) if chosen else references[0]
		_put_tva(doc, name, rows)
		# ERPNext adds the item tax template rows only to a document without any tax row, after
		# filling the items' templates: both done here, the same way
		doc.set_missing_item_details(for_validate=True)
		doc.append_taxes_from_item_tax_template()
	_refuse_fixed_charges(doc)
	if may_change:
		return
	_check_tva(doc, references, sources)
	_check_item_tax_templates(doc, sources)


def _not_concerned(doc) -> bool:
	"""Documents whose taxes are already settled or are not a sale's TVA: flagged by ERPNext's
	Opening Invoice Creation Tool, consolidated POS invoices, internal transfers, and saves that skip
	validation (their totals are not computed again)."""
	return bool(
		doc.flags.dont_auto_add_taxes
		or doc.flags.ignore_validate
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


def _who_may() -> str:
	role = frappe.get_cached_doc(SETTINGS_DOCTYPE).get("role_modifier_tva_ventes")
	if role:
		return _("Seul le rôle {0} peut la modifier.").format(_(role))
	return _("Personne ne peut la modifier.")


def _checked_default_template(company: str) -> str:
	template = default_template(company)
	if not template:
		frappe.throw(
			_(
				"La société {0} n'a pas de modèle de taxes de vente par défaut actif : la TVA des ventes "
				"ne peut pas être appliquée. Cochez « Par défaut » sur son modèle de TVA."
			).format(company),
			title=_("TVA des ventes"),
		)
	rows = _template_rows(template)
	if len(_tva_rows(rows)) != len(rows):
		frappe.throw(
			_(
				"Le modèle de taxes par défaut {0} contient des frais fixes. Retirez-les : les frais se "
				"facturent en ligne d'article, pour porter la TVA."
			).format(template),
			title=_("TVA des ventes"),
		)
	return template


def _usable(template: str | None, company: str) -> str | None:
	"""The template when it is an enabled sales template of the company."""
	if not template:
		return None
	owner, disabled = frappe.db.get_value(TEMPLATE_DOCTYPE, template, ["company", "disabled"]) or (None, 1)
	return template if owner == company and not disabled else None


def _is_disabled(template: str | None) -> bool:
	return bool(template) and bool(frappe.db.get_value(TEMPLATE_DOCTYPE, template, "disabled"))


def _party(doc) -> str | None:
	if doc.doctype == "Quotation":
		return doc.get("party_name") if doc.get("quotation_to") == "Customer" else None
	return doc.get("customer")


def _sources(doc) -> list:
	"""The documents this one was made from: the one a return or debit note is made against, the
	cancelled document it amends, or those its item rows were mapped from. Only the same client's."""
	if (doc.get("is_return") or doc.get("is_debit_note")) and doc.get("return_against"):
		names = [(doc.doctype, doc.return_against)]
	elif doc.get("amended_from"):
		names = [(doc.doctype, doc.amended_from)]
	else:
		names = []
		for row in doc.get("items") or []:
			for field, doctype in SOURCE_LINKS.get(doc.doctype, ()):
				if row.get(field) and (doctype, row.get(field)) not in names:
					names.append((doctype, row.get(field)))
	party = _party(doc)
	sources = []
	for doctype, name in names:
		if not frappe.db.exists(doctype, name):
			continue
		source = frappe.get_doc(doctype, name)
		if party and _party(source) and _party(source) != party:
			continue
		sources.append(source)
	return sources


def _drop_disabled_template(doc, sources) -> None:
	"""A template disabled since the source (or the saved draft) used it: ERPNext would refuse the
	document, so the rows are kept without the link."""
	template = doc.get("taxes_and_charges")
	if not _is_disabled(template):
		return
	saved = None if doc.is_new() else doc.get_doc_before_save()
	if any(source.get("taxes_and_charges") == template for source in sources) or (
		saved and saved.get("taxes_and_charges") == template
	):
		doc.taxes_and_charges = None


def _references(doc, template: str, sources) -> list[tuple]:
	"""(template link, TVA rows) the document may carry, the first one used to fill it."""
	if not sources:
		return [(template, _template_rows(template))]
	references = []
	for source in sources:
		link = source.get("taxes_and_charges")
		negate = bool(doc.get("is_return")) and not source.get("is_return")
		rows = [_copy(row.as_dict(), negate) for row in _tva_rows(source.get("taxes") or [])]
		references.append((None if _is_disabled(link) else link, rows))
	return references


def _put_tva(doc, template: str | None, tva_rows: list[dict]) -> None:
	"""The given TVA rows first, then the document's other rows (a return's charges)."""
	others = [row.as_dict() for row in doc.get("taxes") or [] if row not in _tva_rows(doc.taxes)]
	doc.taxes_and_charges = template
	doc.set("taxes", [])
	for row in tva_rows + [_copy(row) for row in others]:
		doc.append("taxes", row)


def _refuse_fixed_charges(doc) -> None:
	"""Fixed charges on a non-tax account bear no TVA: refused, for every user. A return carries those
	of the document it returns."""
	if doc.get("is_return"):
		return
	for row in doc.get("taxes") or []:
		if row.get("charge_type") == FIXED and row not in _tva_rows([row]):
			frappe.throw(
				_(
					"Ligne {0} des taxes : les frais fixes sur le compte {1} ne portent pas de TVA. "
					"Facturez le transport et les autres frais comme une ligne d'article (un article de "
					"service), pour qu'ils portent la TVA."
				).format(row.idx, row.get("account_head")),
				title=_("TVA des ventes"),
			)


def _check_tva(doc, references, sources) -> None:
	rows = _tva_rows(doc.taxes)
	link = doc.get("taxes_and_charges")
	# ERPNext adds those at rate 0, the item's rate coming from its item tax template
	placeholders_ok = all(flt(row.rate) == 0 for row in doc.taxes if row.get("set_by_item_tax_template"))
	if placeholders_ok and any(link == name and _same_rows(rows, expected) for name, expected in references):
		return
	if placeholders_ok and not doc.is_new() and _unchanged(doc):
		return
	reference = ", ".join(source.name for source in sources) if sources else references[0][0]
	frappe.throw(
		_("La TVA de ce document doit être celle de {0}.").format(reference) + " " + _who_may(),
		title=_("TVA des ventes"),
	)


def _check_item_tax_templates(doc, sources) -> None:
	"""Each item row's item tax template (which replaces the row rates for its accounts) is empty
	(ERPNext then fills the item's), one set on the item or its item group, the one the row was
	saved with, or a source document's for the same item."""
	saved = doc.get_doc_before_save() if not doc.is_new() else None
	saved_templates = {row.name: row.get("item_tax_template") or "" for row in saved.items} if saved else {}
	from_sources = {}
	for source in sources:
		for row in source.get("items") or []:
			from_sources.setdefault(row.item_code, set()).add(row.get("item_tax_template") or "")
	for row in doc.get("items") or []:
		chosen = row.get("item_tax_template") or ""
		if saved_templates.get(row.name) == chosen or chosen in from_sources.get(row.item_code, ()):
			continue
		# empty: ERPNext fills the item's own
		if not chosen or chosen in _configured_item_tax_templates(row.item_code):
			continue
		frappe.throw(
			_(
				"Ligne {0} des articles : le modèle de taxe d'article {1} n'est pas celui de l'article {2}."
			).format(row.idx, chosen or _("(vide)"), row.item_code)
			+ " "
			+ _who_may(),
			title=_("TVA des ventes"),
		)


def _configured_item_tax_templates(item_code: str | None) -> set:
	"""The item tax templates set on the item and on its item groups up to the root."""
	if not item_code:
		return set()
	item = frappe.get_cached_doc("Item", item_code)
	templates = {row.item_tax_template for row in item.get("taxes") or [] if row.item_tax_template}
	group = item.item_group
	while group:
		group_doc = frappe.get_cached_doc("Item Group", group)
		templates |= {row.item_tax_template for row in group_doc.get("taxes") or [] if row.item_tax_template}
		group = group_doc.parent_item_group
	return templates


def _template_rows(template: str) -> list[dict]:
	from erpnext.controllers.accounts_controller import _get_taxes_and_charges

	return _get_taxes_and_charges(TEMPLATE_DOCTYPE, template)


def _copy(row: dict, negate: bool = False) -> dict:
	"""A row without its bookkeeping; a fixed amount negated for a return, as ERPNext's return does."""
	row = {key: value for key, value in row.items() if key not in BOOKKEEPING}
	if negate and row.get("charge_type") == FIXED:
		row["tax_amount"] = -flt(row.get("tax_amount"))
	return row


def _tva_rows(rows) -> list:
	"""Rows computed on a rate, and fixed amounts posted to a tax account; not the rows ERPNext adds
	for item tax templates."""
	return [
		row
		for row in rows
		if not row.get("set_by_item_tax_template")
		and (
			row.get("charge_type") != FIXED
			or frappe.get_cached_value("Account", row.get("account_head"), "account_type") == "Tax"
		)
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
	"""Rows are documents or dicts; both have get. A fixed row's amount is part of its TVA."""
	amount = flt(row.get("tax_amount"), 6) if row.get("charge_type") == FIXED else 0
	return (*(str(row.get(field) or "") for field in ROW_KEYS), flt(row.get("rate"), 6), amount)
