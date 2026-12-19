"""Recouvrement clients (CHW-389): what each client still owes, by month of the invoice.

One row per client, one column per month of the year chosen. A cell is what is left to pay today
on that month's invoices, with its state (paid, partly paid, unpaid). This is the situation now,
not a month-end balance of the past: a payment received in March for a January invoice empties
January's cell.

Read from the Payment Ledger, where ERPNext keeps what is left on every voucher, in the company's
currency. So besides invoices it holds what was posted on the client by journal entry, and the
client's total here is its receivable balance in the ledger, for the vouchers dated up to the end
of the year chosen (later vouchers are left out of every column).

- « Antérieur »: left to pay on vouchers dated before the year.
- « Avances et avoirs »: what the client has in its favour and that is not applied to an invoice
  yet (a payment not allocated, a credit note not applied), as a negative amount.
- « Total encours »: Antérieur + the twelve months + Avances et avoirs.
- « À facturer »: delivery notes submitted and not invoiced yet, taxes included. Not in the total:
  nothing is posted for them. Worked out on the delivery note (grand total, less the part
  invoiced, less the part returned), so an estimate on a note that is partly invoiced with rows
  at different tax rates.

A salesperson limited to their own clients (trade_import.sales_controls) only gets those: a script
report does not go through the permission rules of the list, the same condition is applied here.
"""

import frappe
from frappe import _
from frappe.query_builder import Case
from frappe.query_builder.functions import Min, Sum
from frappe.utils import cint, flt, getdate, nowdate

from trade_import import sales_controls

MONTHS = (
	"Janvier",
	"Février",
	"Mars",
	"Avril",
	"Mai",
	"Juin",
	"Juillet",
	"Août",
	"Septembre",
	"Octobre",
	"Novembre",
	"Décembre",
)
PAID, PARTLY_PAID, UNPAID = "paid", "partly_paid", "unpaid"


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("company"):
		frappe.throw(_("Choisissez une société."))
	year = cint(filters.get("year")) or getdate(nowdate()).year
	precision = frappe.get_precision("Sales Invoice", "outstanding_amount") or 2
	customers = allowed_customers(filters)
	rows = build_rows(filters.company, year, customers, precision)
	if cint(filters.get("only_with_balance")):
		rows = [row for row in rows if flt(row.total, precision) or flt(row.to_invoice, precision)]
	message = _(
		"Situation à ce jour : chaque montant est ce qui reste à payer aujourd'hui sur les pièces du"
		" mois, pas un solde de fin de mois. Les pièces datées après {0} ne sont pas reprises."
	).format(year)
	return get_columns(), rows, message, None, get_summary(rows, precision)


def get_columns():
	currency = {"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 115}
	columns = [
		{
			"fieldname": "customer",
			"label": _("Client"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 180,
		},
		{"fieldname": "customer_name", "label": _("Nom du client"), "fieldtype": "Data", "width": 200},
		{"fieldname": "previous", "label": _("Antérieur"), **currency},
	]
	columns += [
		{"fieldname": f"month_{number}", "label": _(label), **currency}
		for number, label in enumerate(MONTHS, start=1)
	]
	columns += [
		{"fieldname": "credits", "label": _("Avances et avoirs"), **currency, "width": 140},
		{"fieldname": "total", "label": _("Total encours"), **currency, "width": 130},
		{"fieldname": "to_invoice", "label": _("À facturer"), **currency},
	]
	return columns


def allowed_customers(filters) -> list[str] | None:
	"""The clients the filters and the user's restriction leave, or None for all of them."""
	customer = frappe.qb.DocType("Customer")
	query = frappe.qb.from_(customer).select(customer.name)
	restricted = False
	if group := filters.get("customer_group"):
		bounds = frappe.db.get_value("Customer Group", group, ["lft", "rgt"])
		if not bounds:
			return []
		groups = frappe.get_all(
			"Customer Group", filters={"lft": (">=", bounds[0]), "rgt": ("<=", bounds[1])}, pluck="name"
		)
		query = query.where(customer.customer_group.isin(groups))
		restricted = True
	names = None
	if restricted:
		names = set(query.run(pluck=True))
	if sales_person := filters.get("sales_person"):
		team = set(
			frappe.get_all(
				"Sales Team",
				filters={"parenttype": "Customer", "sales_person": sales_person},
				pluck="parent",
			)
		)
		names = team if names is None else names & team
	user = frappe.session.user
	if sales_controls._is_limited(user):
		own = set(
			frappe.db.sql_list(
				"select name from `tabCustomer` where "
				+ sales_controls._customer_in("`tabCustomer`.`name`", user)
			)
		)
		names = own if names is None else names & own
	return None if names is None else sorted(names)


def voucher_balances(company: str, year_end, customers: list[str] | None) -> list[frappe._dict]:
	"""What is left on every voucher of the clients' receivable accounts: its own date, its own
	amount and the balance after everything applied to it."""
	ple = frappe.qb.DocType("Payment Ledger Entry")
	own = (ple.voucher_type == ple.against_voucher_type) & (ple.voucher_no == ple.against_voucher_no)
	query = (
		frappe.qb.from_(ple)
		.select(
			ple.party,
			ple.against_voucher_type,
			ple.against_voucher_no,
			Min(Case().when(own, ple.posting_date)).as_("posting_date"),
			Sum(Case().when(own, ple.amount).else_(0)).as_("amount"),
			Sum(ple.amount).as_("outstanding"),
		)
		.where(ple.delinked == 0)
		.where(ple.company == company)
		.where(ple.party_type == "Customer")
		.where(ple.account_type == "Receivable")
		.groupby(ple.party, ple.against_voucher_type, ple.against_voucher_no)
	)
	if customers is not None:
		if not customers:
			return []
		query = query.where(ple.party.isin(customers))
	rows = query.run(as_dict=True)
	# a voucher without a row of its own (applied to a voucher of another party account) has no date
	return [row for row in rows if row.posting_date and getdate(row.posting_date) <= year_end]


def to_invoice_by_customer(company: str, customers: list[str] | None) -> dict[str, float]:
	note = frappe.qb.DocType("Delivery Note")
	query = (
		frappe.qb.from_(note)
		.select(note.customer, note.base_grand_total, note.per_billed, note.per_returned)
		.where(note.docstatus == 1)
		.where(note.company == company)
		.where(note.is_return == 0)
		.where(note.status != "Closed")
		.where(note.per_billed < 100)
	)
	if customers is not None:
		if not customers:
			return {}
		query = query.where(note.customer.isin(customers))
	totals: dict[str, float] = {}
	for row in query.run(as_dict=True):
		left = max(0.0, 100 - flt(row.per_billed) - flt(row.per_returned))
		totals[row.customer] = totals.get(row.customer, 0.0) + flt(row.base_grand_total) * left / 100
	return totals


def month_state(invoiced: float, left: float, precision: int) -> str:
	if flt(left, precision) <= 0:
		return PAID
	return UNPAID if flt(left, precision) >= flt(invoiced, precision) else PARTLY_PAID


def build_rows(company: str, year: int, customers: list[str] | None, precision: int) -> list[frappe._dict]:
	year_start, year_end = getdate(f"{year}-01-01"), getdate(f"{year}-12-31")
	rows: dict[str, frappe._dict] = {}

	def row_of(customer: str) -> frappe._dict:
		if customer not in rows:
			rows[customer] = frappe._dict(
				customer=customer, previous=0.0, credits=0.0, total=0.0, to_invoice=0.0, invoiced={}
			)
		return rows[customer]

	for voucher in voucher_balances(company, year_end, customers):
		row = row_of(voucher.party)
		left = flt(voucher.outstanding)
		row.total += left
		if flt(voucher.amount) <= 0:
			# a payment or a credit note of its own: what is not applied yet is in the client's favour
			row.credits += left
			continue
		date = getdate(voucher.posting_date)
		if left < 0:
			# more was applied to the invoice than it was for (a credit note after the payment)
			row.credits += left
			left = 0.0
		if date < year_start:
			row.previous += left
			continue
		key = f"month_{date.month}"
		row[key] = flt(row.get(key)) + left
		row.invoiced[key] = flt(row.invoiced.get(key)) + flt(voucher.amount)

	for customer, amount in to_invoice_by_customer(company, customers).items():
		row_of(customer).to_invoice = amount

	names = dict(
		frappe.get_all(
			"Customer", filters={"name": ("in", list(rows))}, fields=["name", "customer_name"], as_list=True
		)
	)
	result = []
	for row in rows.values():
		invoiced = row.pop("invoiced")
		for key, amount in invoiced.items():
			row[key] = flt(row[key], precision)
			row[f"{key}_state"] = month_state(amount, row[key], precision)
		for key in ("previous", "credits", "total", "to_invoice"):
			row[key] = flt(row[key], precision)
		row.customer_name = names.get(row.customer)
		result.append(row)
	result.sort(key=lambda row: (-row.total, row.customer_name or row.customer))
	return result


def get_summary(rows: list[frappe._dict], precision: int) -> list[dict]:
	currency = {"datatype": "Currency"}
	total = flt(sum(row.total for row in rows), precision)
	return [
		{
			"value": total,
			"label": _("Total encours"),
			"indicator": "Red" if total > 0 else "Green",
			**currency,
		},
		{
			"value": flt(sum(row.previous for row in rows), precision),
			"label": _("Dont antérieur"),
			"indicator": "Orange",
			**currency,
		},
		{
			"value": flt(sum(row.credits for row in rows), precision),
			"label": _("Avances et avoirs"),
			"indicator": "Blue",
			**currency,
		},
		{
			"value": flt(sum(row.to_invoice for row in rows), precision),
			"label": _("À facturer"),
			"indicator": "Grey",
			**currency,
		},
	]
