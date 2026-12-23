"""Retour multi-BL (CHW-393): a client brings back products from several delivery notes at once.

The « Retour multi-BL » button of the client form lists the client's delivery note lines that can
still be returned, and the user enters the quantity coming back on each. One return delivery note
is then made per delivery note, all in one go: either every return is made, or none is.

Each return is ERPNext's own « Sales Return » of its delivery note (`make_sales_return`), keeping
only the chosen lines at the chosen quantities. A return therefore names its delivery note and
each of its lines names the line it returns: ERPNext holds the quantities to what was delivered,
and the credit note made afterwards from the invoice finds what came back
(trade_import.stock_comptable). A single return over several delivery notes would lose that link.

- Warehouse: ERPNext's rule, the company's « Default Warehouse for Sales Return », otherwise the
  warehouse of the line. Every return of a line lands in the same warehouse, as the credit note
  needs.
- Fixed charges (« Actual » tax rows, such as transport) are left off the returns: the goods come
  back, the transport was done. A refund of the charge is made on the credit note.
- A header discount follows the returned lines: a percentage is applied again by ERPNext, a fixed
  amount is shared out in proportion to the value returned.
- Not listed: articles followed by batch or serial number, whose return names the batches, and
  product bundles. Those are returned from their delivery note (« Créer → Retour »).

The returns are submitted when the user may submit delivery notes, otherwise left as drafts.

Permissions: the user needs to create delivery notes and to read the client and the company. The
delivery notes are listed with the user's own permissions, so a salesperson limited to their own
clients (trade_import.sales_controls) only sees theirs.
"""

import frappe
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from frappe import _
from frappe.utils import add_months, flt, getdate, nowdate

LOOKBACK_MONTHS = 6


def _check_permission(customer: str, company: str) -> None:
	frappe.has_permission("Delivery Note", "create", throw=True)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	frappe.has_permission("Company", "read", doc=company, throw=True)


def _company(company: str | None) -> str:
	company = company or frappe.defaults.get_user_default("company")
	if not company:
		frappe.throw(_("Choisissez la société."))
	return company


def _delivery_notes(customer: str, company: str, from_date=None, names: list[str] | None = None) -> dict:
	"""The client's submitted delivery notes the user may read, by name."""
	filters = {
		"customer": customer,
		"company": company,
		"docstatus": 1,
		"is_return": 0,
		"status": ("not in", ["Closed", "Return Issued"]),
	}
	if from_date:
		filters["posting_date"] = (">=", getdate(from_date))
	if names is not None:
		filters["name"] = ("in", names or [""])
	notes = frappe.get_list(
		"Delivery Note",
		filters=filters,
		fields=["name", "posting_date"],
		order_by="posting_date desc, name desc",
		limit=0,
	)
	return {note.name: note for note in notes}


def _returned(dn_details: list[str]) -> dict[str, float]:
	"""Quantity already brought back by submitted returns, per delivery note line."""
	if not dn_details:
		return {}
	child, parent = frappe.qb.DocType("Delivery Note Item"), frappe.qb.DocType("Delivery Note")
	rows = (
		frappe.qb.from_(child)
		.join(parent)
		.on(parent.name == child.parent)
		.select(child.dn_detail, child.qty)
		.where(child.dn_detail.isin(dn_details))
		.where(parent.is_return == 1)
		.where(parent.docstatus == 1)
	).run(as_dict=True)
	returned: dict[str, float] = {}
	for row in rows:
		returned[row.dn_detail] = returned.get(row.dn_detail, 0) + abs(flt(row.qty))
	return returned


def _excluded_items(item_codes: set[str]) -> set[str]:
	"""Articles returned from their own delivery note only: batch, serial number, product bundle."""
	if not item_codes:
		return set()
	tracked = frappe.get_all(
		"Item",
		filters={"name": ("in", list(item_codes))},
		or_filters={"has_batch_no": 1, "has_serial_no": 1},
		pluck="name",
	)
	bundles = frappe.get_all(
		"Product Bundle",
		filters={"new_item_code": ("in", list(item_codes)), "disabled": 0},
		pluck="new_item_code",
	)
	return set(tracked) | set(bundles)


def _lines(notes: dict) -> list[frappe._dict]:
	"""Every line of these delivery notes with what is left to return; the delivery notes were
	read with the user's permissions."""
	if not notes:
		return []
	rows = frappe.get_all(
		"Delivery Note Item",
		filters={"parent": ("in", list(notes)), "parenttype": "Delivery Note"},
		fields=["name", "parent", "idx", "item_code", "item_name", "qty", "uom", "rate", "conversion_factor"],
		order_by="idx asc",
	)
	returned = _returned([row.name for row in rows])
	excluded = _excluded_items({row.item_code for row in rows})
	precision = frappe.get_precision("Delivery Note Item", "qty")
	lines = []
	for row in rows:
		left = flt(flt(row.qty) - returned.get(row.name, 0), precision)
		lines.append(
			frappe._dict(
				dn_detail=row.name,
				delivery_note=row.parent,
				posting_date=notes[row.parent].posting_date,
				idx=row.idx,
				item_code=row.item_code,
				item_name=row.item_name,
				uom=row.uom,
				rate=row.rate,
				conversion_factor=row.conversion_factor,
				delivered=flt(row.qty),
				returnable=left,
				excluded=row.item_code in excluded,
			)
		)
	return lines


@frappe.whitelist()
def get_returnable_lines(customer: str, company: str | None = None, from_date: str | None = None) -> list:
	"""The client's delivery note lines that can still be returned from here, newest note first.
	`from_date` defaults to six months back."""
	company = _company(company)
	_check_permission(customer, company)
	from_date = from_date or add_months(nowdate(), -LOOKBACK_MONTHS)
	lines = _lines(_delivery_notes(customer, company, from_date))
	return [line for line in lines if line.returnable > 0 and not line.excluded]


def _chosen(lines) -> dict[str, float]:
	"""{delivery note line: quantity}, the quantities summed when a line comes twice."""
	chosen: dict[str, float] = {}
	for line in frappe.parse_json(lines) or []:
		qty = flt(line.get("qty"))
		if qty < 0:
			frappe.throw(_("Une quantité à retourner ne peut pas être négative."))
		if qty and line.get("dn_detail"):
			chosen[line["dn_detail"]] = chosen.get(line["dn_detail"], 0) + qty
	if not chosen:
		frappe.throw(_("Indiquez la quantité qui revient sur au moins une ligne."))
	return chosen


def _check_lines(customer: str, company: str, chosen: dict[str, float]) -> dict[str, list]:
	"""The chosen lines grouped by delivery note, each checked against what is left to return."""
	parents = frappe.get_all(
		"Delivery Note Item",
		filters={"name": ("in", list(chosen)), "parenttype": "Delivery Note"},
		fields=["name", "parent"],
	)
	parent_of = {row.name: row.parent for row in parents}
	unknown = set(chosen) - set(parent_of)
	notes = _delivery_notes(customer, company, names=sorted(set(parent_of.values())))
	if unknown or set(parent_of.values()) - set(notes):
		frappe.throw(_("Une des lignes ne fait pas partie d'un bon de livraison validé de ce client."))

	# two returns of the same line made at the same moment wait for each other here
	for dn_detail in sorted(chosen):
		frappe.db.get_value("Delivery Note Item", dn_detail, "name", for_update=True)

	lines = {line.dn_detail: line for line in _lines(notes)}
	precision = frappe.get_precision("Delivery Note Item", "qty")
	by_note: dict[str, list] = {}
	for dn_detail, qty in chosen.items():
		line = lines[dn_detail]
		if line.excluded:
			frappe.throw(
				_(
					"{0} ({1}) est suivi par lot ou numéro de série, ou c'est un ensemble : "
					"retournez-le depuis le bon de livraison {1}."
				).format(line.item_code, line.delivery_note)
			)
		if flt(qty, precision) > flt(line.returnable, precision):
			frappe.throw(
				_("{0} sur {1} : {2} à retourner, mais {3} seulement peut encore revenir.").format(
					line.item_code,
					line.delivery_note,
					f"{flt(qty, precision):g}",
					f"{max(line.returnable, 0):g}",
				)
			)
		by_note.setdefault(line.delivery_note, []).append(line)
	return by_note


def _make_return(delivery_note: str, chosen: dict[str, float]):
	"""ERPNext's return of the delivery note, cut down to the chosen lines and quantities."""
	doc = make_sales_return(delivery_note)
	doc.set("items", [row for row in doc.items if row.dn_detail in chosen])
	for idx, row in enumerate(doc.items, start=1):
		row.idx = idx
		row.qty = -chosen[row.dn_detail]
		row.stock_qty = row.qty * flt(row.conversion_factor or 1)
	doc.set("packed_items", [])
	doc.set("taxes", [tax for tax in doc.get("taxes") or [] if tax.charge_type != "Actual"])
	for idx, tax in enumerate(doc.taxes, start=1):
		tax.idx = idx

	source = frappe.db.get_value(
		"Delivery Note",
		delivery_note,
		["total", "discount_amount", "additional_discount_percentage"],
		as_dict=True,
	)
	if flt(source.discount_amount) and not flt(source.additional_discount_percentage) and flt(source.total):
		returned_value = sum(abs(flt(row.qty)) * flt(row.rate) for row in doc.items)
		doc.discount_amount = -flt(
			flt(source.discount_amount) * returned_value / flt(source.total),
			doc.precision("discount_amount"),
		)
	doc.insert()
	return doc


@frappe.whitelist(methods=["POST"])
def make_returns(customer: str, lines, company: str | None = None) -> dict:
	"""One return delivery note per delivery note for the chosen lines, all or none. `lines` is a
	list of {dn_detail, qty}, qty being the positive quantity coming back."""
	company = _company(company)
	_check_permission(customer, company)
	chosen = _chosen(lines)
	by_note = _check_lines(customer, company, chosen)
	submit = bool(frappe.has_permission("Delivery Note", "submit"))
	returns = []
	for delivery_note in sorted(by_note):
		doc = _make_return(delivery_note, chosen)
		if submit:
			doc.submit()
		returns.append(doc.name)
	return frappe._dict(returns=returns, submitted=submit)
