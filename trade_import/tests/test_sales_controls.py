"""Sales controls of Trade Import Settings (section Ventes): approval under the reference price, and
salespeople limited to their own customers."""

import json
from unittest.mock import patch

import frappe
from erpnext.selling.doctype.quotation.quotation import _make_customer, make_sales_order
from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice
from frappe.tests import IntegrationTestCase
from frappe.utils import add_years, flt, nowdate

from trade_import import sales_controls
from trade_import.tests.utils import _ensure_test_master_data, as_user, clear_request_cache, make_user

SETTINGS = "Trade Import Settings"
APPROVER_ROLE = "_Test SC Approbateur Vente"
LIMITED_ROLE = "_Test SC Commercial Limite"
SALESPERSON = "_test_sc_salesperson@example.com"
LIMITED_SALESPERSON = "_test_sc_limited_salesperson@example.com"
APPROVER = "_test_sc_approver@example.com"
OTHER_SALESPERSON = "_test_sc_other_salesperson@example.com"
NO_SALES_PERSON = "_test_sc_no_sales_person@example.com"
MANAGER = "_test_sc_system_manager@example.com"
SELLING_ROLES = ("Sales User", "Accounts User", "Stock User")
LIST_RATE = 100
CHEAP_LIST = "_Test SC Liste Promo"
OTHER_CUSTOMER = "_Test SC Autre Client"


def _role(name: str) -> str:
	if not frappe.db.exists("Role", name):
		frappe.get_doc({"doctype": "Role", "role_name": name, "desk_access": 1}).insert(
			ignore_permissions=True
		)
	return name


class SalesControlsTestCase(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		# registered first so it runs last, also when setUp itself fails
		self.addCleanup(frappe.db.rollback)
		(
			self.company,
			self.currency,
			self.price_list,
			self.warehouse,
			self.item_code,
			self.customer,
		) = _ensure_test_master_data()
		self.addCleanup(frappe.clear_document_cache, SETTINGS, SETTINGS)
		self.addCleanup(clear_request_cache)
		clear_request_cache()
		_role(APPROVER_ROLE)
		_role(LIMITED_ROLE)
		self.set_price(self.price_list, LIST_RATE)
		# the customer's own list is the reference while liste_prix_reference is empty
		frappe.db.set_value("Customer", self.customer, "default_price_list", self.price_list)
		frappe.clear_document_cache("Customer", self.customer)
		self.addCleanup(frappe.clear_document_cache, "Customer", self.customer)

	def set_price(self, price_list, rate):
		frappe.db.delete("Item Price", {"item_code": self.item_code, "price_list": price_list})
		if rate is None:
			return
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": self.item_code,
				"price_list": price_list,
				"uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
				"price_list_rate": rate,
			}
		).insert(ignore_permissions=True)

	def settings(self, **values):
		base = {
			"enable_stock_comptable": 0,
			"require_delivery_note_before_invoice": 0,
			"role_vente_sous_prix_liste": None,
			"liste_prix_reference": None,
			"liste_prix_reference_ttc": 0,
			"autoriser_vente_sans_prix_reference": 0,
			"limiter_commerciaux": 0,
			"role_commercial_limite": None,
		}
		return self.change_settings(SETTINGS, {**base, **values})

	def selling_doc(self, doctype, rate=None, customer=None, ignore_pricing_rule=1, **fields):
		item = {"item_code": self.item_code, "qty": 1, "warehouse": self.warehouse}
		if rate is not None:
			item["rate"] = rate
		doc = {
			"doctype": doctype,
			"company": self.company,
			"currency": self.currency,
			"selling_price_list": self.price_list,
			"ignore_pricing_rule": ignore_pricing_rule,
			"items": [item],
		}
		if doctype == "Quotation":
			doc.update({"quotation_to": "Customer", "party_name": customer or self.customer})
		else:
			doc["customer"] = customer or self.customer
		if doctype == "Sales Order":
			doc.update({"transaction_date": nowdate(), "delivery_date": nowdate()})
		doc.update(fields)
		return frappe.get_doc(doc)

	def plain_customer(self, name):
		if not frappe.db.exists("Customer", name):
			frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Company"}).insert(
				ignore_permissions=True
			)
		return name


class TestBelowPriceList(SalesControlsTestCase):
	def setUp(self):
		super().setUp()
		self.salesperson = make_user(SALESPERSON, *SELLING_ROLES, case=self)
		self.approver = make_user(APPROVER, APPROVER_ROLE, *SELLING_ROLES, case=self)

	def draft(self, doctype, rate, user=None, **fields):
		with as_user(user or self.salesperson):
			return self.selling_doc(doctype, rate, **fields).insert()

	def submit_as(self, user, doc):
		with as_user(user):
			doc = frappe.get_doc(doc.doctype, doc.name)
			doc.submit()
		return doc

	def test_below_list_needs_the_role_and_the_draft_saves(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			for doctype in ("Quotation", "Sales Order", "Sales Invoice"):
				with self.subTest(doctype=doctype):
					doc = self.draft(doctype, 90)  # saving the draft is allowed
					self.assertEqual((doc.docstatus, flt(doc.items[0].rate)), (0, 90))
					with self.assertRaisesRegex(sales_controls.BelowPriceListError, APPROVER_ROLE) as error:
						self.submit_as(self.salesperson, doc)
					self.assertIn(self.item_code, str(error.exception))
					self.assertIn("Prix sous la référence", str(error.exception))
					self.assertEqual(self.submit_as(self.approver, doc).docstatus, 1)

	def test_list_price_and_one_unit_under_pass(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			for rate in (LIST_RATE, LIST_RATE - 0.01, LIST_RATE + 10):
				with self.subTest(rate=rate):
					self.assertEqual(
						self.submit_as(self.salesperson, self.draft("Sales Order", rate)).docstatus, 1
					)
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(self.salesperson, self.draft("Sales Order", LIST_RATE - 0.02))

	def test_off_while_the_role_is_empty(self):
		with self.settings():
			self.assertEqual(self.submit_as(self.salesperson, self.draft("Sales Order", 50)).docstatus, 1)

	def test_system_manager_is_not_exempt(self):
		manager = make_user(MANAGER, "System Manager", *SELLING_ROLES, case=self)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(manager, self.draft("Sales Order", 90, user=manager))

	def test_a_header_discount_needs_the_role(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", LIST_RATE, additional_discount_percentage=5)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, doc)
			doc = self.draft("Sales Order", LIST_RATE, apply_discount_on="Grand Total", discount_amount=5)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, doc)

	def pricing_rule(self, percentage=10):
		return frappe.get_doc(
			{
				"doctype": "Pricing Rule",
				"title": "_Test SC Promotion",
				"apply_on": "Item Code",
				"items": [{"item_code": self.item_code}],
				"selling": 1,
				"company": self.company,
				"currency": self.currency,
				"rate_or_discount": "Discount Percentage",
				"discount_percentage": percentage,
				"valid_from": nowdate(),
				"valid_upto": add_years(nowdate(), 1),
				"priority": 1,
			}
		).insert(ignore_permissions=True)

	def test_a_pricing_rule_is_an_approved_promotion(self):
		rule = self.pricing_rule()
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", None, ignore_pricing_rule=0)
			self.assertEqual(flt(doc.items[0].rate), 90)
			self.assertIn(rule.name, doc.items[0].pricing_rules)
			self.assertEqual(self.submit_as(self.salesperson, doc).docstatus, 1)

	def test_a_rate_lowered_under_the_pricing_rule_is_checked(self):
		rule = self.pricing_rule()
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE), as_user(self.salesperson):
			# ERPNext re-applies the rule when the document is saved: build the rows as a client
			# could send them, with the rule's name and a lower rate
			for rate, refused in ((90, False), (89.99, False), (85, True)):
				with self.subTest(rate=rate):
					doc = self.in_memory("Sales Order", rate=rate, ignore_pricing_rule=0)
					doc.items[0].pricing_rules = frappe.as_json([rule.name])
					if refused:
						with self.assertRaisesRegex(sales_controls.BelowPriceListError, "90"):
							sales_controls.check_price_list_approval(doc)
					else:
						sales_controls.check_price_list_approval(doc)
			# the rule's name on a document that ignores pricing rules proves nothing
			doc = self.in_memory("Sales Order", rate=90, ignore_pricing_rule=1)
			doc.items[0].pricing_rules = frappe.as_json([rule.name])
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "100"):
				sales_controls.check_price_list_approval(doc)
			# a rule that no longer applies gives no floor: the list price is the reference
			frappe.db.set_value("Pricing Rule", rule.name, "disable", 1)
			doc = self.in_memory("Sales Order", rate=90, ignore_pricing_rule=0)
			doc.items[0].pricing_rules = frappe.as_json([rule.name])
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "100"):
				sales_controls.check_price_list_approval(doc)

	def second_item(self):
		"""Another stock item at the list price (a document may not hold the same item twice)."""
		code = "_Test SC Autre Article"
		if not frappe.db.exists("Item", code):
			item = frappe.copy_doc(frappe.get_doc("Item", self.item_code))
			item.item_code = item.item_name = code
			item.uoms = []
			item.insert(ignore_permissions=True)
		frappe.db.delete("Item Price", {"item_code": code, "price_list": self.price_list})
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": code,
				"price_list": self.price_list,
				"uom": frappe.db.get_value("Item", code, "stock_uom"),
				"price_list_rate": LIST_RATE,
			}
		).insert(ignore_permissions=True)
		return code

	def test_a_forged_pricing_rule_name_is_ignored(self):
		other_item = frappe.get_doc("Item", self.second_item())
		rule = frappe.get_doc(
			{
				"doctype": "Pricing Rule",
				"title": "_Test SC Promotion Autre Article",
				"apply_on": "Item Code",
				"items": [{"item_code": other_item.item_code}],
				"selling": 1,
				"company": self.company,
				"currency": self.currency,
				"rate_or_discount": "Discount Percentage",
				"discount_percentage": 50,
				"valid_from": nowdate(),
				"priority": 1,
			}
		).insert(ignore_permissions=True)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE), as_user(self.salesperson):
			doc = self.in_memory("Sales Order", rate=50, ignore_pricing_rule=0)
			doc.items[0].pricing_rules = frappe.as_json([rule.name])
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "100"):
				sales_controls.check_price_list_approval(doc)

	def exchange_rate(self, from_currency, to_currency, rate):
		frappe.get_doc(
			{
				"doctype": "Currency Exchange",
				"date": nowdate(),
				"from_currency": from_currency,
				"to_currency": to_currency,
				"exchange_rate": rate,
				"for_selling": 1,
				"for_buying": 1,
			}
		).insert(ignore_permissions=True)

	def foreign_currency(self):
		return "EUR" if self.currency != "EUR" else "USD"

	def test_a_foreign_currency_uses_the_system_rate_not_the_documents(self):
		foreign = self.foreign_currency()
		self.exchange_rate(self.currency, foreign, 0.1)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE), as_user(self.salesperson):
			# list 100 at 0.1 is 10 in the document's currency, whatever rate the user typed
			for conversion_rate, rate, refused in ((20, 6, True), (20, 10, False), (10, 9, True)):
				with self.subTest(conversion_rate=conversion_rate, rate=rate):
					doc = self.in_memory("Sales Order", rate=rate, currency=foreign)
					doc.conversion_rate = doc.plc_conversion_rate = conversion_rate
					if refused:
						with self.assertRaises(sales_controls.BelowPriceListError):
							sales_controls.check_price_list_approval(doc)
					else:
						sales_controls.check_price_list_approval(doc)

	def test_no_exchange_rate_refuses(self):
		with (
			self.settings(role_vente_sous_prix_liste=APPROVER_ROLE),
			as_user(self.salesperson),
			patch.object(sales_controls, "get_exchange_rate", return_value=0),
		):
			doc = self.in_memory("Sales Order", rate=LIST_RATE, currency=self.foreign_currency())
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Aucun taux de change"):
				sales_controls.check_price_list_approval(doc)
		# a failing provider is logged, then refused the same way
		with (
			self.settings(role_vente_sous_prix_liste=APPROVER_ROLE),
			as_user(self.salesperson),
			patch.object(sales_controls, "get_exchange_rate", side_effect=ConnectionError("provider down")),
			patch.object(frappe, "log_error") as log_error,
		):
			doc = self.in_memory("Sales Order", rate=LIST_RATE, currency=self.foreign_currency())
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Aucun taux de change"):
				sales_controls.check_price_list_approval(doc)
		log_error.assert_called_once()

	def with_tax(self, doc, rate, included):
		doc.append(
			"taxes",
			{
				"charge_type": "On Net Total",
				"account_head": "_Test SC TVA",
				"description": "TVA",
				"rate": rate,
				"included_in_print_rate": included,
			},
		)
		return doc

	def test_ht_and_ttc_are_compared_alike(self):
		cases = (
			# list HT 100, rate TTC with 20 % included: 110 TTC is 91.67 HT
			(0, 110, 1, True),
			(0, 120, 1, False),
			# list TTC 100: 110 TTC passes; 80 HT plus 20 % is 96 TTC
			(1, 110, 1, False),
			(1, 90, 0, False),
			(1, 80, 0, True),
		)
		for list_ttc, rate, included, refused in cases:
			with (
				self.subTest(list_ttc=list_ttc, rate=rate, included=included),
				self.settings(role_vente_sous_prix_liste=APPROVER_ROLE, liste_prix_reference_ttc=list_ttc),
				as_user(self.salesperson),
			):
				doc = self.with_tax(self.in_memory("Sales Order", rate=rate), 20, included)
				if refused:
					with self.assertRaises(sales_controls.BelowPriceListError):
						sales_controls.check_price_list_approval(doc)
				else:
					sales_controls.check_price_list_approval(doc)

	def test_a_credit_note_is_skipped(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			with as_user(self.salesperson):
				doc = self.selling_doc("Sales Invoice", 50, is_return=1)
				doc.items[0].qty = -1
				doc.insert()
			self.assertEqual(self.submit_as(self.salesperson, doc).docstatus, 1)

	def test_an_invoice_from_an_approved_order_at_the_same_rate_passes(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			order = self.submit_as(
				self.approver, self.draft("Sales Order", 90, additional_discount_percentage=5)
			)
			with as_user(self.salesperson):
				invoice = make_sales_invoice(order.name).insert()
			self.assertTrue(invoice.items[0].so_detail)
			self.assertEqual(self.submit_as(self.salesperson, invoice).docstatus, 1)

	def test_an_order_from_an_approved_quotation_at_the_same_rate_passes(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			quotation = self.submit_as(self.approver, self.draft("Quotation", 90))
			with as_user(self.salesperson):
				order = make_sales_order(quotation.name)
				order.delivery_date = nowdate()
				for item in order.items:
					item.delivery_date = nowdate()
					item.warehouse = self.warehouse
				order.insert()
			self.assertTrue(order.items[0].quotation_item)
			self.assertEqual(self.submit_as(self.salesperson, order).docstatus, 1)

	def test_an_invoice_from_an_approved_order_at_a_lower_rate_is_checked(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			order = self.submit_as(self.approver, self.draft("Sales Order", 90))
			with as_user(self.salesperson):
				invoice = make_sales_invoice(order.name)
				invoice.items[0].rate = 85
				invoice.insert()
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(self.salesperson, invoice)
			# a larger header discount than the order's is checked too
			with as_user(self.salesperson):
				invoice = make_sales_invoice(order.name)
				invoice.additional_discount_percentage = 8
				invoice.insert()
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, invoice)

	def test_a_header_discount_is_shared_out_and_applied_alike(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			order = self.draft("Sales Order", LIST_RATE, apply_discount_on="Grand Total", discount_amount=10)
			order.items[0].qty = 2
			order.save()
			order = self.submit_as(self.approver, order)

			def invoice(**fields):
				with as_user(self.salesperson):
					doc = make_sales_invoice(order.name)
					doc.items[0].qty = 1
					doc.additional_discount_percentage = 0
					doc.update(fields)
					return doc.insert()

			# the same amount on the net total is another discount
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, invoice(apply_discount_on="Net Total", discount_amount=5))
			# the first half takes the whole discount: nothing is left for the second
			first = invoice(discount_amount=10)
			self.assertEqual(flt(first.discount_amount), 10)
			self.assertEqual(self.submit_as(self.salesperson, first).docstatus, 1)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, invoice(discount_amount=5))

	def test_an_approved_order_does_not_approve_another_customers_invoice(self):
		other = self.plain_customer(OTHER_CUSTOMER)
		frappe.db.set_value("Customer", other, "default_price_list", self.price_list)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			order = self.submit_as(self.approver, self.draft("Sales Order", 90))
			# ERPNext refuses another customer on a row that names the order; a row that keeps
			# only the order row's link must not carry its approval either
			with as_user(self.salesperson):
				invoice = self.selling_doc("Sales Invoice", 90, customer=other)
				invoice.items[0].so_detail = order.items[0].name
				invoice.insert()
			self.assertEqual(invoice.items[0].so_detail, order.items[0].name)
			self.assertEqual(flt(invoice.items[0].rate), 90)
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(self.salesperson, invoice)

	def cheap_list(self):
		if not frappe.db.exists("Price List", CHEAP_LIST):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": CHEAP_LIST,
					"enabled": 1,
					"selling": 1,
					"currency": self.currency,
				}
			).insert(ignore_permissions=True)
		self.set_price(CHEAP_LIST, 80)
		return CHEAP_LIST

	def test_a_cheaper_list_than_the_customers_needs_the_role(self):
		cheap = self.cheap_list()
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", None, selling_price_list=cheap)
			self.assertEqual(flt(doc.items[0].rate), 80)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "100"):
				self.submit_as(self.salesperson, doc)

	def test_the_reference_list_wins_over_the_documents(self):
		cheap = self.cheap_list()
		frappe.db.set_value("Customer", self.customer, "default_price_list", cheap)
		frappe.clear_document_cache("Customer", self.customer)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE, liste_prix_reference=self.price_list):
			doc = self.draft("Sales Order", None, selling_price_list=cheap)
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(self.salesperson, doc)
		# with the customer's cheaper list as reference, its price passes
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			self.assertEqual(
				self.submit_as(
					self.salesperson, self.draft("Sales Order", None, selling_price_list=cheap)
				).docstatus,
				1,
			)

	def test_a_price_list_rate_sent_by_the_client_proves_nothing(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", 60)
			frappe.db.set_value("Sales Order Item", doc.items[0].name, "price_list_rate", 60)
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(self.salesperson, doc)

	def test_an_item_without_a_price_needs_the_role(self):
		self.set_price(self.price_list, None)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", 50)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "aucun prix"):
				self.submit_as(self.salesperson, doc)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE, autoriser_vente_sans_prix_reference=1):
			self.assertEqual(self.submit_as(self.salesperson, self.draft("Sales Order", 50)).docstatus, 1)

	def update_items(self, user, doc, rate=None, new_row_rate=None, drop_last=False, **changes):
		rows = [
			{
				"docname": row.name,
				"item_code": row.item_code,
				"qty": row.qty,
				"rate": row.rate if rate is None else rate,
				"uom": row.uom,
				"conversion_factor": row.conversion_factor,
				"description": row.description,
				"delivery_date": row.get("delivery_date"),
				**changes,
			}
			for row in doc.items
		]
		if drop_last:
			rows.pop()
		if new_row_rate is not None:
			rows.append(
				{
					"item_code": self.item_code,
					"qty": 1,
					"rate": new_row_rate,
					"uom": doc.items[0].uom,
					"conversion_factor": 1,
					"delivery_date": nowdate(),
					"warehouse": self.warehouse,
				}
			)
		# a refused call rolls back with its request: do the same here
		frappe.db.savepoint("sc_update_items")
		try:
			with as_user(user):
				sales_controls.update_child_qty_rate(doc.doctype, json.dumps(rows, default=str), doc.name)
		except Exception:
			frappe.db.rollback(save_point="sc_update_items")
			raise
		return frappe.get_doc(doc.doctype, doc.name)

	def other_uom(self):
		stock_uom = frappe.db.get_value("Item", self.item_code, "stock_uom")
		uom = "_Test SC Carton"
		if not frappe.db.exists("UOM", uom):
			frappe.get_doc({"doctype": "UOM", "uom_name": uom, "enabled": 1}).insert(ignore_permissions=True)
		self.assertNotEqual(uom, stock_uom)
		item = frappe.get_doc("Item", self.item_code)
		if not any(row.uom == uom for row in item.uoms):
			item.append("uoms", {"uom": uom, "conversion_factor": 24})
			item.save(ignore_permissions=True)
		return uom

	def test_update_items_rechecks_a_uom_change_and_any_decrease(self):
		uom = self.other_uom()
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.submit_as(self.salesperson, self.draft("Sales Order", LIST_RATE))
			# the same rate for a carton of 24: the reference is 24 times the unit price
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "400"):
				self.update_items(self.salesperson, doc, uom=uom, conversion_factor=24)
			# one cent under the reference passes once; the next cent is checked against the
			# reference again, not against the previous rate
			doc = self.update_items(self.salesperson, doc, rate=LIST_RATE - 0.01)
			self.assertEqual(flt(doc.items[0].rate), LIST_RATE - 0.01)
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.update_items(self.salesperson, doc, rate=LIST_RATE - 0.02)

	def test_update_items_cannot_spread_a_fixed_discount_thinner(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			order = self.draft("Sales Order", LIST_RATE, apply_discount_on="Grand Total", discount_amount=40)
			order.items[0].qty = 2
			order.append(
				"items",
				{"item_code": self.second_item(), "qty": 1, "rate": LIST_RATE, "warehouse": self.warehouse},
			)
			order.save()
			order = self.submit_as(self.approver, order)
			# 40 off 300; the same 40 on fewer goods is a larger discount
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "moins d'articles"):
				self.update_items(self.salesperson, order, drop_last=True)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "moins d'articles"):
				self.update_items(self.salesperson, order, qty=1)
			# raising a quantity spreads it wider: allowed
			self.assertEqual(flt(self.update_items(self.salesperson, order, qty=3).items[0].qty), 3)
			# a percentage scales with the goods: deleting a row keeps the same share
			percent = self.draft("Sales Order", LIST_RATE, additional_discount_percentage=5)
			percent.append(
				"items",
				{"item_code": self.second_item(), "qty": 1, "rate": LIST_RATE, "warehouse": self.warehouse},
			)
			percent.save()
			percent = self.submit_as(self.approver, percent)
			self.assertEqual(len(self.update_items(self.salesperson, percent, drop_last=True).items), 1)

	def test_update_items_rechecks_a_raised_quantity_and_rows_under_a_header_discount(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.submit_as(self.approver, self.draft("Sales Order", 90))
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.update_items(self.salesperson, doc, qty=2)
			self.assertEqual(flt(self.update_items(self.approver, doc, qty=2).items[0].qty), 2)
			discounted = self.submit_as(
				self.approver, self.draft("Sales Order", LIST_RATE, additional_discount_percentage=5)
			)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "remise globale"):
				self.update_items(self.salesperson, discounted, new_row_rate=LIST_RATE)

	def test_update_items_cannot_lower_a_submitted_rate_without_the_role(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			for doctype in ("Sales Order", "Quotation"):
				with self.subTest(doctype=doctype):
					doc = self.submit_as(self.salesperson, self.draft(doctype, LIST_RATE))
					with self.assertRaises(sales_controls.BelowPriceListError):
						self.update_items(self.salesperson, doc, rate=80)
					with self.assertRaises(sales_controls.BelowPriceListError):
						self.update_items(self.salesperson, doc, new_row_rate=70)
					# a higher rate, and the approver's lower one, go through
					self.assertEqual(
						flt(self.update_items(self.salesperson, doc, rate=110).items[0].rate), 110
					)
					self.assertEqual(flt(self.update_items(self.approver, doc, rate=80).items[0].rate), 80)

	def test_an_approved_rate_is_kept_by_update_items(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.submit_as(self.approver, self.draft("Sales Order", 90))
			# the salesperson changes something else: the approved row is not re-checked
			updated = self.update_items(self.salesperson, doc, new_row_rate=LIST_RATE)
			self.assertEqual(len(updated.items), 2)

	def in_memory(self, doctype, rate=50, ignore_pricing_rule=1, **fields):
		doc = self.selling_doc(doctype, rate, ignore_pricing_rule=ignore_pricing_rule, **fields)
		doc.conversion_rate = doc.plc_conversion_rate = 1
		doc.price_list_currency = self.currency
		item = doc.items[0]
		item.uom = item.stock_uom = frappe.db.get_value("Item", self.item_code, "stock_uom")
		item.conversion_factor = 1
		return doc

	def test_pos_invoices_are_checked_and_consolidated_invoices_skipped(self):
		self.assertIn(
			"trade_import.sales_controls.check_price_list_approval",
			frappe.get_hooks("doc_events")["POS Invoice"]["before_submit"],
		)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE), as_user(self.salesperson):
			with self.assertRaises(sales_controls.BelowPriceListError):
				sales_controls.check_price_list_approval(self.in_memory("POS Invoice", is_pos=1))
			sales_controls.check_price_list_approval(self.in_memory("Sales Invoice", is_consolidated=1))

	def test_a_quotation_to_a_lead(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "_Test SC Prospect"}).insert(
			ignore_permissions=True
		)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE, liste_prix_reference=self.price_list):
			quotation = self.draft("Quotation", 90, quotation_to="Lead", party_name=lead.name)
			with self.assertRaises(sales_controls.BelowPriceListError):
				self.submit_as(self.salesperson, quotation)
			quotation = self.submit_as(self.approver, quotation)
			# the order of the approved quotation, for the customer made from the lead, passes
			with as_user(self.salesperson):
				order = make_sales_order(quotation.name)
				order.delivery_date = nowdate()
				for item in order.items:
					item.delivery_date = nowdate()
					item.warehouse = self.warehouse
				order.insert()
			self.assertEqual(frappe.db.get_value("Customer", order.customer, "lead_name"), lead.name)
			self.assertEqual(self.submit_as(self.salesperson, order).docstatus, 1)


class TestSettings(SalesControlsTestCase):
	def test_automatic_roles_are_refused(self):
		for fieldname in ("role_vente_sous_prix_liste", "role_commercial_limite"):
			for role in ("All", "Guest", "Desk User", "Administrator"):
				with self.subTest(field=fieldname, role=role):
					settings = frappe.get_doc(SETTINGS)
					settings.set(fieldname, role)
					settings.limiter_commerciaux = 1
					settings.role_commercial_limite = settings.role_commercial_limite or LIMITED_ROLE
					with self.assertRaisesRegex(frappe.ValidationError, "automatiquement"):
						settings.save()

	def test_the_reference_list_must_be_a_selling_list(self):
		buying = "_Test SC Liste Achat"
		if not frappe.db.exists("Price List", buying):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": buying,
					"enabled": 1,
					"buying": 1,
					"selling": 0,
					"currency": self.currency,
				}
			).insert(ignore_permissions=True)
		settings = frappe.get_doc(SETTINGS)
		settings.liste_prix_reference = buying
		with self.assertRaisesRegex(frappe.ValidationError, "liste de vente"):
			settings.save()


class TestLimitedSalespeople(SalesControlsTestCase):
	def setUp(self):
		super().setUp()
		self.salesperson = make_user(LIMITED_SALESPERSON, LIMITED_ROLE, *SELLING_ROLES, case=self)
		self.other = make_user(OTHER_SALESPERSON, LIMITED_ROLE, *SELLING_ROLES, case=self)
		self.no_sales_person = make_user(NO_SALES_PERSON, LIMITED_ROLE, *SELLING_ROLES, case=self)
		self.manager = make_user(MANAGER, LIMITED_ROLE, "System Manager", *SELLING_ROLES, case=self)
		self.own_sales_person = self.sales_person(self.salesperson)
		self.own_customer = self.make_customer("_Test SC Client Commercial", self.own_sales_person)
		self.other_customer = self.make_customer("_Test SC Client Autre", self.sales_person(self.other))
		self.docs = {}
		for doctype in ("Quotation", "Sales Order", "Sales Invoice"):
			own = self.selling_doc(doctype, LIST_RATE, customer=self.own_customer).insert()
			other = self.selling_doc(doctype, LIST_RATE, customer=self.other_customer).insert()
			created = self.selling_doc(doctype, LIST_RATE, customer=self.other_customer).insert()
			frappe.db.set_value(doctype, created.name, "owner", self.salesperson)
			self.docs[doctype] = {"own": own.name, "other": other.name, "created": created.name}
		# bare rows are enough for a permission check; the rollback removes them
		for doctype in ("Delivery Note", "POS Invoice"):
			self.docs[doctype] = {
				key: self.bare_row(doctype, customer=customer, owner=owner)
				for key, customer, owner in self.cases()
			}
		self.docs["Payment Entry"] = {
			key: self.bare_row(
				"Payment Entry", party_type="Customer", party=customer, payment_type="Receive", owner=owner
			)
			for key, customer, owner in self.cases()
		}
		self.docs["Payment Entry"]["supplier"] = self.bare_row(
			"Payment Entry", party_type="Supplier", party="_Test SC Fournisseur", payment_type="Pay"
		)
		country = frappe.db.get_value("Company", self.company, "country")
		if not frappe.db.exists("Address Template", {"is_default": 1}):
			frappe.get_doc(
				{
					"doctype": "Address Template",
					"country": country,
					"is_default": 1,
					"template": "{{ address_line1 }}<br>{{ city }}",
				}
			).insert(ignore_permissions=True)
		for doctype in ("Contact", "Address"):
			self.docs[doctype] = {
				key: self.linked(doctype, key, customer, owner) for key, customer, owner in self.cases()
			}
			self.docs[doctype]["unlinked"] = self.linked(doctype, "unlinked", None, "Administrator")
		clear_request_cache()

	def cases(self):
		return (
			("own", self.own_customer, "Administrator"),
			("other", self.other_customer, "Administrator"),
			("created", self.other_customer, self.salesperson),
		)

	def bare_row(self, doctype, owner="Administrator", **fields):
		doc = frappe.get_doc({"doctype": doctype, "company": self.company, **fields})
		doc.set_new_name()
		doc.db_insert()
		frappe.db.set_value(doctype, doc.name, "owner", owner, update_modified=False)
		return doc.name

	def linked(self, doctype, key, customer, owner):
		links = [{"link_doctype": "Customer", "link_name": customer}] if customer else []
		if doctype == "Contact":
			doc = frappe.get_doc({"doctype": "Contact", "first_name": f"_Test SC {key}", "links": links})
		else:
			doc = frappe.get_doc(
				{
					"doctype": "Address",
					"address_title": f"_Test SC {key}",
					"address_type": "Billing",
					"address_line1": "1 rue de test",
					"city": "Test",
					"country": frappe.db.get_value("Company", self.company, "country"),
					"links": links,
				}
			)
		doc.insert(ignore_permissions=True)
		frappe.db.set_value(doctype, doc.name, "owner", owner)
		return doc.name

	def sales_person(self, user):
		gender = frappe.db.get_value("Gender", {}, "name") or (
			frappe.get_doc({"doctype": "Gender", "gender": "_Test SC"}).insert(ignore_permissions=True).name
		)
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": user.split("@")[0],
				"company": self.company,
				"gender": gender,
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"status": "Active",
				"user_id": user,
			}
		).insert(ignore_permissions=True)
		return (
			frappe.get_doc(
				{
					"doctype": "Sales Person",
					"sales_person_name": f"_Test SC {user}",
					"parent_sales_person": frappe.db.get_value("Sales Person", {"is_group": 1}, "name"),
					"employee": employee.name,
					"enabled": 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def make_customer(self, name, sales_person):
		if frappe.db.exists("Customer", name):
			frappe.delete_doc("Customer", name, force=True)
		return (
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": name,
					"customer_type": "Company",
					"sales_team": [{"sales_person": sales_person, "allocated_percentage": 100}],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def visible(self, user, doctype):
		names = (
			[self.own_customer, self.other_customer] if doctype == "Customer" else self.docs[doctype].values()
		)
		with as_user(user):
			return set(
				frappe.get_list(
					doctype, filters={"name": ("in", list(names))}, pluck="name", ignore_permissions=False
				)
			)

	def limited(self):
		return self.settings(limiter_commerciaux=1, role_commercial_limite=LIMITED_ROLE)

	def test_off_by_default_nothing_changes(self):
		with self.settings():
			self.assertEqual(
				self.visible(self.salesperson, "Customer"), {self.own_customer, self.other_customer}
			)
			for doctype in ("Quotation", "Sales Order", "Sales Invoice"):
				with self.subTest(doctype=doctype):
					self.assertEqual(
						self.visible(self.salesperson, doctype), set(self.docs[doctype].values())
					)
			self.assertEqual(sales_controls.customer_query_conditions(self.salesperson), "")
			self.assertTrue(
				frappe.has_permission(
					"Sales Order", "read", doc=self.docs["Sales Order"]["other"], user=self.salesperson
				)
			)

	def test_a_limited_salesperson_sees_their_customers_and_documents(self):
		with self.limited():
			self.assertEqual(self.visible(self.salesperson, "Customer"), {self.own_customer})
			self.assertEqual(self.visible(self.other, "Customer"), {self.other_customer})
			for doctype in ("Quotation", "Sales Order", "Sales Invoice"):
				names = self.docs[doctype]
				with self.subTest(doctype=doctype):
					self.assertEqual(
						self.visible(self.salesperson, doctype), {names["own"], names["created"]}
					)
					self.assertEqual(self.visible(self.other, doctype), {names["other"], names["created"]})

	def test_the_restriction_covers_deliveries_pos_payments_contacts_and_addresses(self):
		with self.limited():
			for doctype in ("Delivery Note", "POS Invoice", "Payment Entry", "Contact", "Address"):
				names = self.docs[doctype]
				expected = {names["own"], names["created"]} | {
					names[key] for key in ("supplier", "unlinked") if key in names
				}
				with self.subTest(doctype=doctype):
					self.assertEqual(self.visible(self.salesperson, doctype), expected)
					for key, name in names.items():
						self.assertEqual(
							sales_controls.has_permission(
								frappe.get_doc(doctype, name), "read", self.salesperson
							),
							name in expected,
							key,
						)

	def test_payment_entries_keep_the_supplier_rule(self):
		hooks = frappe.get_hooks("has_permission")["Payment Entry"]
		self.assertIn("trade_import.sales_controls.has_permission", hooks)
		self.assertIn("trade_import.cost_confidentiality.payment_entry_has_permission", hooks)
		conditions = frappe.get_hooks("permission_query_conditions")["Payment Entry"]
		self.assertIn("trade_import.sales_controls.payment_entry_query_conditions", conditions)
		self.assertIn("trade_import.cost_confidentiality.payment_entry_query_conditions", conditions)

	def test_has_permission_denies_another_customers_documents(self):
		with self.limited():
			user = self.salesperson
			self.assertTrue(frappe.has_permission("Customer", "read", doc=self.own_customer, user=user))
			self.assertFalse(frappe.has_permission("Customer", "read", doc=self.other_customer, user=user))
			for doctype in ("Quotation", "Sales Order", "Sales Invoice"):
				names = self.docs[doctype]
				with self.subTest(doctype=doctype):
					self.assertTrue(frappe.has_permission(doctype, "read", doc=names["own"], user=user))
					self.assertTrue(frappe.has_permission(doctype, "read", doc=names["created"], user=user))
					self.assertFalse(frappe.has_permission(doctype, "read", doc=names["other"], user=user))
			with as_user(user), self.assertRaises(frappe.PermissionError):
				frappe.get_doc("Sales Order", self.docs["Sales Order"]["other"]).check_permission("read")

	def test_a_user_without_sales_person_sees_only_what_they_created(self):
		with self.limited():
			self.assertEqual(self.visible(self.no_sales_person, "Customer"), set())
			order = self.docs["Sales Order"]["other"]
			frappe.db.set_value("Sales Order", order, "owner", self.no_sales_person)
			self.assertEqual(self.visible(self.no_sales_person, "Sales Order"), {order})

	def test_system_manager_and_users_without_the_role_are_not_limited(self):
		plain = make_user("_test_sc_plain_salesperson@example.com", *SELLING_ROLES, case=self)
		with self.limited():
			for user in (self.manager, plain):
				with self.subTest(user=user):
					self.assertEqual(self.visible(user, "Customer"), {self.own_customer, self.other_customer})
					self.assertEqual(
						self.visible(user, "Sales Order"), set(self.docs["Sales Order"].values())
					)

	def test_a_customer_created_by_a_limited_salesperson_stays_theirs(self):
		with self.limited():
			with as_user(self.salesperson):
				customer = frappe.get_doc(
					{
						"doctype": "Customer",
						"customer_name": "_Test SC Saisie Rapide",
						"customer_type": "Company",
					}
				).insert()
				self.assertEqual([row.sales_person for row in customer.sales_team], [self.own_sales_person])
				self.assertTrue(frappe.has_permission("Customer", "read", doc=customer.name))
			self.assertIn(customer.name, self.visible_customers(self.salesperson))
			# a customer with another salesperson's team is refused
			with as_user(self.salesperson), self.assertRaises(frappe.PermissionError):
				frappe.get_doc(
					{
						"doctype": "Customer",
						"customer_name": "_Test SC Pour Un Autre",
						"customer_type": "Company",
						"sales_team": [
							{"sales_person": self.sales_person_of(self.other), "allocated_percentage": 100}
						],
					}
				).insert()

	def visible_customers(self, user):
		with as_user(user):
			return set(frappe.get_list("Customer", pluck="name"))

	def sales_person_of(self, user):
		return frappe.db.get_value(
			"Sales Person", {"employee": frappe.db.get_value("Employee", {"user_id": user}, "name")}, "name"
		)

	def test_a_customer_made_from_a_leads_quotation_stays_theirs(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "_Test SC Piste"}).insert(
			ignore_permissions=True
		)
		with as_user(self.salesperson):
			quotation = self.selling_doc("Quotation", LIST_RATE, quotation_to="Lead", party_name=lead.name)
			quotation.insert()
			quotation.submit()
		with self.limited(), as_user(self.salesperson):
			# ERPNext creates it with permissions ignored when making the order
			customer = _make_customer(quotation.name, ignore_permissions=True)
			self.assertEqual([row.sales_person for row in customer.sales_team], [self.own_sales_person])
		self.assertIn(customer.name, self.visible_customers_limited())

	def visible_customers_limited(self):
		with self.limited():
			return self.visible_customers(self.salesperson)

	def test_sales_persons_are_read_once_per_request(self):
		with self.limited(), patch.object(frappe.db, "sql_list", wraps=frappe.db.sql_list) as sql_list:
			for doctype in ("Customer", "Sales Order", "Contact"):
				self.visible(self.salesperson, doctype)
		lookups = [call for call in sql_list.call_args_list if "tabSales Person" in call.args[0]]
		self.assertEqual(len(lookups), 1)
