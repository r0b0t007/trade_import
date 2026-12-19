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
  same currency and exchange rate, same tax rows (charge type, account, rate, tax category), same
  header discount percentage, same project (ERPNext refuses an invoice whose project is not its
  delivery note's) and same shipping rule;
- a fixed charge (an « Actual » tax row, such as a transport amount per delivery) is added up:
  three notes with 50 of transport each give one invoice with 150. ERPNext alone would keep the
  last note's 50. A charge of a note that is already invoiced is left out of the sum: the note's
  first, partial invoice carries the whole charge. "Already invoiced" is read charge by charge
  (account and cost centre) from the submitted invoices and credit notes of the note: a charge
  that a credit note gave back in full is charged again, and so is one the first invoice left
  out. The invoice keeps no shipping rule, which would work the charge out again for one delivery;
- a delivery note with a fixed discount amount gets an invoice of its own: the amount cannot be
  spread over the other notes;
- the other header fields (price list, cost centre, addresses, sales partner, payment terms) are
  those of the last delivery note of the invoice, as when ERPNext's « Get Items From » adds
  several notes to an invoice;
- the invoice date is the one asked for (today by default), never before the last delivery note of
  the invoice when the draft is made, and the due date is counted from it. The date of a draft
  can still be changed by hand afterwards, as on any invoice;
- a delivery note already on a draft invoice is left out and reported, so running the action twice
  does not invoice it twice;
- the remarks of the invoice list each delivery note with its date.

Return delivery notes are not invoiced here: a return made before the invoice lowers the quantity
invoiced, a return made after it needs its credit note.

The batch does the same for every client in « Périodique » mode the user can read. It runs as a
background job (one at a time per company) and tells the user who started it when it is done, on
their screen and as a notification. A
client whose invoice is refused (a validation of ERPNext or of another app, a permission) is
reported and does not stop the others.

Two runs at the same moment: each client is invoiced in a transaction of its own, which begins by
locking the client's row. The second run waits there, then reads what the first one committed,
finds its drafts and leaves those delivery notes out. The batch commits after each client, so it
never holds more than one client's locks and a failure costs one client's drafts, not all of them.
When the wait is too long, or the database refuses the read, the user is told to try again.

A hand-made invoice from a delivery note of a « Périodique » client gets a warning when it leaves
other delivery notes of the client uninvoiced. It never blocks: the same client can be invoiced
both ways.

Permissions: the user needs to create Sales Invoices and to read the client and the company, so a
salesperson limited to their own clients (trade_import.sales_controls) only invoices those.
"""

import frappe
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
from frappe import _
from frappe.query_builder.functions import Abs, Sum
from frappe.utils import flt, format_date, getdate, nowdate, strip_html

MODE_FIELD = "mode_facturation"
PERIOD_FIELD = "periode_facturation"
PERIODIC = "Périodique"
BATCH_EVENT = "trade_import_periodic_invoices"
BATCH_TIMEOUT = 3600
# the wait on another run was too long, or the database refused a read of rows it changed
BUSY = (frappe.QueryTimeoutError, frappe.QueryDeadlockError)


def is_periodic(customer: str | None) -> bool:
	if not customer:
		return False
	return frappe.get_cached_doc("Customer", customer).get(MODE_FIELD) == PERIODIC


def validate_billing_mode(doc, method=None):
	"""validate of Customer: a « Périodique » client has its period, whatever way it is saved (the
	form asks for it, an import or the API would not)."""
	if doc.get(MODE_FIELD) == PERIODIC and not doc.get(PERIOD_FIELD):
		frappe.throw(_("Choisissez la période de facturation d'un client en facturation périodique."))


# What is left to invoice
# -----------------------


def _notes_with_quantity_to_invoice(delivery_notes: list[str]) -> set[str]:
	"""The delivery notes with a row whose quantity is not all invoiced or returned. The two sums
	are those of ERPNext's get_invoiced_qty_map and get_returned_qty_map, for all the notes at once."""
	if not delivery_notes:
		return set()
	item = frappe.qb.DocType("Delivery Note Item")
	invoice_item = frappe.qb.DocType("Sales Invoice Item")
	invoiced = dict(
		frappe.qb.from_(invoice_item)
		.join(item)
		.on(item.name == invoice_item.dn_detail)
		.select(item.name, Sum(invoice_item.qty * invoice_item.conversion_factor) / item.conversion_factor)
		.where(invoice_item.delivery_note.isin(delivery_notes))
		.where(invoice_item.docstatus == 1)
		.groupby(item.name)
		.run()
	)
	note = frappe.qb.DocType("Delivery Note")
	returned_item = frappe.qb.DocType("Delivery Note Item").as_("returned_item")
	returned = dict(
		frappe.qb.from_(returned_item)
		.join(note)
		.on(note.name == returned_item.parent)
		.join(item)
		.on(item.name == returned_item.dn_detail)
		.select(
			item.name, Sum(Abs(returned_item.qty) * returned_item.conversion_factor) / item.conversion_factor
		)
		.where(note.docstatus == 1)
		.where(note.is_return == 1)
		.where(note.return_against.isin(delivery_notes))
		.where(returned_item.qty <= 0)
		.groupby(item.name)
		.run()
	)
	rows = frappe.get_all(
		"Delivery Note Item",
		filters={"parent": ("in", delivery_notes), "parenttype": "Delivery Note"},
		fields=["name", "parent", "qty", "si_detail"],
	)
	return {
		row.parent
		for row in rows
		if not row.si_detail and flt(row.qty) - flt(invoiced.get(row.name)) - flt(returned.get(row.name)) > 0
	}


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
			delivery_note.tax_category,
			delivery_note.apply_discount_on,
			delivery_note.additional_discount_percentage,
			delivery_note.discount_amount,
			delivery_note.project,
			delivery_note.shipping_rule,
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
	rows = query.run(as_dict=True)
	pending = _notes_with_quantity_to_invoice([row.name for row in rows])
	return [row for row in rows if row.name in pending]


def _draft_invoices(delivery_notes: list[str], lock: bool = False) -> dict[str, str]:
	"""Delivery note -> a draft Sales Invoice that already holds one of its rows. With `lock`, a
	locking read: it sees the drafts another transaction committed after this one began."""
	if not delivery_notes:
		return {}
	invoice_item = frappe.qb.DocType("Sales Invoice Item")
	query = (
		frappe.qb.from_(invoice_item)
		.select(invoice_item.delivery_note, invoice_item.parent)
		.where(invoice_item.docstatus == 0)
		.where(invoice_item.parenttype == "Sales Invoice")
		.where(invoice_item.delivery_note.isin(delivery_notes))
	)
	if lock:
		query = query.for_update()
	return dict(query.run())


# One invoice
# -----------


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
			row.project or "",
			row.shipping_rule or "",
		)
	return keys


def _charges_invoiced(delivery_notes: list[str]) -> set[tuple]:
	"""(delivery note, account, cost centre) of the fixed charges already invoiced: the submitted
	invoices that hold a row of the note carry that charge, and their credit notes did not give all
	of it back."""
	if not delivery_notes:
		return set()
	invoice = frappe.qb.DocType("Sales Invoice")
	invoice_item = frappe.qb.DocType("Sales Invoice Item")
	tax = frappe.qb.DocType("Sales Taxes and Charges")
	rows = (
		frappe.qb.from_(invoice_item)
		.join(invoice)
		.on(invoice.name == invoice_item.parent)
		.join(tax)
		.on((tax.parent == invoice.name) & (tax.parenttype == "Sales Invoice"))
		.select(invoice_item.delivery_note, tax.name, tax.account_head, tax.cost_center, tax.tax_amount)
		.distinct()
		.where(invoice.docstatus == 1)
		.where(invoice_item.delivery_note.isin(delivery_notes))
		.where(tax.charge_type == "Actual")
		.run(as_dict=True)
	)
	net: dict[tuple, float] = {}
	for row in rows:
		key = (row.delivery_note, row.account_head, row.cost_center or "")
		net[key] = net.get(key, 0.0) + flt(row.tax_amount)  # a credit note's amount is negative
	return {key for key, amount in net.items() if abs(amount) >= 0.005}


def _add_up_fixed_charges(invoice, delivery_notes: list[frappe._dict]) -> None:
	"""The invoice has the tax rows of the last note mapped. Its fixed charges become the sum of
	those of every note of the invoice (same rows in the same order, by `_group_keys`), less the
	charges already invoiced. A charge that comes to nothing is taken off the invoice when no
	other row is worked out from a row's place."""
	rows = [tax for tax in invoice.get("taxes") or [] if tax.charge_type == "Actual"]
	if not rows:
		return
	names = [row.name for row in delivery_notes]
	invoiced = _charges_invoiced(names)
	totals: dict[int, float] = {}
	for tax in frappe.get_all(
		"Sales Taxes and Charges",
		filters={"parenttype": "Delivery Note", "parent": ("in", names), "charge_type": "Actual"},
		fields=["parent", "idx", "account_head", "cost_center", "tax_amount"],
	):
		if (tax.parent, tax.account_head, tax.cost_center or "") not in invoiced:
			totals[tax.idx] = totals.get(tax.idx, 0.0) + flt(tax.tax_amount)
	for tax in rows:
		tax.tax_amount = flt(totals.get(tax.idx), tax.precision("tax_amount"))
	if not any(tax.row_id for tax in invoice.taxes):
		kept = [tax for tax in invoice.taxes if tax.charge_type != "Actual" or flt(tax.tax_amount)]
		if len(kept) != len(invoice.taxes):
			invoice.set("taxes", kept)
			for position, tax in enumerate(invoice.taxes, start=1):
				tax.idx = position


def _make_invoice(delivery_notes: list[frappe._dict], posting_date) -> str:
	last = max(delivery_notes, key=lambda row: getdate(row.posting_date))
	if getdate(posting_date) < getdate(last.posting_date):
		frappe.throw(
			_("La date de la facture ({0}) est avant le bon de livraison {1} du {2}.").format(
				format_date(posting_date), last.name, format_date(last.posting_date)
			)
		)
	invoice = None
	for row in delivery_notes:
		invoice = make_sales_invoice(row.name, invoice)
	_add_up_fixed_charges(invoice, delivery_notes)
	invoice.shipping_rule = None
	invoice.flags.periodic_invoicing = True
	invoice.set_posting_time = 1
	invoice.posting_date = posting_date
	# counted again from the invoice date, at validation
	invoice.due_date = None
	invoice.set("payment_schedule", [])
	invoice.remarks = _remarks(delivery_notes)
	invoice.insert()
	return invoice.name


def _new_transaction() -> None:
	"""What comes next reads the database as it is now, not as it was when the request began: the
	drafts another run has just committed are seen. Nothing is written before this point. A test
	keeps its one transaction, which it rolls back at the end."""
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep -- a new transaction is the point: see the docstring


def _lock_customer(customer: str) -> None:
	"""One run at a time on a client: another run waits here until this transaction ends."""
	row = frappe.qb.DocType("Customer")
	frappe.qb.from_(row).select(row.name).where(row.name == customer).for_update().run()


def _invoice_customer(customer: str, company: str, to_date, posting_date) -> frappe._dict:
	"""In a transaction that has read nothing yet (`_new_transaction`), so that what is read after
	the lock is what the previous run left."""
	result = frappe._dict(customer=customer, invoices=[], delivery_notes=[], skipped=[], error=None)
	try:
		_lock_customer(customer)
		pending = get_unbilled_delivery_notes(customer, company, to_date)
		drafts = _draft_invoices([row.name for row in pending], lock=True)
	except BUSY:
		# the wait on another run was too long, or the database refused a read on rows that
		# another run changed meanwhile: nothing was written here
		frappe.throw(
			_("Une facturation est déjà en cours pour le client {0}. Réessayez dans un instant.").format(
				customer
			)
		)
	keys = _group_keys(pending)
	groups: dict[tuple, list] = {}
	for row in pending:
		if draft := drafts.get(row.name):
			# the delivery note is the client's; the draft is named only to who may read it
			readable = frappe.has_permission("Sales Invoice", "read", doc=draft)
			result.skipped.append({"delivery_note": row.name, "sales_invoice": draft if readable else None})
			continue
		groups.setdefault(keys[row.name], []).append(row)
	for rows in groups.values():
		result.invoices.append(_make_invoice(rows, posting_date))
		result.delivery_notes += [row.name for row in rows]
	return result


def _company(company: str | None) -> str:
	company = company or frappe.defaults.get_user_default("company")
	if not company:
		frappe.throw(_("Choisissez la société à facturer."))
	frappe.has_permission("Company", "read", doc=company, throw=True)
	return company


# The two actions
# ---------------


# both create documents: POST only, never from a link
@frappe.whitelist(methods=["POST"])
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
	_new_transaction()
	return _invoice_customer(
		customer, company, getdate(to_date or nowdate()), getdate(posting_date or nowdate())
	)


@frappe.whitelist(methods=["POST"])
def make_periodic_invoices(
	to_date: str | None = None,
	company: str | None = None,
	periode: str | None = None,
	posting_date: str | None = None,
) -> dict:
	"""Starts `run_periodic_invoices` as a background job and returns at once. `queued` is false
	when a batch of this company is already waiting or running."""
	frappe.has_permission("Sales Invoice", "create", throw=True)
	company = _company(company)
	job = frappe.enqueue(
		"trade_import.periodic_invoicing.run_periodic_invoices",
		queue="long",
		timeout=BATCH_TIMEOUT,
		job_id=f"{BATCH_EVENT}::{company}",
		deduplicate=True,
		to_date=str(getdate(to_date or nowdate())),
		company=company,
		periode=periode,
		posting_date=str(getdate(posting_date or nowdate())),
		notify=frappe.session.user,
	)
	return {"queued": bool(job)}


def run_periodic_invoices(
	to_date=None,
	company: str | None = None,
	periode: str | None = None,
	posting_date=None,
	notify: str | None = None,
) -> list[dict]:
	"""`make_periodic_invoice` for every « Périodique » client the user can read, optionally only
	those of one period. Clients with nothing to invoice are left out of the result, which is also
	sent to `notify` once the job's work is committed."""
	frappe.has_permission("Sales Invoice", "create", throw=True)
	company = _company(company)
	to_date = getdate(to_date or nowdate())
	posting_date = getdate(posting_date or nowdate())
	filters = {MODE_FIELD: PERIODIC, "disabled": 0}
	if periode:
		filters[PERIOD_FIELD] = periode
	results = []
	try:
		for customer in frappe.get_list("Customer", filters=filters, pluck="name", order_by="name", limit=0):
			results.append(_invoice_one_of_the_batch(customer, company, to_date, posting_date))
	except Exception:
		# not a refusal of one client: the job stops. What was committed stays, and the user who
		# was told to wait for a result is told there is none.
		frappe.db.rollback()
		if notify:
			_notify_failure(notify, [result for result in results if result])
			_new_transaction()
		raise
	results = [result for result in results if result]
	if notify:
		_notify(notify, results)
	return results


def _invoice_one_of_the_batch(customer: str, company: str, to_date, posting_date) -> frappe._dict | None:
	"""One client of the batch, in its own transaction: committed when its drafts are made, undone
	alone when it is refused. None when there was nothing to invoice."""
	savepoint = "periodic_invoice"
	messages = len(frappe.local.message_log)
	_new_transaction()
	frappe.db.savepoint(savepoint)
	try:
		result = _invoice_customer(customer, company, to_date, posting_date)
	except (frappe.ValidationError, frappe.PermissionError) as error:
		# one client's refused invoice is reported, the others are still invoiced
		frappe.db.rollback(save_point=savepoint)
		result = frappe._dict(
			customer=customer,
			invoices=[],
			delivery_notes=[],
			skipped=[],
			error=strip_html(str(error)) or _("Facture refusée."),
		)
	# what a client's invoice printed is in the result, not in a pile of dialogs
	del frappe.local.message_log[messages:]
	_new_transaction()
	return result if result.invoices or result.skipped or result.error else None


def _notify_failure(user: str, results: list[dict]) -> None:
	invoices = sum(len(result["invoices"]) for result in results)
	frappe.publish_realtime(BATCH_EVENT, {"results": results, "failed": True}, user=user, after_commit=True)
	frappe.get_doc(
		{
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			"subject": _("Facturation périodique interrompue"),
			"email_content": frappe.utils.escape_html(
				_(
					"La facturation s'est arrêtée sur une erreur après {0} facture(s) en brouillon."
					" Relancez-la : les bons de livraison déjà en brouillon seront laissés de côté."
				).format(invoices)
			),
		}
	).insert(ignore_permissions=True)


def _notify(user: str, results: list[dict]) -> None:
	"""The result to the user who started the batch: on their screen when they are still there, and
	as a notification they find later, or when the site has no realtime connection."""
	frappe.publish_realtime(BATCH_EVENT, {"results": results}, user=user, after_commit=True)
	invoices = sum(len(result["invoices"]) for result in results)
	to_check = [result["customer"] for result in results if result["error"] or result["skipped"]]
	lines = [_("{0} facture(s) en brouillon pour {1} client(s).").format(invoices, len(results))]
	if to_check:
		lines.append(_("À vérifier : {0}").format(", ".join(to_check)))
	for result in results:
		if result["error"]:
			lines.append(f"{result['customer']} : {result['error']}")
	frappe.get_doc(
		{
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			"subject": _("Facturation périodique terminée"),
			"email_content": "<br>".join(frappe.utils.escape_html(line) for line in lines),
		}
	).insert(ignore_permissions=True)


# Warning on a hand-made invoice
# ------------------------------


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
