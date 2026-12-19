from unittest.mock import patch

import frappe
from erpnext.selling.doctype.customer.customer import get_customer_outstanding
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice, make_sales_return
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from trade_import import periodic_invoicing
from trade_import.tests.utils import _ensure_test_master_data, as_user, make_user

OTHER_CUSTOMER = "_Test PI Autre Client"


class TestPeriodicInvoicing(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		(
			self.company,
			self.currency,
			self.price_list,
			self.warehouse,
			self.item_code,
			self.customer,
		) = _ensure_test_master_data()
		frappe.db.set_value(
			"Customer",
			self.customer,
			{"mode_facturation": periodic_invoicing.PERIODIC, "periode_facturation": "Mensuelle"},
		)
		frappe.clear_document_cache("Customer", self.customer)
		self._receive_stock(100)

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache("Customer", self.customer)
		frappe.clear_messages()
		super().tearDown()

	def _receive_stock(self, qty: float):
		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"company": self.company,
				"posting_date": nowdate(),
				"items": [
					{"item_code": self.item_code, "t_warehouse": self.warehouse, "qty": qty, "basic_rate": 50}
				],
			}
		).insert()
		entry.submit()

	def _other_customer(self, mode=periodic_invoicing.PERIODIC) -> str:
		if not frappe.db.exists("Customer", OTHER_CUSTOMER):
			source = frappe.db.get_value(
				"Customer", self.customer, ["customer_group", "territory"], as_dict=True
			)
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": OTHER_CUSTOMER,
					"customer_type": "Company",
					"customer_group": source.customer_group,
					"territory": source.territory,
				}
			).insert(ignore_permissions=True)
		frappe.db.set_value(
			"Customer", OTHER_CUSTOMER, {"mode_facturation": mode, "periode_facturation": "Mensuelle"}
		)
		frappe.clear_document_cache("Customer", OTHER_CUSTOMER)
		return OTHER_CUSTOMER

	def _deliver(self, qty: float, rate: float = 100.0, customer: str | None = None, submit=True):
		note = frappe.get_doc(
			{
				"doctype": "Delivery Note",
				"company": self.company,
				"customer": customer or self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"posting_date": nowdate(),
				"items": [
					{"item_code": self.item_code, "qty": qty, "rate": rate, "warehouse": self.warehouse}
				],
			}
		).insert()
		if submit:
			note.submit()
		return note

	def _invoice(self, customer: str | None = None, to_date=None) -> dict:
		return periodic_invoicing.make_periodic_invoice(
			customer or self.customer, to_date=to_date, company=self.company
		)

	# --- one client -------------------------------------------------------------------------

	def test_one_draft_invoice_from_every_unbilled_delivery_note(self):
		first, second = self._deliver(4), self._deliver(6, rate=50)
		result = self._invoice()

		self.assertEqual(len(result.invoices), 1)
		self.assertEqual(result.delivery_notes, [first.name, second.name])
		invoice = frappe.get_doc("Sales Invoice", result.invoices[0])
		self.assertEqual(invoice.docstatus, 0)
		self.assertEqual(invoice.customer, self.customer)
		self.assertEqual([row.delivery_note for row in invoice.items], [first.name, second.name])
		self.assertEqual([flt(row.qty) for row in invoice.items], [4, 6])
		self.assertEqual(flt(invoice.net_total), 700)
		self.assertEqual(invoice.update_stock, 0)
		# the invoice names each delivery note
		self.assertIn(first.name, invoice.remarks)
		self.assertIn(second.name, invoice.remarks)

		invoice.submit()
		for note in (first, second):
			self.assertEqual(flt(frappe.db.get_value("Delivery Note", note.name, "per_billed")), 100)
		self.assertEqual(periodic_invoicing.get_unbilled_delivery_notes(self.customer, self.company), [])

	def test_only_delivery_notes_up_to_the_end_date(self):
		self._deliver(4)
		result = self._invoice(to_date=add_days(nowdate(), -1))
		self.assertEqual(result.invoices, [])
		self.assertEqual(result.delivery_notes, [])

	def test_nothing_to_invoice(self):
		self._deliver(4, submit=False)  # a draft delivery note is not invoiced
		result = self._invoice()
		self.assertEqual(result.invoices, [])
		self.assertEqual(result.skipped, [])

	def test_partly_invoiced_delivery_note_gives_what_is_left(self):
		note = self._deliver(10)
		partial = make_sales_invoice(note.name)
		partial.items[0].qty = 3
		partial.flags.periodic_invoicing = True
		partial.insert()
		partial.submit()

		result = self._invoice()
		invoice = frappe.get_doc("Sales Invoice", result.invoices[0])
		self.assertEqual(len(invoice.items), 1)
		self.assertEqual(flt(invoice.items[0].qty), 7)

	def test_returned_quantity_is_not_invoiced(self):
		kept, returned = self._deliver(5), self._deliver(4)
		back = make_sales_return(returned.name)
		back.items[0].qty = -4
		back.insert()
		back.submit()
		partly = self._deliver(6)
		back = make_sales_return(partly.name)
		back.items[0].qty = -2
		back.insert()
		back.submit()

		result = self._invoice()
		# the fully returned note has nothing left, and a return is never invoiced here
		self.assertEqual(result.delivery_notes, [kept.name, partly.name])
		invoice = frappe.get_doc("Sales Invoice", result.invoices[0])
		self.assertEqual([flt(row.qty) for row in invoice.items], [5, 4])
		self.assertFalse(invoice.is_return)

	def test_a_second_run_does_not_invoice_a_draft_again(self):
		note = self._deliver(4)
		first = self._invoice()
		later = self._deliver(2)

		second = self._invoice()
		self.assertEqual(second.skipped, [{"delivery_note": note.name, "sales_invoice": first.invoices[0]}])
		self.assertEqual(second.delivery_notes, [later.name])
		self.assertEqual(len(second.invoices), 1)
		self.assertNotEqual(second.invoices, first.invoices)

	def test_works_when_a_delivery_note_is_required_before_the_invoice(self):
		with self.change_settings(
			"Trade Import Settings", {"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1}
		):
			self._receive_stock(10)  # received with the setting on: it is in the stock comptable
			self._deliver(4)
			invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
			invoice.submit()
			self.assertEqual(invoice.docstatus, 1)

	# --- every periodic client ----------------------------------------------------------------

	def test_batch_invoices_periodic_clients_only(self):
		per_delivery = self._other_customer(mode="À la livraison")
		mine = self._deliver(4)
		self._deliver(3, customer=per_delivery)

		results = periodic_invoicing.run_periodic_invoices(company=self.company)
		ours = [result for result in results if result.customer in (self.customer, per_delivery)]
		self.assertEqual([result.customer for result in ours], [self.customer])
		self.assertEqual(ours[0].delivery_notes, [mine.name])
		self.assertEqual(len(ours[0].invoices), 1)

	def test_batch_one_invoice_per_client_and_period_filter(self):
		other = self._other_customer()
		frappe.db.set_value("Customer", self.customer, "periode_facturation", "Mensuelle")
		frappe.db.set_value("Customer", other, "periode_facturation", "Hebdomadaire")
		self._deliver(4)
		self._deliver(3, customer=other)

		weekly = periodic_invoicing.run_periodic_invoices(company=self.company, periode="Hebdomadaire")
		self.assertEqual([r.customer for r in weekly if r.customer in (self.customer, other)], [other])
		everyone = periodic_invoicing.run_periodic_invoices(company=self.company)
		by_customer = {r.customer: r for r in everyone}
		self.assertEqual(len(by_customer[self.customer].invoices), 1)
		# the weekly client's note is on the draft of the first run
		self.assertEqual(by_customer[other].invoices, [])
		self.assertEqual(len(by_customer[other].skipped), 1)

	def test_batch_reports_a_refused_client_and_invoices_the_others(self):
		other = self._other_customer()
		self._deliver(4)
		refused = self._deliver(3, customer=other)
		real = periodic_invoicing._make_invoice

		def refuse_one(delivery_notes, posting_date):
			name = real(delivery_notes, posting_date)  # the draft is inserted, then refused
			if delivery_notes[0].name == refused.name:
				frappe.throw("Facture <b>refusée</b>")
			return name

		frappe.clear_messages()
		with patch.object(periodic_invoicing, "_make_invoice", side_effect=refuse_one):
			results = periodic_invoicing.run_periodic_invoices(company=self.company)
		by_customer = {r.customer: r for r in results}
		self.assertEqual(by_customer[other].error, "Facture refusée")
		self.assertEqual(by_customer[other].invoices, [])
		self.assertEqual(len(by_customer[self.customer].invoices), 1)
		# the refused client's draft is rolled back, its message is not left for the user
		self.assertFalse(frappe.db.exists("Sales Invoice Item", {"delivery_note": refused.name}))
		self.assertEqual(frappe.message_log, [])

	def test_batch_reports_a_client_the_user_may_not_invoice(self):
		other = self._other_customer()
		self._deliver(4)
		self._deliver(3, customer=other)
		real = periodic_invoicing._invoice_customer

		def deny_one(customer, *args):
			if customer == other:
				raise frappe.PermissionError("Non autorisé")
			return real(customer, *args)

		with patch.object(periodic_invoicing, "_invoice_customer", side_effect=deny_one):
			results = periodic_invoicing.run_periodic_invoices(company=self.company)
		by_customer = {r.customer: r for r in results}
		self.assertEqual(by_customer[other].error, "Non autorisé")
		self.assertEqual(len(by_customer[self.customer].invoices), 1)

	# --- what may share an invoice --------------------------------------------------------------

	def _tax_account(self) -> str:
		return frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Tax", "is_group": 0}, "name"
		) or frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Liability", "is_group": 0}, "name"
		)

	def _deliver_with(self, qty: float, taxes=None, **header):
		note = frappe.get_doc(
			{
				"doctype": "Delivery Note",
				"company": self.company,
				"customer": self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"posting_date": nowdate(),
				"items": [
					{"item_code": self.item_code, "qty": qty, "rate": 100, "warehouse": self.warehouse}
				],
				"taxes": taxes or [],
				**header,
			}
		).insert()
		note.submit()
		return note

	def _vat(self, rate: float = 20) -> dict:
		return {
			"charge_type": "On Net Total",
			"account_head": self._tax_account(),
			"description": "TVA",
			"rate": rate,
		}

	def test_same_percentage_taxes_are_computed_on_every_row(self):
		self._deliver_with(4, taxes=[self._vat()])
		self._deliver_with(6, taxes=[self._vat()])
		result = self._invoice()
		self.assertEqual(len(result.invoices), 1)
		invoice = frappe.get_doc("Sales Invoice", result.invoices[0])
		self.assertEqual(flt(invoice.net_total), 1000)
		self.assertEqual(len(invoice.taxes), 1)
		self.assertEqual(flt(invoice.total_taxes_and_charges), 200)
		self.assertEqual(flt(invoice.grand_total), 1200)

	def test_different_tax_rows_do_not_share_an_invoice(self):
		taxed = self._deliver_with(4, taxes=[self._vat()])
		exempt = self._deliver_with(6)
		result = self._invoice()
		self.assertEqual(len(result.invoices), 2)
		totals = {}
		for name in result.invoices:
			invoice = frappe.get_doc("Sales Invoice", name)
			totals[invoice.items[0].delivery_note] = flt(invoice.grand_total)
		self.assertEqual(totals, {taxed.name: 480, exempt.name: 600})

	def _transport(self, amount: float = 50) -> dict:
		return {
			"charge_type": "Actual",
			# not the VAT account: two tax rows on one account are not told apart
			"account_head": frappe.db.get_value(
				"Account", {"company": self.company, "root_type": "Income", "is_group": 0}, "name"
			),
			"description": "Transport",
			"tax_amount": amount,
		}

	def test_fixed_charges_are_added_up_on_one_invoice(self):
		self._deliver_with(4, taxes=[self._transport(50)])
		self._deliver_with(6, taxes=[self._transport(30)])
		self._deliver_with(1, taxes=[self._transport(50)])
		result = self._invoice()
		self.assertEqual(len(result.invoices), 1)
		invoice = frappe.get_doc("Sales Invoice", result.invoices[0])
		self.assertEqual(len(invoice.taxes), 1)
		self.assertEqual(flt(invoice.taxes[0].tax_amount), 130)  # each transport once
		self.assertEqual(flt(invoice.net_total), 1100)
		self.assertEqual(flt(invoice.grand_total), 1230)

	def test_fixed_charges_with_vat_on_the_goods(self):
		taxes = [self._vat(), self._transport(50)]
		self._deliver_with(4, taxes=taxes)
		self._deliver_with(6, taxes=taxes)
		invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
		# 1000 of goods, 20 % of VAT on them, two transports
		self.assertEqual(flt(invoice.grand_total), 1300)

	def test_fixed_charge_of_a_partly_invoiced_note_is_not_charged_twice(self):
		started = self._deliver_with(10, taxes=[self._transport(50)])
		partial = make_sales_invoice(started.name)
		partial.items[0].qty = 3
		partial.flags.periodic_invoicing = True
		partial.insert()
		partial.submit()
		self.assertEqual(flt(partial.grand_total), 350)  # its transport is on this first invoice
		self._deliver_with(6, taxes=[self._transport(50)])

		invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
		self.assertEqual(flt(invoice.net_total), 1300)  # 7 left of the first note, 6 of the second
		self.assertEqual(flt(invoice.taxes[0].tax_amount), 50)
		self.assertEqual(flt(invoice.grand_total), 1350)

	def test_header_discounts_are_not_spread_over_other_delivery_notes(self):
		discounted = self._deliver_with(4, additional_discount_percentage=10)
		plain = self._deliver_with(6)
		same = self._deliver_with(2, additional_discount_percentage=10)
		fixed = self._deliver_with(1, discount_amount=30, apply_discount_on="Grand Total")
		result = self._invoice()
		totals = {}
		for name in result.invoices:
			invoice = frappe.get_doc("Sales Invoice", name)
			totals[tuple(row.delivery_note for row in invoice.items)] = flt(invoice.grand_total)
		self.assertEqual(
			totals,
			{
				(discounted.name, same.name): 540,  # 600 less 10 %
				(plain.name,): 600,
				(fixed.name,): 70,
			},
		)

	def test_invoice_date_and_due_date(self):
		self._deliver(4)
		date = add_days(nowdate(), 2)
		result = periodic_invoicing.make_periodic_invoice(
			self.customer, company=self.company, posting_date=date
		)
		invoice = frappe.get_doc("Sales Invoice", result.invoices[0])
		self.assertEqual(str(invoice.posting_date), date)
		self.assertEqual(str(invoice.due_date), date)

	def test_invoice_date_before_a_delivery_note_is_refused(self):
		self._deliver(4)
		self.assertRaises(
			frappe.ValidationError,
			periodic_invoicing.make_periodic_invoice,
			self.customer,
			company=self.company,
			posting_date=add_days(nowdate(), -2),
		)

	def test_fixed_charge_already_invoiced_is_taken_off_the_invoice(self):
		started = self._deliver_with(10, taxes=[self._transport(50)])
		partial = make_sales_invoice(started.name)
		partial.items[0].qty = 3
		partial.flags.periodic_invoicing = True
		partial.insert()
		partial.submit()

		invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
		# the only note's transport is on its first invoice: no line at 0.00 here
		self.assertEqual(len(invoice.taxes), 0)
		self.assertEqual(flt(invoice.grand_total), 700)

	def test_fixed_charge_is_charged_when_the_first_invoice_was_cancelled(self):
		started = self._deliver_with(10, taxes=[self._transport(50)])
		partial = make_sales_invoice(started.name)
		partial.items[0].qty = 3
		partial.flags.periodic_invoicing = True
		partial.insert()
		partial.submit()
		partial.cancel()

		invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
		self.assertEqual(flt(invoice.taxes[0].tax_amount), 50)
		self.assertEqual(flt(invoice.grand_total), 1050)

	def test_fixed_charge_given_back_by_a_credit_note_is_charged_again(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import (
			make_sales_return as make_credit_note,
		)

		started = self._deliver_with(10, taxes=[self._transport(50)])
		partial = make_sales_invoice(started.name)
		partial.items[0].qty = 3
		partial.flags.periodic_invoicing = True
		partial.insert()
		partial.submit()
		credit_note = make_credit_note(partial.name)
		credit_note.insert()
		credit_note.submit()
		self.assertEqual(flt(credit_note.grand_total), -350)  # the goods and the transport

		invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
		self.assertEqual(flt(invoice.taxes[0].tax_amount), 50)

	def test_each_fixed_charge_is_followed_on_its_own(self):
		packaging = {**self._transport(20), "description": "Emballage"}
		packaging["account_head"] = frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Expense", "is_group": 0}, "name"
		)
		started = self._deliver_with(10, taxes=[self._transport(50), packaging])
		partial = make_sales_invoice(started.name)
		partial.items[0].qty = 3
		partial.taxes[0].tax_amount = 0  # the first invoice took the packaging, not the transport
		partial.flags.periodic_invoicing = True
		partial.insert()
		partial.submit()
		self.assertEqual(flt(partial.grand_total), 320)

		invoice = frappe.get_doc("Sales Invoice", self._invoice().invoices[0])
		# the transport is still due; the packaging, invoiced, is off the invoice
		self.assertEqual(
			[(tax.idx, tax.description, flt(tax.tax_amount)) for tax in invoice.taxes],
			[(1, "Transport", 50)],
		)
		self.assertEqual(flt(invoice.grand_total), 750)

	def test_a_wait_or_a_refused_read_asks_to_try_again(self):
		self._deliver(4)
		for error in (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			with patch.object(periodic_invoicing, "_lock_customer", side_effect=error):
				with self.assertRaises(frappe.ValidationError) as refused:
					self._invoice()
			self.assertIn("Réessayez", str(refused.exception))
		# and in the batch it is one client's refusal, not the end of the job
		with patch.object(periodic_invoicing, "_lock_customer", side_effect=frappe.QueryDeadlockError):
			results = periodic_invoicing.run_periodic_invoices(company=self.company)
		ours = [result for result in results if result.customer == self.customer]
		self.assertIn("Réessayez", ours[0].error)

	def test_a_batch_that_breaks_tells_who_started_it(self):
		self._deliver(4)
		with patch.object(periodic_invoicing, "_invoice_customer", side_effect=RuntimeError("panne")):
			self.assertRaises(
				RuntimeError,
				periodic_invoicing.run_periodic_invoices,
				company=self.company,
				notify="Administrator",
			)
		notification = frappe.get_last_doc("Notification Log", {"for_user": "Administrator"})
		self.assertEqual(notification.subject, "Facturation périodique interrompue")

	def test_delivery_notes_of_different_projects_or_shipping_rules_do_not_share_an_invoice(self):
		rows = [
			frappe._dict(name="A", currency="MAD", conversion_rate=1, project="P1"),
			frappe._dict(name="B", currency="MAD", conversion_rate=1, project="P2"),
			frappe._dict(name="C", currency="MAD", conversion_rate=1, project="P1"),
			frappe._dict(name="D", currency="MAD", conversion_rate=1, project="P1", shipping_rule="R"),
		]
		keys = periodic_invoicing._group_keys(rows)
		self.assertEqual(keys["A"], keys["C"])
		self.assertEqual(len({keys["A"], keys["B"], keys["D"]}), 3)

	# --- the batch as a background job, the period ---------------------------------------------

	def test_batch_is_queued_once_per_company(self):
		with patch.object(frappe, "enqueue", return_value=object()) as enqueue:
			answer = periodic_invoicing.make_periodic_invoices(company=self.company, periode="Mensuelle")
		self.assertEqual(answer, {"queued": True})
		kwargs = enqueue.call_args.kwargs
		self.assertEqual(enqueue.call_args.args[0], "trade_import.periodic_invoicing.run_periodic_invoices")
		self.assertEqual(kwargs["queue"], "long")
		self.assertTrue(kwargs["deduplicate"])
		self.assertIn(self.company, kwargs["job_id"])
		self.assertEqual((kwargs["company"], kwargs["periode"]), (self.company, "Mensuelle"))
		self.assertEqual(kwargs["notify"], frappe.session.user)
		# a batch of the company already waiting or running: nothing is queued
		with patch.object(frappe, "enqueue", return_value=None):
			self.assertEqual(
				periodic_invoicing.make_periodic_invoices(company=self.company), {"queued": False}
			)

	def test_batch_sends_its_result_to_who_started_it(self):
		self._deliver(4)
		with patch.object(frappe, "publish_realtime") as publish:
			results = periodic_invoicing.run_periodic_invoices(company=self.company, notify="Administrator")
		ours = [call for call in publish.call_args_list if call.args[0] == periodic_invoicing.BATCH_EVENT]
		self.assertEqual(len(ours), 1)
		self.assertEqual(ours[0].args[1], {"results": results})
		self.assertEqual(ours[0].kwargs["user"], "Administrator")
		self.assertTrue(ours[0].kwargs["after_commit"])
		# and a notification, found later or without a realtime connection
		notification = frappe.get_last_doc("Notification Log", {"for_user": "Administrator"})
		self.assertEqual(notification.subject, "Facturation périodique terminée")
		self.assertIn("facture(s) en brouillon", notification.email_content)

	def test_a_periodic_client_needs_its_period(self):
		customer = frappe.get_doc("Customer", self.customer)
		customer.periode_facturation = None
		self.assertRaises(frappe.ValidationError, periodic_invoicing.validate_billing_mode, customer)
		customer.periode_facturation = "Hebdomadaire"
		periodic_invoicing.validate_billing_mode(customer)
		customer.mode_facturation = "À la livraison"
		customer.periode_facturation = None
		periodic_invoicing.validate_billing_mode(customer)
		# and the rule runs whenever a client is saved
		self.assertIn(
			"trade_import.periodic_invoicing.validate_billing_mode",
			frappe.get_hooks("doc_events")["Customer"]["validate"],
		)

	# --- warning on a hand-made invoice ---------------------------------------------------------

	def _warned(self) -> bool:
		return any("facturation périodique" in str(m.get("message", "")) for m in frappe.message_log)

	def test_warns_when_a_hand_made_invoice_leaves_delivery_notes_out(self):
		first, second = self._deliver(4), self._deliver(6)
		frappe.clear_messages()
		invoice = make_sales_invoice(first.name)
		invoice.insert()
		self.assertTrue(self._warned())
		self.assertIn(second.name, str(frappe.message_log[-1].get("message")))
		# a warning only: the invoice is saved and can be submitted
		invoice.submit()
		self.assertEqual(invoice.docstatus, 1)

	def test_no_warning_for_a_client_invoiced_at_delivery(self):
		frappe.db.set_value("Customer", self.customer, "mode_facturation", "À la livraison")
		frappe.clear_document_cache("Customer", self.customer)
		first = self._deliver(4)
		self._deliver(6)
		frappe.clear_messages()
		make_sales_invoice(first.name).insert()
		self.assertFalse(self._warned())

	def test_no_warning_when_nothing_else_is_left(self):
		only = self._deliver(4)
		frappe.clear_messages()
		make_sales_invoice(only.name).insert()
		self.assertFalse(self._warned())

	def test_no_warning_from_the_action(self):
		self._deliver(4)
		self._deliver(6)
		frappe.clear_messages()
		self._invoice()
		self.assertFalse(self._warned())

	# --- permissions --------------------------------------------------------------------------

	def test_needs_the_right_to_create_sales_invoices(self):
		self._deliver(4)
		reader = make_user("pi-lecteur@example.com", "Stock User", case=self)
		with as_user(reader):
			self.assertRaises(frappe.PermissionError, self._invoice)

	def test_a_limited_salesperson_only_invoices_their_clients(self):
		self._deliver(4)
		role = "Sales User"
		seller = make_user("pi-commercial@example.com", role, "Accounts User", case=self)
		with self.change_settings(
			"Trade Import Settings", {"limiter_commerciaux": 1, "role_commercial_limite": role}
		):
			with as_user(seller):
				self.assertRaises(frappe.PermissionError, self._invoice)
				self.assertEqual(periodic_invoicing.run_periodic_invoices(company=self.company), [])

	# --- credit limit (CHW-392) -----------------------------------------------------------------

	def test_credit_limit_counts_delivery_notes_not_invoiced_yet(self):
		"""ERPNext counts the delivery notes not invoiced yet in the client's outstanding, so a
		« Périodique » client cannot be delivered past its credit limit while waiting for the invoice."""
		customer = frappe.get_doc("Customer", self.customer)
		customer.append("credit_limits", {"company": self.company, "credit_limit": 500})
		customer.save(ignore_permissions=True)
		before = get_customer_outstanding(self.customer, self.company)

		self._deliver(4)  # 400, not invoiced
		self.assertEqual(flt(get_customer_outstanding(self.customer, self.company) - before), 400)

		over = self._deliver(2, submit=False)  # 200 more: 600 for a limit of 500
		with self.change_settings("Accounts Settings", {"credit_controller": ""}):
			self.assertRaises(frappe.ValidationError, over.submit)
