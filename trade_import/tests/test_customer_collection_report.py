from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import flt, getdate, nowdate

from trade_import.tests.utils import _ensure_test_master_data, as_user, clear_request_cache, make_user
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


class TestBuildRows(UnitTestCase):
	"""The columns, from ledger balances given by hand: cases a test site does not make easily."""

	def _rows(self, vouchers, year=2026):
		def voucher(party, date, amount, outstanding):
			return frappe._dict(party=party, posting_date=date, amount=amount, outstanding=outstanding)

		with (
			patch.object(report, "voucher_balances", return_value=[voucher(*v) for v in vouchers]),
			patch.object(report, "to_invoice_by_customer", return_value={}),
			patch.object(frappe, "get_all", return_value=[]),
		):
			return {row.customer: row for row in report.build_rows("Société", year, None, 2)}

	def test_year_boundaries(self):
		row = self._rows(
			[("A", "2025-12-31", 100, 100), ("A", "2026-01-01", 200, 200), ("A", "2026-12-31", 300, 50)]
		)["A"]
		self.assertEqual((row.previous, row.month_1, row.month_12), (100, 200, 50))
		self.assertEqual((row.month_1_state, row.month_12_state), (report.UNPAID, report.PARTLY_PAID))
		self.assertEqual(row.total, 350)

	def test_cash_sale_is_paid_and_partly_paid_at_the_counter(self):
		# the invoice charged 1000; what was paid on the invoice itself is not a charge
		row = self._rows([("A", "2026-03-10", 1000, 0), ("A", "2026-04-10", 1000, 600)])["A"]
		self.assertEqual((row.month_3, row.month_3_state), (0, report.PAID))
		self.assertEqual((row.month_4, row.month_4_state), (600, report.PARTLY_PAID))

	def test_credits_and_over_credited_invoice(self):
		row = self._rows(
			[
				("A", "2026-02-01", 0, -500),  # a payment not allocated
				("A", "2026-02-05", 1000, -400),  # an invoice credited for more than was left
			]
		)["A"]
		self.assertEqual(row.credits, -900)
		self.assertEqual((row.month_2, row.month_2_state), (0, report.PAID))
		self.assertEqual(row.total, -900)

	def test_unpaid_month_is_not_diluted_by_what_is_not_a_charge(self):
		# an advance of 1000 with nothing charged (amount 0) next to an unpaid invoice of 1000
		row = self._rows([("A", "2026-05-02", 0, -600), ("A", "2026-05-10", 1000, 1000)])["A"]
		self.assertEqual((row.month_5, row.month_5_state), (1000, report.UNPAID))
		self.assertEqual(row.credits, -600)

	def test_largest_debt_first(self):
		rows = self._rows([("A", "2026-02-01", 100, 100), ("B", "2026-02-01", 900, 900)])
		self.assertEqual(list(rows), ["B", "A"])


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

	def test_a_payment_goes_to_the_month_of_its_invoice(self):
		old = self._invoice(700, posting_date=self._previous_year_date())
		self._pay(old, 300)  # paid today
		row = self._run().rows[self.customer]
		self.assertEqual(flt(row.previous), 400)
		self.assertEqual(flt(row.get(self.month)), 0)
		self.assertIsNone(row.get(f"{self.month}_state"))
		before = self._run(year=self.year - 1).rows[self.customer]
		self.assertEqual(flt(before.month_6), 400)
		self.assertEqual(before.month_6_state, report.PARTLY_PAID)

	def test_settled_invoice_of_a_previous_year_is_left_out(self):
		old = self._invoice(700, posting_date=self._previous_year_date())
		self._pay(old, 700)
		self.assertNotIn(self.customer, self._run().rows)
		# in its own year it is there, paid
		before = self._run(year=self.year - 1).rows[self.customer]
		self.assertEqual((flt(before.month_6), before.month_6_state), (0, report.PAID))

	def test_voucher_with_no_row_of_its_own_stays_in_the_total(self):
		"""ERPNext posts an exchange-rate revaluation against a voucher that does not exist."""
		invoice = self._invoice(1000)
		model = frappe.get_doc(
			"Payment Ledger Entry", {"voucher_no": invoice.name, "against_voucher_no": invoice.name}
		)
		for amount, number in ((300, "_Test RC REVAL-1"), (-120, "_Test RC REVAL-2")):
			entry = frappe.copy_doc(model)
			entry.update(
				{
					"voucher_type": "Journal Entry",
					"voucher_no": f"{number}-JV",
					"against_voucher_type": "Exchange Rate Revaluation",
					"against_voucher_no": number,
					"amount": amount,
					"amount_in_account_currency": amount,
				}
			)
			entry.db_insert()
		row = self._run().rows[self.customer]
		self.assertEqual(flt(row[self.month]), 1300)  # the invoice and the gain
		self.assertEqual(flt(row.credits), -120)  # the loss
		self.assertEqual(flt(row.total), 1180)

	# --- in the client's favour -----------------------------------------------------------------

	def test_payment_not_allocated_is_an_advance(self):
		self._pay(self._invoice(100), 150)  # 50 more than the invoice
		row = self._run().rows[self.customer]
		self.assertEqual(flt(row[self.month]), 0)
		self.assertEqual(row[f"{self.month}_state"], report.PAID)
		self.assertEqual(flt(row.credits), -50)
		self.assertEqual(flt(row.total), -50)

	def test_credit_note_not_applied_is_an_avoir(self):
		invoice = self._invoice(1000)
		credit_note = make_sales_return(invoice.name)
		credit_note.items[0].qty = -1
		credit_note.items[0].rate = 250
		credit_note.insert()
		credit_note.submit()
		row = self._run().rows[self.customer]
		# ERPNext keeps a credit note's amount on the credit note until it is applied to an invoice
		self.assertEqual(flt(row[self.month]), 1000)
		self.assertEqual(flt(row.credits), -250)
		self.assertEqual(flt(row.total), 750)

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

	def test_returned_row_is_not_a_facturer(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"company": self.company,
				"items": [
					{"item_code": self.item_code, "t_warehouse": self.warehouse, "qty": 200, "basic_rate": 1}
				],
			}
		).insert()
		entry.submit()
		with self.change_settings("Selling Settings", {"allow_multiple_items": 1}):
			note = frappe.get_doc(
				{
					"doctype": "Delivery Note",
					"company": self.company,
					"customer": self.customer,
					"currency": self.currency,
					"selling_price_list": self.price_list,
					"items": [
						{"item_code": self.item_code, "qty": 10, "rate": 100, "warehouse": self.warehouse},
						{"item_code": self.item_code, "qty": 100, "rate": 1, "warehouse": self.warehouse},
					],
				}
			).insert()
			note.submit()
			back = make_sales_return(note.name)
			back.items = [row for row in back.items if flt(row.rate) == 1]  # all of the cheap row
			back.insert()
			back.submit()
		# 1100 delivered, 100 returned: 1000 left, whatever the share of the quantities returned
		self.assertEqual(flt(self._run().rows[self.customer].to_invoice), 1000)

	def test_partly_invoiced_delivery_note_leaves_the_rest_a_facturer(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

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
		account = frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Tax", "is_group": 0}, "name"
		) or frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Liability", "is_group": 0}, "name"
		)
		note = frappe.get_doc(
			{
				"doctype": "Delivery Note",
				"company": self.company,
				"customer": self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				# a price that includes its VAT: 120 for 100 net
				"items": [{"item_code": self.item_code, "qty": 10, "rate": 120, "warehouse": self.warehouse}],
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": account,
						"description": "TVA",
						"rate": 20,
						"included_in_print_rate": 1,
					}
				],
			}
		).insert()
		note.submit()
		self.assertEqual(flt(self._run().rows[self.customer].to_invoice), 1200)
		invoice = make_sales_invoice(note.name)
		invoice.items[0].qty = 5
		invoice.insert()
		invoice.submit()
		# half is invoiced: half of 1200 is left, taxes included
		self.assertEqual(flt(self._run().rows[self.customer].to_invoice), 600)

	# --- filters and restriction ----------------------------------------------------------------

	def test_customer_group_filter(self):
		self._invoice(100)
		group = frappe.db.get_value("Customer", self.customer, "customer_group")
		self.assertIn(self.customer, self._run(customer_group=group).rows)
		other = frappe.get_doc(
			{"doctype": "Customer Group", "customer_group_name": "_Test RC Groupe vide", "is_group": 0}
		).insert(ignore_permissions=True)
		self.assertEqual(self._run(customer_group=other.name).rows, {})

	def test_sales_person_filter_takes_the_people_under_a_group(self):
		self._invoice(100)
		root = (
			frappe.get_doc({"doctype": "Sales Person", "sales_person_name": "_Test RC Équipe", "is_group": 1})
			.insert(ignore_permissions=True)
			.name
		)
		person = frappe.get_doc(
			{
				"doctype": "Sales Person",
				"sales_person_name": "_Test RC Commercial",
				"parent_sales_person": root,
			}
		).insert(ignore_permissions=True)
		customer = frappe.get_doc("Customer", self.customer)
		customer.append("sales_team", {"sales_person": person.name, "allocated_percentage": 100})
		customer.save(ignore_permissions=True)
		other = self._customer("_Test RC Client B")
		self._invoice(200, customer=other)

		for name in (person.name, root):
			rows = self._run(sales_person=name).rows
			self.assertIn(self.customer, rows)
			self.assertNotIn(other, rows)

	def test_a_user_only_gets_the_clients_they_can_read(self):
		theirs = self._customer("_Test RC Client B")
		self._invoice(100)
		self._invoice(200, customer=theirs)
		user = make_user("rc-commercial@example.com", "Sales Manager", case=self)
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Customer", "for_value": theirs}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		with as_user(user):
			rows = self._run().rows
		self.assertEqual(list(rows), [theirs])

	def test_a_limited_salesperson_only_gets_their_clients(self):
		"""The rule of trade_import.sales_controls reaches the report through the list of clients."""
		self._invoice(100)
		role = "Sales Manager"
		user = make_user("rc-limite@example.com", role, case=self)
		with self.change_settings(
			"Trade Import Settings", {"limiter_commerciaux": 1, "role_commercial_limite": role}
		):
			with as_user(user):
				# no sales person of their own: no client
				self.assertEqual(self._run().rows, {})

	def test_a_limited_salesperson_gets_the_clients_of_their_sales_person(self):
		theirs = self._customer("_Test RC Client B")
		self._invoice(100)
		self._invoice(200, customer=theirs)
		role = "Sales Manager"
		user = make_user("rc-equipe@example.com", role, case=self)
		gender = frappe.db.get_value("Gender", {}, "name") or (
			frappe.get_doc({"doctype": "Gender", "gender": "_Test RC"}).insert(ignore_permissions=True).name
		)
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "rc-equipe",
				"company": self.company,
				"gender": gender,
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"status": "Active",
				"user_id": user,
			}
		).insert(ignore_permissions=True)
		group = frappe.get_doc(
			{"doctype": "Sales Person", "sales_person_name": "_Test RC Groupe", "is_group": 1}
		).insert(ignore_permissions=True)
		person = frappe.get_doc(
			{
				"doctype": "Sales Person",
				"sales_person_name": "_Test RC Vendeur",
				"parent_sales_person": group.name,
				"employee": employee.name,
				"enabled": 1,
			}
		).insert(ignore_permissions=True)
		customer = frappe.get_doc("Customer", theirs)
		customer.append("sales_team", {"sales_person": person.name, "allocated_percentage": 100})
		customer.save(ignore_permissions=True)
		clear_request_cache()
		with self.change_settings(
			"Trade Import Settings", {"limiter_commerciaux": 1, "role_commercial_limite": role}
		):
			with as_user(user):
				rows = self._run().rows
		self.assertEqual(list(rows), [theirs])
		self.assertEqual(flt(rows[theirs].total), 200)

	def test_a_sales_manager_runs_the_report_from_the_desk(self):
		"""Through Frappe's own report runner: the roles of the report and the right to report on
		the DocType the report is attached to."""
		from frappe.desk.query_report import run

		self._invoice(100)
		manager = make_user("rc-chef@example.com", "Sales Manager", case=self)
		seller = make_user("rc-vendeur@example.com", "Sales User", case=self)
		filters = {"company": self.company, "year": self.year}
		with as_user(manager):
			result = run("Customer Collection By Month", filters=filters)
		customers = [row.get("customer") for row in result["result"] if isinstance(row, dict)]
		self.assertIn(self.customer, customers)
		with as_user(seller):
			self.assertRaises(frappe.PermissionError, run, "Customer Collection By Month", filters=filters)

	def test_company_the_user_may_not_read_is_refused(self):
		self._invoice(100)
		user = make_user("rc-autre@example.com", "Sales Manager", case=self)
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		if not other:
			other = (
				frappe.get_doc(
					{
						"doctype": "Company",
						"company_name": "_Test RC Autre Société",
						"abbr": "TRCA",
						"default_currency": self.currency,
						"country": frappe.db.get_value("Company", self.company, "country"),
					}
				)
				.insert(ignore_permissions=True)
				.name
			)
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		with as_user(user):
			self.assertRaises(frappe.PermissionError, self._run)

	def test_many_clients_are_restricted_without_an_sql_list(self):
		theirs = self._customer("_Test RC Client B")
		self._invoice(100)
		self._invoice(200, customer=theirs)
		user = make_user("rc-commercial@example.com", "Sales Manager", case=self)
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Customer", "for_value": theirs}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		with patch.object(report, "MAX_SQL_NAMES", 0), as_user(user):
			rows = self._run().rows
		self.assertEqual(list(rows), [theirs])

	def test_report_is_not_given_to_every_salesperson(self):
		roles = {row.role for row in frappe.get_doc("Report", "Customer Collection By Month").roles}
		self.assertNotIn("Sales User", roles)
		self.assertTrue({"Accounts User", "Accounts Manager", "Sales Manager"} <= roles)

	def test_summary_and_help_text(self):
		self._invoice(100)
		result = self._run()
		self.assertIn(str(self.year), result.message)
		self.assertEqual(result.summary[0]["label"], "Total encours")
		self.assertEqual(len(result.columns), 18)  # client, name, antérieur, 12 months, 3 totals
