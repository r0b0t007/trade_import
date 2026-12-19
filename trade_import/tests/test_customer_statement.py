import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, fmt_money, nowdate

from trade_import import customer_statement
from trade_import.tests.utils import _ensure_test_master_data, as_user, make_user

CUSTOMER = "_Test RL Client"


class TestCustomerStatement(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		(
			self.company,
			self.currency,
			self.price_list,
			self.warehouse,
			self.item_code,
			base_customer,
		) = _ensure_test_master_data()
		if not frappe.db.exists("Customer", CUSTOMER):
			source = frappe.db.get_value(
				"Customer", base_customer, ["customer_group", "territory"], as_dict=True
			)
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": CUSTOMER,
					"customer_type": "Company",
					"customer_group": source.customer_group,
					"territory": source.territory,
				}
			).insert(ignore_permissions=True)
		self.customer = CUSTOMER
		self.today = nowdate()

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def _invoice(self, amount: float):
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": self.company,
				"customer": self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"posting_date": self.today,
				"due_date": self.today,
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
		payment.references[0].allocated_amount = min(amount, invoice.outstanding_amount)
		payment.insert()
		payment.submit()
		return payment

	def _html(self, from_date=None, to_date=None) -> str:
		return customer_statement.get_statement_html(
			self.customer, self.company, from_date or self.today, to_date or self.today
		)

	def _money(self, amount: float) -> str:
		return fmt_money(amount, currency=self.currency)

	def test_invoice_payment_and_balances_in_french(self):
		invoice = self._invoice(1000)
		payment = self._pay(invoice, 400)
		html = self._html()
		for text in (
			"Relevé de compte",
			CUSTOMER,
			"Solde au début de la période",
			"Total de la période",
			"Solde à la fin de la période",
			"Facture",
			"Règlement",
			invoice.name,
			payment.name,
			self._money(1000),
			self._money(400),
			self._money(600),
			"Ancienneté du solde",
		):
			self.assertIn(text, html)
		# nothing of ERPNext's English statement is left
		for text in ("STATEMENT OF ACCOUNTS", "Opening", "Closing (Opening + Total)", "Sales Invoice"):
			self.assertNotIn(text, html)

	def test_summary_rows_do_not_depend_on_the_language(self):
		"""General Ledger names its opening, total and closing rows in the user's language."""
		self._invoice(1000)
		lang = frappe.local.lang
		self.addCleanup(setattr, frappe.local, "lang", lang)
		frappe.local.lang = "fr"
		html = self._html()
		for text in ("Solde au début de la période", "Total de la période", "Solde à la fin de la période"):
			self.assertEqual(html.count(text), 1, text)

	def test_credit_note_is_an_avoir(self):
		invoice = self._invoice(1000)
		credit_note = make_sales_return(invoice.name)
		credit_note.items[0].qty = -1
		credit_note.items[0].rate = 250
		credit_note.insert()
		credit_note.submit()
		html = self._html()
		self.assertIn("Avoir", html)
		self.assertIn(credit_note.name, html)
		self.assertIn(self._money(750), html)

	def test_opening_balance_and_period_without_entry(self):
		self._invoice(1000)
		tomorrow = add_days(self.today, 1)
		html = self._html(from_date=tomorrow, to_date=tomorrow)
		self.assertIn("Solde au début de la période", html)
		self.assertIn("Solde à la fin de la période", html)
		self.assertIn(self._money(1000), html)
		self.assertNotIn(">Facture<", html.replace(" ", "").replace("\n", "").replace("\t", ""))

	def test_client_with_a_balance_in_its_favour(self):
		self._pay(self._invoice(100), 150)
		html = self._html()
		self.assertIn(self._money(-50), html)
		self.assertIn("un solde négatif est un montant en votre faveur", html)

	def test_names_are_escaped(self):
		frappe.db.set_value("Customer", self.customer, "customer_name", "<b>Client</b> & Cie")
		self._invoice(100)
		html = self._html()
		self.assertIn("&lt;b&gt;Client&lt;/b&gt; &amp; Cie", html)
		self.assertNotIn("<b>Client</b>", html)

	def test_print_format_can_be_chosen_on_a_statement_batch(self):
		print_format = frappe.get_doc("Print Format", customer_statement.PRINT_FORMAT)
		self.assertEqual(print_format.print_format_for, "Report")
		self.assertEqual(print_format.report, "General Ledger")
		self.assertEqual(print_format.print_format_type, "Jinja")
		self.assertIn("tic-releve", print_format.html)
		doc = customer_statement._statement_doc(self.customer, self.company, self.today, self.today)
		doc.validate()  # ERPNext accepts the print format for this report

	def test_dates(self):
		start, end = customer_statement._dates(None, "2026-11-28")
		self.assertEqual((str(start), str(end)), ("2026-01-01", "2026-11-28"))
		self.assertRaises(frappe.ValidationError, customer_statement._dates, "2026-12-01", "2026-11-28")

	def test_permissions(self):
		self._invoice(100)
		outsider = make_user("rl-site@example.com", "Website Manager", case=self)
		with as_user(outsider):
			self.assertRaises(frappe.PermissionError, customer_statement._check_permission, self.customer)
		role = "Sales User"
		seller = make_user("rl-commercial@example.com", role, case=self)
		with as_user(seller):
			customer_statement._check_permission(self.customer)
			with self.change_settings(
				"Trade Import Settings", {"limiter_commerciaux": 1, "role_commercial_limite": role}
			):
				# not on the client's sales team: not their client
				self.assertRaises(frappe.PermissionError, customer_statement._check_permission, self.customer)
