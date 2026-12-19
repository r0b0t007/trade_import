"""Recouvrement clients (CHW-389): what each client still owes, by month of the invoice.

One row per client, one column per month of the year chosen. A cell is what is left to pay today
on that month's invoices, with its state (paid, partly paid, unpaid). This is the situation now,
not a month-end balance of the past: a payment received in March for a January invoice empties
January's cell.

Read from the Payment Ledger, where ERPNext keeps what is left on every voucher, in the company's
currency (a foreign-currency balance at its booked rate until it is revalued). Only the vouchers
dated up to the end of the year chosen are taken; later ones are left out of every column.

- « Antérieur »: left to pay on vouchers dated before the year.
- A month: left to pay on what was charged to the client that month. Mostly invoices; also a
  journal entry that debits the client (an unpaid cheque put back on its account, a debt moved
  from another account), a refund paid to the client, and an exchange-rate revaluation.
- « Avances et avoirs »: what the client has in its favour and that is not applied to an invoice
  yet (a payment not allocated, a credit note not applied), as a negative amount. With ERPNext's
  advances in a separate party account, they are here too.
- « Total encours »: Antérieur + the twelve months + Avances et avoirs. For the current year, or
  whenever no voucher of the client is dated after the year, it is the client's balance in the
  General Ledger today. For a past year followed by other vouchers it is not a balance at any
  date: it is what is left today on that year's and earlier vouchers.
- « À facturer »: delivery notes dated up to the end of the year, submitted and not invoiced yet,
  taxes included. Not in the total: nothing is posted for them. By quantity, row by row, as
  ERPNext counts them for the credit limit: the row's net amount for the quantity delivered, less
  returned, less invoiced, with the note's taxes on top in the note's own proportion. So an
  estimate where the rows of a note bear different tax rates, and a credit note on the price
  alone does not put an invoiced delivery back here.

Not told apart: an exchange-rate revaluation is in the month of its date when it raises the debt
and in « Avances et avoirs » when it lowers it; the total is right either way.

What the report cannot know: a cheque or an LCN entered as a payment settles its invoice the day
it is received, not the day it is cashed, and the columns are by invoice date, not by due date.

Who sees what: the clients the user can read, with the user permissions and the rule of a
salesperson limited to their own clients (trade_import.sales_controls), as in the list of clients.
A script report does not go through those rules by itself.
"""

import frappe
from frappe import _
from frappe.query_builder import Case
from frappe.query_builder.functions import Coalesce, Min, Sum
from frappe.utils import cint, flt, getdate, nowdate

# above this many clients the restriction is applied in Python rather than as an SQL list
MAX_SQL_NAMES = 1000
PAID, PARTLY_PAID, UNPAID = "paid", "partly_paid", "unpaid"


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("company"):
		frappe.throw(_("Choisissez une société."))
	frappe.has_permission("Company", "read", doc=filters.company, throw=True)
	year = cint(filters.get("year")) or getdate(nowdate()).year
	if not 1900 <= year <= 2200:
		frappe.throw(_("Année invalide : {0}").format(year))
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
	months = (
		_("Janvier"),
		_("Février"),
		_("Mars"),
		_("Avril"),
		_("Mai"),
		_("Juin"),
		_("Juillet"),
		_("Août"),
		_("Septembre"),
		_("Octobre"),
		_("Novembre"),
		_("Décembre"),
	)
	columns += [
		{"fieldname": f"month_{number}", "label": label, **currency}
		for number, label in enumerate(months, start=1)
	]
	columns += [
		{"fieldname": "credits", "label": _("Avances et avoirs"), **currency, "width": 140},
		{"fieldname": "total", "label": _("Total encours"), **currency, "width": 130},
		{"fieldname": "to_invoice", "label": _("À facturer"), **currency},
	]
	return columns


def _tree(doctype: str, name: str) -> list[str]:
	"""`name` and everything under it in a tree DocType."""
	bounds = frappe.db.get_value(doctype, name, ["lft", "rgt"])
	if not bounds:
		return []
	return frappe.get_all(doctype, filters={"lft": (">=", bounds[0]), "rgt": ("<=", bounds[1])}, pluck="name")


def allowed_customers(filters) -> set[str] | None:
	"""The clients the user can read that the filters leave, or None when that is every client."""
	conditions = {}
	if group := filters.get("customer_group"):
		conditions["customer_group"] = ("in", _tree("Customer Group", group))
	names = set(frappe.get_list("Customer", filters=conditions, pluck="name", limit=0))
	if sales_person := filters.get("sales_person"):
		names &= set(
			frappe.get_all(
				"Sales Team",
				filters={
					"parenttype": "Customer",
					"sales_person": ("in", _tree("Sales Person", sales_person)),
				},
				pluck="parent",
			)
		)
	elif not conditions and len(names) == frappe.db.count("Customer"):
		return None
	return names


def _restrict(query, column, customers: set[str] | None):
	if customers is not None and len(customers) <= MAX_SQL_NAMES:
		return query.where(column.isin(sorted(customers)))
	return query


def voucher_balances(company: str, year_start, year_end, customers: set[str] | None) -> list[frappe._dict]:
	"""What is left on every voucher of the clients' receivable accounts: its date, what it charged
	the client and its balance after everything applied to it.

	A voucher with no row of its own (an exchange-rate revaluation is posted against a voucher that
	does not exist) takes the date of its first row and is its own charge. Settled vouchers dated
	before the year are left out in SQL: they change no column."""
	if customers is not None and not customers:
		return []
	ple = frappe.qb.DocType("Payment Ledger Entry")
	own = (ple.voucher_type == ple.against_voucher_type) & (ple.voucher_no == ple.against_voucher_no)
	posting_date = Coalesce(Min(Case().when(own, ple.posting_date)), Min(ple.posting_date))
	outstanding = Sum(ple.amount)
	query = (
		frappe.qb.from_(ple)
		.select(
			ple.party,
			ple.against_voucher_type,
			ple.against_voucher_no,
			posting_date.as_("posting_date"),
			Sum(Case().when(own, 1).else_(0)).as_("own_rows"),
			Sum(Case().when(own, ple.amount).else_(0)).as_("own_total"),
			# what the voucher itself charged: a payment made on the invoice (cash sale, write-off)
			# is also one of its own rows, and is not a charge
			Sum(Case().when(own & (ple.amount > 0), ple.amount).else_(0)).as_("amount"),
			outstanding.as_("outstanding"),
		)
		.where(ple.delinked == 0)
		.where(ple.company == company)
		.where(ple.party_type == "Customer")
		.where(ple.account_type == "Receivable")
		.groupby(ple.party, ple.against_voucher_type, ple.against_voucher_no)
		.having(posting_date <= year_end)
		.having((outstanding != 0) | (posting_date >= year_start))
	)
	rows = _restrict(query, ple.party, customers).run(as_dict=True)
	if customers is not None:
		rows = [row for row in rows if row.party in customers]
	for row in rows:
		if not row.own_rows:
			row.amount = max(flt(row.outstanding), 0.0)
		elif row.against_voucher_type == "Payment Entry":
			# a payment charges the client only when it is a refund. With advances in a separate
			# party account, applying an advance also debits the payment itself: not a charge.
			row.amount = max(flt(row.own_total), 0.0)
	return rows


def to_invoice_by_customer(company: str, year_end, customers: set[str] | None) -> dict[str, float]:
	"""Delivery notes not invoiced yet, taxes included, by quantity and row by row."""
	if customers is not None and not customers:
		return {}
	note = frappe.qb.DocType("Delivery Note")
	item = frappe.qb.DocType("Delivery Note Item")
	invoice = frappe.qb.DocType("Sales Invoice")
	invoice_item = frappe.qb.DocType("Sales Invoice Item")
	invoiced = (
		frappe.qb.from_(invoice_item)
		.join(invoice)
		.on(invoice.name == invoice_item.parent)
		.select(invoice_item.dn_detail, Sum(invoice_item.stock_qty).as_("stock_qty"))
		.where(invoice.docstatus == 1)
		.where(invoice.company == company)
		.where(invoice.is_return == 0)
		.where(invoice_item.dn_detail.isnotnull())
		.groupby(invoice_item.dn_detail)
	).as_("invoiced")
	query = (
		frappe.qb.from_(note)
		.join(item)
		.on(item.parent == note.name)
		.left_join(invoiced)
		.on(invoiced.dn_detail == item.name)
		.select(
			note.customer,
			note.base_net_total,
			note.base_grand_total,
			item.base_net_amount,
			item.stock_qty,
			item.returned_qty,
			invoiced.stock_qty.as_("invoiced_qty"),
		)
		.where(note.docstatus == 1)
		.where(note.company == company)
		.where(note.is_return == 0)
		.where(note.status != "Closed")
		.where(note.per_billed < 100)
		.where(note.posting_date <= year_end)
	)
	totals: dict[str, float] = {}
	for row in _restrict(query, note.customer, customers).run(as_dict=True):
		if customers is not None and row.customer not in customers:
			continue
		delivered = flt(row.stock_qty)
		left = delivered - flt(row.returned_qty) - flt(row.invoiced_qty)
		if delivered <= 0 or left <= 0:
			continue
		with_taxes = flt(row.base_grand_total) / flt(row.base_net_total) if flt(row.base_net_total) else 1
		amount = flt(row.base_net_amount) * left / delivered * with_taxes
		totals[row.customer] = totals.get(row.customer, 0.0) + amount
	return totals


def month_state(invoiced: float, left: float, precision: int) -> str:
	if flt(left, precision) <= 0:
		return PAID
	return UNPAID if flt(left, precision) >= flt(invoiced, precision) else PARTLY_PAID


def build_rows(company: str, year: int, customers: set[str] | None, precision: int) -> list[frappe._dict]:
	year_start, year_end = getdate(f"{year}-01-01"), getdate(f"{year}-12-31")
	rows: dict[str, frappe._dict] = {}

	def row_of(customer: str) -> frappe._dict:
		if customer not in rows:
			rows[customer] = frappe._dict(
				customer=customer, previous=0.0, credits=0.0, total=0.0, to_invoice=0.0, invoiced={}
			)
		return rows[customer]

	for voucher in voucher_balances(company, year_start, year_end, customers):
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

	for customer, amount in to_invoice_by_customer(company, year_end, customers).items():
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
