from unittest.mock import patch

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
		customer_statement.sync_print_format_html()  # as after a migration
		self.today = nowdate()

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def _invoice(self, amount: float, **header):
		invoice = frappe.get_doc(
			{
				**header,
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

	def test_a_letter_head_that_names_the_document_titles_it_releve_de_compte(self):
		"""ERPNext's default letter head prints `{{ doc.doctype }}` and `{{ doc.name }}`, unescaped:
		the statement is titled in French with the client's name, escaped, not « Process Statement
		Of Accounts » and the client's ID."""
		# the new default is cached outside the database: cleared after tearDown's rollback
		self.addCleanup(frappe.clear_cache)
		frappe.db.set_value("Letter Head", {"is_default": 1}, "is_default", 0)
		frappe.get_doc(
			{
				"doctype": "Letter Head",
				"letter_head_name": "_Test LH Relevé",
				"is_default": 1,
				"content": '<div class="lh-title">{{ doc.doctype }} · {{ doc.name }}</div>',
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Customer", self.customer, "customer_name", "<b>Client</b> & Cie")
		self._invoice(100)
		html = self._html()
		self.assertIn(
			'<div class="lh-title">Relevé de compte · &lt;b&gt;Client&lt;/b&gt; &amp; Cie</div>', html
		)
		self.assertNotIn("&amp;amp;", html)
		self.assertNotIn("Process Statement Of Accounts", html)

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
		check = customer_statement._check_permission
		# a salesperson reads the client but not the General Ledger's entries
		seller = make_user("rl-commercial@example.com", "Sales User", case=self)
		with as_user(seller):
			self.assertRaises(frappe.PermissionError, check, self.customer, self.company)
		role = "Accounts User"
		accountant = make_user("rl-comptable@example.com", role, case=self)
		with as_user(accountant):
			check(self.customer, self.company)
			with self.change_settings(
				"Trade Import Settings", {"limiter_commerciaux": 1, "role_commercial_limite": role}
			):
				# limited to their own clients, and not on this client's sales team
				self.assertRaises(frappe.PermissionError, check, self.customer, self.company)

	def test_select_on_the_ledger_is_enough(self):
		"""A role that should print statements without opening the ledger gets select only on GL
		Entry: the statement is made, the ledger itself stays closed."""
		self._invoice(100)
		role = "_Test RL Relevé"
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
				ignore_permissions=True
			)
		# the ageing lists the Journal Entries with the user's permissions: select there too
		for doctype in ("GL Entry", "Journal Entry"):
			frappe.get_doc(
				{
					"doctype": "Custom DocPerm",
					"parent": doctype,
					"role": role,
					"permlevel": 0,
					"select": 1,
					"read": 0,
				}
			).insert(ignore_permissions=True)
			frappe.clear_cache(doctype=doctype)
			# after tearDown's rollback: the cached permissions go back to the standard ones
			self.addCleanup(frappe.clear_cache, doctype=doctype)
		# the statement reads the client's invoices, as a tenant's sales roles do
		frappe.get_doc(
			{"doctype": "Custom DocPerm", "parent": "Sales Invoice", "role": role, "permlevel": 0, "read": 1}
		).insert(ignore_permissions=True)
		frappe.clear_cache(doctype="Sales Invoice")
		self.addCleanup(frappe.clear_cache, doctype="Sales Invoice")
		user = make_user("rl-direction@example.com", "Sales User", role, case=self)
		role_rights = frappe.permissions.get_role_permissions(frappe.get_meta("GL Entry"), user=user)
		self.assertTrue(role_rights.get("select"))
		self.assertFalse(role_rights.get("read"))
		with as_user(user):
			customer_statement._check_permission(self.customer, self.company)
			self.assertTrue(
				customer_statement.get_statement_html(self.customer, self.company, None, nowdate())
			)

	def test_company_the_user_may_not_read_is_refused(self):
		self._invoice(100)
		accountant = make_user("rl-comptable@example.com", "Accounts User", case=self)
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name") or (
			frappe.get_doc(
				{
					"doctype": "Company",
					"company_name": "_Test RL Autre Société",
					"abbr": "TRLA",
					"default_currency": self.currency,
					"country": frappe.db.get_value("Company", self.company, "country"),
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		frappe.get_doc(
			{"doctype": "User Permission", "user": accountant, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=accountant)
		with as_user(accountant):
			self.assertRaises(
				frappe.PermissionError, customer_statement._check_permission, self.customer, self.company
			)

	def test_user_whose_permissions_hide_some_entries_is_refused(self):
		self._invoice(100)
		accountant = make_user("rl-comptable@example.com", "Accounts User", case=self)
		check = customer_statement._check_permission
		with as_user(accountant):
			# a restriction that hides nothing of this client lets the statement through
			with (
				patch.object(customer_statement, "has_gl_entry_restrictions", return_value=True),
				patch.object(customer_statement, "_hidden_entries", return_value=0),
			):
				check(self.customer, self.company)
			with (
				patch.object(customer_statement, "has_gl_entry_restrictions", return_value=True),
				patch.object(customer_statement, "_hidden_entries", return_value=2),
			):
				self.assertRaises(frappe.PermissionError, check, self.customer, self.company)
			# every entry of the client is visible to an accountant without restriction
			self.assertEqual(customer_statement._hidden_entries(self.customer, self.company), 0)

	def test_hidden_entries_with_real_user_permissions(self):
		"""No mock: a cost centre the accountant may not read hides the client's entry; a permission
		on their own company hides nothing."""
		# the client's ledger line carries the invoice's cost centre
		self._invoice(100, cost_center=frappe.db.get_value("Company", self.company, "cost_center"))
		accountant = make_user("rl-restreint@example.com", "Accounts User", case=self)
		parent = frappe.db.get_value("Cost Center", {"company": self.company, "is_group": 1}, "name")
		other = frappe.get_doc(
			{
				"doctype": "Cost Center",
				"cost_center_name": "_Test RL Autre centre",
				"company": self.company,
				"parent_cost_center": parent,
			}
		).insert(ignore_permissions=True)
		check = customer_statement._check_permission

		own_company = frappe.get_doc(
			{"doctype": "User Permission", "user": accountant, "allow": "Company", "for_value": self.company}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=accountant)
		with as_user(accountant):
			self.assertTrue(customer_statement.has_gl_entry_restrictions())
			self.assertEqual(customer_statement._hidden_entries(self.customer, self.company), 0)
			check(self.customer, self.company)

		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": accountant,
				"allow": "Cost Center",
				"for_value": other.name,
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=accountant)
		with as_user(accountant):
			self.assertGreater(customer_statement._hidden_entries(self.customer, self.company), 0)
			self.assertRaises(frappe.PermissionError, check, self.customer, self.company)
		self.assertTrue(own_company.name)

	def test_layout_file_is_copied_once(self):
		customer_statement.sync_print_format_html()
		with patch.object(frappe.db, "set_value") as set_value:
			customer_statement.sync_print_format_html()
		set_value.assert_not_called()
		print_format = frappe.get_doc("Print Format", customer_statement.PRINT_FORMAT)
		self.assertIn("@page", print_format.css)

	def test_download_as_an_accountant(self):
		invoice = self._invoice(100)
		accountant = make_user("rl-comptable@example.com", "Accounts User", case=self)
		rendered = {}

		def fake_pdf(print_format, html, options, output, pdf_generator):
			rendered.update(print_format=print_format, html=html, generator=pdf_generator)
			return b"%PDF-test"

		self.addCleanup(frappe.local.response.clear)
		with as_user(accountant), patch.object(customer_statement, "get_chrome_pdf", side_effect=fake_pdf):
			# the ledger is read with the user's own rights: no refusal for an accounting role
			customer_statement.download_statement(self.customer, self.company, self.today, self.today)
		self.assertEqual(frappe.local.response.filecontent, b"%PDF-test")
		self.assertEqual(frappe.local.response.type, "pdf")
		self.assertEqual(frappe.local.response.filename, f"releve-de-compte-test-rl-client-{self.today}.pdf")
		self.assertEqual(rendered["generator"], "chrome")
		self.assertIn(invoice.name, rendered["html"])

	def test_filename_has_nothing_a_header_cannot_carry(self):
		name = customer_statement.statement_filename("Café" + chr(10) + "Nord / Cie", "2026-12-19")
		self.assertEqual(name, "releve-de-compte-cafe-nord-cie-2026-12-19.pdf")

	def test_running_balance_when_the_batch_is_categorised_by_voucher(self):
		"""Chosen on a Process Statement Of Accounts categorised by voucher, the print format still
		shows one balance that runs from the opening to the closing one."""
		self._pay(self._invoice(1000), 400)
		self._invoice(200)
		html = customer_statement.get_statement_html(
			self.customer, self.company, self.today, self.today, categorize_by="Categorize by Voucher"
		)
		self.assertIn(self._money(800), html)  # closing: 1000 - 400 + 200
		self.assertEqual(html.count("Solde à la fin de la période"), 1)
		self.assertEqual(html.count("Total de la période"), 1)
