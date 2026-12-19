from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import flt, getdate, nowdate

from trade_import import sales_controls
from trade_import.tests.utils import _ensure_test_master_data
from trade_import.trade_import.report.customer_collection_by_month import (
	customer_collection_by_month as report,
)


class TestMonthState(UnitTestCase):
	def test_states(self):
		self.assertEqual(report.month_state(100, 0, 2), report.PAID)
		self.assertEqual(report.month_state(100, 40, 2), report.PARTLY_PAID)
		self.assertEqual(report.month_state(100, 100, 2), report.UNPAID)
		# rounding noise is not a debt
		self.assertEqual(report.month_state(100, 0.004, 2), report.PAID)


class TestCustomerCollectionReport(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		(
			self.company,
			self.currency,
			self.price_list,
			self.warehouse,
			self.item_code,
			self.base_customer,
		) = _ensure_test_master_data()
		self.today = getdate(nowdate())
		self.year = self.today.year
		self.month = f"month_{self.today.month}"
		self.customer = self._customer("_Test RC Client A")

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	# --- data ---------------------------------------------------------------------------------

	def _customer(self, name: str) -> str:
		if not frappe.db.exists("Customer", name):
			source = frappe.db.get_value(
				"Customer", self.base_customer, ["customer_group", "territory"], as_dict=True
			)
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": name,
					"customer_type": "Company",
					"customer_group": source.customer_group,
					"territory": source.territory,
				}
			).insert(ignore_permissions=True)
		return name

	def _invoice(self, amount: float, customer: str | None = None, posting_date=None):
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": self.company,
				"customer": customer or self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"set_posting_time": 1,
				"posting_date": posting_date or nowdate(),
				"due_date": posting_date or nowdate(),
				"items": [{"item_code": self.item_code, "qty": 1, "rate": amount}],
			}
		).insert()
		invoice.submit()
		return invoice

	def _pay(self, invoice, amount: float):
		if not frappe.db.exists("Mode of Payment", "Cash"):  # a fresh site has none
			frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": "Cash", "type": "Cash"}).insert(
				ignore_permissions=True
			)
		payment = get_payment_entry("Sales Invoice", invoice.name)
		payment.paid_to = frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Cash", "is_group": 0}, "name"
		)
		payment.paid_to_account_currency = self.currency
		payment.mode_of_payment = "Cash"
		payment.paid_amount = payment.received_amount = amount
		payment.references[0].allocated_amount = min(amount, flt(invoice.outstanding_amount))
		payment.insert()
		payment.submit()
		return payment

	def _previous_year_date(self) -> str:
		year = self.year - 1
		if not frappe.db.exists(
			"Fiscal Year",
			{"year_start_date": ("<=", f"{year}-06-30"), "year_end_date": (">=", f"{year}-06-30")},
		):
			frappe.get_doc(
				{
					"doctype": "Fiscal Year",
					"year": f"_Test RC FY {year}",
					"year_start_date": f"{year}-01-01",
					"year_end_date": f"{year}-12-31",
				}
			).insert(ignore_permissions=True)
		return f"{year}-06-30"

	def _run(self, **filters):
		filters = {"company": self.company, "year": self.year, **filters}
		columns, rows, message, _chart, summary = report.execute(filters)
		return frappe._dict(
			columns=columns, rows={row.customer: row for row in rows}, message=message, summary=summary
		)

	# --- months -------------------------------------------------------------------------------

	def test_unpaid_partly_paid_and_paid_invoices(self):
		unpaid = self._customer("_Test RC Client B")
		paid = self._customer("_Test RC Client C")
		self._invoice(1000)
		self._pay(self._invoice(500), 200)
		self._invoice(300, customer=unpaid)
		self._pay(self._invoice(400, customer=paid), 400)

		rows = self._run().rows
		row = rows[self.customer]
		self.assertEqual(flt(row[self.month]), 1300)  # 1000 + (500 - 200)
		self.assertEqual(row[f"{self.month}_state"], report.PARTLY_PAID)
		self.assertEqual(flt(row.total), 1300)
		self.assertEqual(flt(row.previous), 0)
		self.assertEqual(rows[unpaid][f"{self.month}_state"], report.UNPAID)
		self.assertEqual(flt(rows[unpaid].total), 300)
		self.assertEqual(rows[paid][f"{self.month}_state"], report.PAID)
		self.assertEqual(flt(rows[paid][self.month]), 0)
		# largest debt first
		ours = [name for name in rows if name in (self.customer, unpaid, paid)]
		self.assertEqual(ours, [self.customer, unpaid, paid])

	def test_only_with_balance_leaves_settled_clients_out(self):
		self._pay(self._invoice(400), 400)
		self.assertIn(self.customer, self._run().rows)
		self.assertNotIn(self.customer, self._run(only_with_balance=1).rows)

	def test_invoice_of_a_previous_year_is_in_anterieur(self):
		self._invoice(700, posting_date=self._previous_year_date())
		self._invoice(100)
		row = self._run().rows[self.customer]
		self.assertEqual(flt(row.previous), 700)
		self.assertEqual(flt(row[self.month]), 100)
		self.assertEqual(flt(row.total), 800)
		# seen from the previous year, this year's invoice is left out
		before = self._run(year=self.year - 1).rows[self.customer]
		self.assertEqual(flt(before.month_6), 700)
		self.assertEqual(flt(before.total), 700)

	# --- in the client's favour -----------------------------------------------------------------

	def test_payment_not_allocated_is_an_advance(self):
		self._pay(self._invoice(100), 150)  # 50 more than the invoice
		row = self._run().rows[self.customer]
		self.assertEqual(flt(row[self.month]), 0)
		self.assertEqual(row[f"{self.month}_state"], report.PAID)
		self.assertEqual(flt(row.credits), -50)
		self.assertEqual(flt(row.total), -50)

	def test_credit_note_lowers_what_is_left(self):
		invoice = self._invoice(1000)
		credit_note = make_sales_return(invoice.name)
		credit_note.items[0].qty = -1
		credit_note.items[0].rate = 250
		credit_note.insert()
		credit_note.submit()
		row = self._run().rows[self.customer]
		self.assertEqual(flt(row.total), 750)
		self.assertEqual(flt(row[self.month]) + flt(row.credits), 750)

	def test_total_is_the_receivable_balance_of_the_ledger(self):
		self._invoice(1000)
		self._pay(self._invoice(500), 650)
		self._invoice(80, posting_date=self._previous_year_date())
		balance = frappe.db.sql(
			"""select sum(debit - credit) from `tabGL Entry`
			where is_cancelled = 0 and party_type = 'Customer' and party = %s and company = %s""",
			(self.customer, self.company),
		)[0][0]
		self.assertEqual(flt(self._run().rows[self.customer].total), flt(balance))

	# --- to invoice -----------------------------------------------------------------------------

	def test_delivery_note_not_invoiced_is_a_facturer_and_not_in_the_total(self):
		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"company": self.company,
				"items": [
					{"item_code": self.item_code, "t_warehouse": self.warehouse, "qty": 10, "basic_rate": 50}
				],
			}
		).insert()
		entry.submit()
		note = frappe.get_doc(
			{
				"doctype": "Delivery Note",
				"company": self.company,
				"customer": self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"items": [{"item_code": self.item_code, "qty": 4, "rate": 100, "warehouse": self.warehouse}],
			}
		).insert()
		note.submit()
		result = self._run(only_with_balance=1)
		row = result.rows[self.customer]
		self.assertEqual(flt(row.to_invoice), 400)
		self.assertEqual(flt(row.total), 0)

	# --- filters and restriction ----------------------------------------------------------------

	def test_customer_group_filter(self):
		self._invoice(100)
		group = frappe.db.get_value("Customer", self.customer, "customer_group")
		self.assertIn(self.customer, self._run(customer_group=group).rows)
		other = frappe.get_doc(
			{"doctype": "Customer Group", "customer_group_name": "_Test RC Groupe vide", "is_group": 0}
		).insert(ignore_permissions=True)
		self.assertEqual(self._run(customer_group=other.name).rows, {})

	def test_a_limited_salesperson_only_gets_their_clients(self):
		theirs = self._customer("_Test RC Client B")
		self._invoice(100)
		self._invoice(200, customer=theirs)
		condition = f"`tabCustomer`.`name` = {frappe.db.escape(theirs)}"
		with (
			patch.object(sales_controls, "_is_limited", return_value=True),
			patch.object(sales_controls, "_customer_in", return_value=condition),
		):
			rows = self._run().rows
		self.assertEqual(list(rows), [theirs])

	def test_summary_and_help_text(self):
		self._invoice(100)
		result = self._run()
		self.assertIn(str(self.year), result.message)
		self.assertEqual(result.summary[0]["label"], "Total encours")
		self.assertEqual(len(result.columns), 18)  # client, name, antérieur, 12 months, 3 totals
