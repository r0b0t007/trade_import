"""Retour multi-BL (CHW-393): a client brings back products from several delivery notes at once.

The « Retour multi-BL » button of the client form lists the client's delivery note lines that can
still be returned, and the user enters the quantity coming back on each. One return delivery note
is then made per delivery note, all in one go: either every return is made, or none is.

Each return is ERPNext's own « Sales Return » of its delivery note (`make_sales_return`), keeping
only the chosen lines at the chosen quantities. A return therefore names its delivery note and
each of its lines names the line it returns: ERPNext holds the quantities to what was delivered,
and the credit note made afterwards from the invoice finds what came back
(trade_import.stock_comptable). A single return over several delivery notes would lose that link.

- What is left to return: delivered, less what returns already brought back or hold as drafts,
  counted in stock units and shown in the line's unit. A draft return holds its goods, so the
  same goods are not returned twice while the first return waits to be validated.
- Warehouse: where the earlier returns of the line went (submitted, else drafts), otherwise
  ERPNext's rule (the company's « Default Warehouse for Sales Return », otherwise the warehouse of
  the line). Every return of a line lands in one warehouse, as the credit note needs; submitting a
  return elsewhere is refused (stock_comptable.before_submit_delivery_note).
- Fixed charges (« Actual » tax rows, such as transport) are kept at 0: the goods come back, the
  transport was done. The rows stay, so a tax row « On Previous Row Amount » of a charge still
  points at the right row and computes 0; a row « On Previous Row Total » follows the running
  total of the return, goods included.
- A header discount follows the returned lines: a percentage is applied again by ERPNext, a fixed
  amount is shared out in proportion to the value returned (before tax). The shares never exceed
  the discount given, and the return that brings back the last of the goods takes what is left.
- The amounts of a return delivery note post nothing to the general ledger (only its stock moves,
  at the delivery note's own cost). The invoice and the credit note made afterwards compute their
  discount and charges as ERPNext does for any return (CHW-394).
- Not listed: articles followed by batch or serial number, whose return names the batches, and
  product bundles. Those are returned from their delivery note (« Créer → Retour »).

The returns are drafts, for the storekeeper to check and validate, unless the user ticks
« Valider les retours tout de suite » (users who may submit delivery notes, when no workflow
governs them).

Two users returning lines of the same delivery notes at the same moment: the chosen lines are
locked, then the earlier returns (quantities, warehouses, discounts) are read with a locking read,
which sees what the other user committed. When the database still gives up on one of them (a
return being validated at that very moment), the user is asked to try again.

At most MAX_NOTES delivery notes are listed or returned at a time, the newest of the period: a
shorter period shows the older ones.

Permissions: the user needs to create delivery notes and to read the client and the company. The
delivery notes are listed with the user's own permissions, so a salesperson limited to their own
clients (trade_import.sales_controls) only sees theirs.
"""

import frappe
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import add_months, cint, flt, getdate, nowdate

from trade_import.stock_comptable import _qty_text

LOOKBACK_MONTHS = 6
# the database gave up waiting for another transaction's locks
LOCK_ERRORS = (frappe.exceptions.QueryDeadlockError, frappe.exceptions.QueryTimeoutError)
MAX_NOTES = 100
LINE_FIELDS = (
	"dn_detail",
	"delivery_note",
	"posting_date",
	"item_code",
	"item_name",
	"uom",
	"delivered",
	"returnable",
)


def _check_permission(customer: str, company: str) -> None:
	frappe.has_permission("Delivery Note", "create", throw=True)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	frappe.has_permission("Company", "read", doc=company, throw=True)


def _company(company: str | None) -> str:
	company = company or frappe.defaults.get_user_default("company")
	if not company:
		frappe.throw(_("Choisissez la société."))
	return company


def _qty_precision() -> int:
	return frappe.get_precision("Delivery Note Item", "qty")


def _delivery_notes(
	customer: str, company: str, from_date=None, to_date=None, names: list[str] | None = None
) -> dict:
	"""The client's submitted delivery notes the user may read, newest first, by name. One more
	than MAX_NOTES at most, to tell that some were left out."""
	filters = [
		["customer", "=", customer],
		["company", "=", company],
		["docstatus", "=", 1],
		["is_return", "=", 0],
		["status", "not in", ["Closed", "Return Issued"]],
	]
	if from_date:
		filters.append(["posting_date", ">=", getdate(from_date)])
	if to_date:
		filters.append(["posting_date", "<=", getdate(to_date)])
	if names is not None:
		filters.append(["name", "in", names or [""]])
	notes = frappe.get_list(
		"Delivery Note",
		filters=filters,
		fields=["name", "posting_date"],
		order_by="posting_date desc, name desc",
		limit=MAX_NOTES + 1,
	)
	return {note.name: note for note in notes}


def _lock_lines(dn_details: list[str]) -> None:
	"""Two returns of the same line made at the same moment wait for each other here."""
	child = frappe.qb.DocType("Delivery Note Item")
	(
		frappe.qb.from_(child)
		.select(child.name)
		.where(child.name.isin(sorted(dn_details)))
		.orderby(child.name)
		.for_update()
	).run()


def _earlier_returns(dn_details: list[str], lock: bool = False) -> list[frappe._dict]:
	"""The rows of the returns, submitted or draft, of these delivery note lines. `lock`: a locking
	read, which sees what other transactions committed since this one began."""
	if not dn_details:
		return []
	child, parent = frappe.qb.DocType("Delivery Note Item"), frappe.qb.DocType("Delivery Note")
	query = (
		frappe.qb.from_(child)
		.join(parent)
		.on(parent.name == child.parent)
		.select(
			child.dn_detail,
			child.stock_qty,
			child.warehouse,
			parent.name.as_("return_name"),
			parent.docstatus,
			parent.return_against,
			parent.discount_amount,
		)
		.where(child.dn_detail.isin(dn_details))
		.where(parent.is_return == 1)
		.where(parent.docstatus < 2)
	)
	if lock:
		query = query.for_update()
	return query.run(as_dict=True)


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


def _lines(notes: dict, lock: bool = False) -> tuple[list[frappe._dict], dict[str, float]]:
	"""Every line of these delivery notes with what is left to return (in the line's unit) and
	where its earlier returns went, and the fixed discount the earlier returns of each delivery
	note took. The delivery notes were read with the user's permissions."""
	if not notes:
		return [], {}
	rows = frappe.get_all(
		"Delivery Note Item",
		filters={"parent": ("in", list(notes)), "parenttype": "Delivery Note"},
		fields=["name", "parent", "idx", "item_code", "item_name", "qty", "uom", "conversion_factor"],
	)
	# grouped by delivery note, in the order of `notes` (newest first), then line by line
	order = {name: i for i, name in enumerate(notes)}
	rows.sort(key=lambda row: (order[row.parent], row.idx))
	returned: dict[str, float] = {}
	warehouses: dict[str, dict[int, set]] = {}
	discounts: dict[str, dict[str, float]] = {}
	for earlier in _earlier_returns([row.name for row in rows], lock=lock):
		returned[earlier.dn_detail] = returned.get(earlier.dn_detail, 0) + abs(flt(earlier.stock_qty))
		if earlier.warehouse:
			by_status = warehouses.setdefault(earlier.dn_detail, {})
			by_status.setdefault(cint(earlier.docstatus), set()).add(earlier.warehouse)
		discounts.setdefault(earlier.return_against, {})[earlier.return_name] = abs(
			flt(earlier.discount_amount)
		)
	excluded = _excluded_items({row.item_code for row in rows})
	precision = _qty_precision()
	lines = []
	for row in rows:
		back = returned.get(row.name, 0) / (flt(row.conversion_factor) or 1)
		by_status = warehouses.get(row.name, {})
		lines.append(
			frappe._dict(
				dn_detail=row.name,
				delivery_note=row.parent,
				posting_date=notes[row.parent].posting_date,
				item_code=row.item_code,
				item_name=row.item_name,
				uom=row.uom,
				delivered=flt(row.qty),
				returnable=flt(flt(row.qty) - back, precision),
				excluded=row.item_code in excluded,
				# where the submitted returns went, else the drafts
				warehouses=sorted(by_status.get(1) or by_status.get(0) or []),
				warehouses_submitted=bool(by_status.get(1)),
			)
		)
	taken = {note: sum(amounts.values()) for note, amounts in discounts.items()}
	return lines, taken


@frappe.whitelist()
def get_returnable_lines(
	customer: str, company: str | None = None, from_date: str | None = None, to_date: str | None = None
) -> dict:
	"""The client's delivery note lines that can still be returned from here, newest note first.
	`from_date` defaults to six months back. `more`: older delivery notes of the period were left
	out, past `max_notes`."""
	company = _company(company)
	_check_permission(customer, company)
	notes = _delivery_notes(
		customer, company, from_date or add_months(nowdate(), -LOOKBACK_MONTHS), to_date or None
	)
	more = len(notes) > MAX_NOTES
	if more:
		notes = dict(list(notes.items())[:MAX_NOTES])
	lines = [
		{field: line[field] for field in LINE_FIELDS}
		for line in _lines(notes)[0]
		if line.returnable > 0 and not line.excluded
	]
	return {"lines": lines, "more": more, "max_notes": MAX_NOTES}


def _chosen(lines: str | list) -> dict[str, float]:
	"""{delivery note line: quantity}, the quantities summed when a line comes twice."""
	lines = frappe.parse_json(lines) if isinstance(lines, str) else lines
	if not isinstance(lines, list):
		frappe.throw(_("Les lignes à retourner sont illisibles."))
	precision = _qty_precision()
	chosen: dict[str, float] = {}
	for line in lines:
		if not isinstance(line, dict) or not isinstance(line.get("dn_detail"), str):
			frappe.throw(_("Les lignes à retourner sont illisibles."))
		qty = flt(line.get("qty"), precision)
		if qty < 0:
			frappe.throw(_("Une quantité à retourner ne peut pas être négative."))
		if qty:
			chosen[line["dn_detail"]] = chosen.get(line["dn_detail"], 0) + qty
	if not chosen:
		frappe.throw(_("Indiquez la quantité qui revient sur au moins une ligne."))
	return chosen


def _check_lines(customer: str, company: str, chosen: dict[str, float]) -> tuple[dict[str, list], dict]:
	"""Every line of the delivery notes concerned, grouped by delivery note, once the chosen ones
	are checked against what is left to return; and the discount the earlier returns took."""
	parents = frappe.get_all(
		"Delivery Note Item",
		filters={"name": ("in", list(chosen)), "parenttype": "Delivery Note"},
		fields=["name", "parent"],
	)
	parent_of = {row.name: row.parent for row in parents}
	names = sorted(set(parent_of.values()))
	if len(names) > MAX_NOTES:
		frappe.throw(_("Pas plus de {0} bons de livraison à la fois.").format(MAX_NOTES))
	notes = _delivery_notes(customer, company, names=names)
	if set(chosen) - set(parent_of) or set(names) - set(notes):
		frappe.throw(_("Une des lignes ne fait pas partie d'un bon de livraison validé de ce client."))

	_lock_lines(list(chosen))
	lines, taken = _lines(notes, lock=True)
	by_dn_detail = {line.dn_detail: line for line in lines}
	precision = _qty_precision()
	for dn_detail, qty in chosen.items():
		line = by_dn_detail[dn_detail]
		if line.excluded:
			frappe.throw(
				_(
					"{0} ({1}) est suivi par lot ou numéro de série, ou c'est un ensemble : "
					"retournez-le depuis le bon de livraison {2}."
				).format(line.item_code, line.item_name, line.delivery_note)
			)
		if flt(qty, precision) > flt(line.returnable, precision):
			frappe.throw(
				_(
					"{0} sur {1} : {2} {3} à retourner, mais {4} seulement peut encore revenir "
					"(les retours en brouillon comptent)."
				).format(
					line.item_code,
					line.delivery_note,
					_qty_text(qty, precision),
					line.uom,
					_qty_text(max(line.returnable, 0), precision),
				)
			)
		if len(line.warehouses) > 1:
			if line.warehouses_submitted:
				hint = _("Annulez-les, puis refaites-les dans un seul entrepôt.")
			else:
				hint = _("Mettez les retours en brouillon dans un seul entrepôt.")
			frappe.throw(
				_("{0} sur {1} : les retours précédents sont dans plusieurs entrepôts ({2}). {3}").format(
					line.item_code, line.delivery_note, ", ".join(line.warehouses), hint
				)
			)
	by_note: dict[str, list] = {}
	for line in lines:
		by_note.setdefault(line.delivery_note, []).append(line)
	by_note = {
		note: note_lines
		for note, note_lines in by_note.items()
		if any(line.dn_detail in chosen for line in note_lines)
	}
	return by_note, taken


def _discount_share(
	delivery_note: str, doc, lines: list, chosen: dict[str, float], taken: float
) -> float | None:
	"""The part of a fixed header discount that goes back with these goods, or None when the
	delivery note has no fixed discount (a percentage is applied again by ERPNext). `taken`: what
	the earlier returns of the delivery note took."""
	source = frappe.db.get_value(
		"Delivery Note",
		delivery_note,
		["total", "discount_amount", "additional_discount_percentage"],
		as_dict=True,
	)
	if not flt(source.discount_amount) or flt(source.additional_discount_percentage) or not flt(source.total):
		return None
	precision = doc.precision("discount_amount")
	left = max(flt(flt(source.discount_amount) - taken, precision), 0)
	qty_precision = _qty_precision()
	if all(flt(line.returnable - chosen.get(line.dn_detail, 0), qty_precision) <= 0 for line in lines):
		return left
	value = sum(abs(flt(row.qty)) * flt(row.rate) for row in doc.items)
	return min(flt(flt(source.discount_amount) * value / flt(source.total), precision), left)


def _make_return(delivery_note: str, lines: list, chosen: dict[str, float], taken: float):
	"""ERPNext's return of the delivery note, cut down to the chosen lines and quantities."""
	by_dn_detail = {line.dn_detail: line for line in lines}
	doc = make_sales_return(delivery_note)
	doc.set("items", [row for row in doc.items if row.dn_detail in chosen])
	for idx, row in enumerate(doc.items, start=1):
		row.idx = idx
		row.qty = -flt(chosen[row.dn_detail], row.precision("qty"))
		row.stock_qty = flt(row.qty * flt(row.conversion_factor or 1), row.precision("stock_qty"))
		# where the earlier returns of the line went, so its credit note finds one warehouse
		if warehouses := by_dn_detail[row.dn_detail].warehouses:
			row.warehouse = warehouses[0]
	# the header's « Entrepôt cible » follows the rows, so choosing it again moves none of them
	warehouses = {row.warehouse for row in doc.items}
	doc.set_warehouse = warehouses.pop() if len(warehouses) == 1 else ""
	doc.set("packed_items", [])
	for tax in doc.get("taxes") or []:
		if tax.charge_type == "Actual":
			tax.tax_amount = 0
	share = _discount_share(delivery_note, doc, lines, chosen, taken)
	if share is not None:
		doc.discount_amount = -share
	doc.insert()
	return doc


@frappe.whitelist(methods=["POST"])
def make_returns(customer: str, lines: str | list, company: str | None = None, submit: int | str = 0) -> dict:
	"""One return delivery note per delivery note for the chosen lines, all or none. `lines` is a
	list of {dn_detail, qty}, qty being the positive quantity coming back in the line's unit.
	`submit`: validate the returns at once, otherwise they are drafts."""
	company = _company(company)
	_check_permission(customer, company)
	submit = bool(cint(submit))
	if submit:
		frappe.has_permission("Delivery Note", "submit", throw=True)
		if get_workflow_name("Delivery Note"):
			frappe.throw(
				_(
					"Les bons de livraison suivent un circuit de validation : laissez « Valider les "
					"retours tout de suite » décoché, les retours seront des brouillons."
				)
			)
	chosen = _chosen(lines)
	try:
		by_note, taken = _check_lines(customer, company, chosen)
		returns = []
		for delivery_note in sorted(by_note):
			doc = _make_return(delivery_note, by_note[delivery_note], chosen, taken.get(delivery_note, 0))
			if submit:
				doc.submit()
			returns.append(doc.name)
	except LOCK_ERRORS:
		frappe.db.rollback()
		frappe.throw(
			_(
				"Un autre retour de ces lignes est en cours d'enregistrement ou de validation : "
				"rien n'a été fait, réessayez dans un instant."
			),
			title=_("Retour multi-BL"),
		)
	return frappe._dict(returns=returns, submitted=submit)
