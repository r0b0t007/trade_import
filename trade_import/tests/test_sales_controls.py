"""Sales controls of Trade Import Settings (section Ventes): approval under the price list, and
salespeople limited to their own customers."""

import frappe
from erpnext.selling.doctype.quotation.quotation import make_sales_order
from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice
from frappe.tests import IntegrationTestCase
from frappe.utils import add_years, flt, nowdate

from trade_import import sales_controls
from trade_import.tests.test_stock_comptable import _ensure_test_master_data
from trade_import.tests.utils import as_user, make_user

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


def _role(name: str) -> str:
	if not frappe.db.exists("Role", name):
		frappe.get_doc({"doctype": "Role", "role_name": name, "desk_access": 1}).insert(
			ignore_permissions=True
		)
	return name


class SalesControlsTestCase(IntegrationTestCase):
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
		self.addCleanup(frappe.clear_document_cache, SETTINGS, SETTINGS)
		_role(APPROVER_ROLE)
		_role(LIMITED_ROLE)
		frappe.db.delete("Item Price", {"item_code": self.item_code, "price_list": self.price_list})
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": self.item_code,
				"price_list": self.price_list,
				"uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
				"price_list_rate": LIST_RATE,
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def settings(self, **values):
		base = {
			"enable_stock_comptable": 0,
			"require_delivery_note_before_invoice": 0,
			"role_vente_sous_prix_liste": None,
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
			**fields,
		}
		if doctype == "Quotation":
			doc.update({"quotation_to": "Customer", "party_name": customer or self.customer})
		else:
			doc["customer"] = customer or self.customer
		if doctype == "Sales Order":
			doc.update({"transaction_date": nowdate(), "delivery_date": nowdate()})
		return frappe.get_doc(doc)


class TestBelowPriceList(SalesControlsTestCase):
	def setUp(self):
		super().setUp()
		self.salesperson = make_user(SALESPERSON, *SELLING_ROLES, case=self)
		self.approver = make_user(APPROVER, APPROVER_ROLE, *SELLING_ROLES, case=self)

	def draft(self, doctype, rate, **fields):
		with as_user(self.salesperson):
			doc = self.selling_doc(doctype, rate, **fields).insert()
		self.assertEqual(flt(doc.items[0].price_list_rate), LIST_RATE)
		return doc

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
					self.assertIn("Prix sous la liste", str(error.exception))
					self.assertEqual(self.submit_as(self.approver, doc).docstatus, 1)

	def test_list_price_and_one_unit_under_pass(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			for rate in (LIST_RATE, LIST_RATE - 0.01, LIST_RATE + 10):
				with self.subTest(rate=rate):
					self.assertEqual(
						self.submit_as(self.salesperson, self.draft("Sales Order", rate)).docstatus, 1
					)

	def test_off_while_the_role_is_empty(self):
		with self.settings():
			self.assertEqual(self.submit_as(self.salesperson, self.draft("Sales Order", 50)).docstatus, 1)

	def test_a_header_discount_needs_the_role(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", LIST_RATE, additional_discount_percentage=5)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, doc)
			doc = self.draft("Sales Order", LIST_RATE, apply_discount_on="Grand Total", discount_amount=5)
			with self.assertRaisesRegex(sales_controls.BelowPriceListError, "Remise globale"):
				self.submit_as(self.salesperson, doc)

	def test_a_pricing_rule_is_an_approved_promotion(self):
		rule = frappe.get_doc(
			{
				"doctype": "Pricing Rule",
				"title": "_Test SC Promotion",
				"apply_on": "Item Code",
				"items": [{"item_code": self.item_code}],
				"selling": 1,
				"company": self.company,
				"currency": self.currency,
				"rate_or_discount": "Discount Percentage",
				"discount_percentage": 10,
				"valid_from": nowdate(),
				"valid_upto": add_years(nowdate(), 1),
				"priority": 1,
			}
		).insert(ignore_permissions=True)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.draft("Sales Order", None, ignore_pricing_rule=0)
			self.assertEqual(flt(doc.items[0].rate), 90)
			self.assertIn(rule.name, doc.items[0].pricing_rules)
			self.assertEqual(self.submit_as(self.salesperson, doc).docstatus, 1)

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


class TestLimitedSalespeople(SalesControlsTestCase):
	def setUp(self):
		super().setUp()
		self.salesperson = make_user(LIMITED_SALESPERSON, LIMITED_ROLE, *SELLING_ROLES, case=self)
		self.other = make_user(OTHER_SALESPERSON, LIMITED_ROLE, *SELLING_ROLES, case=self)
		self.no_sales_person = make_user(NO_SALES_PERSON, LIMITED_ROLE, *SELLING_ROLES, case=self)
		self.manager = make_user(MANAGER, LIMITED_ROLE, "System Manager", *SELLING_ROLES, case=self)
		self.own_customer = self.make_customer(
			"_Test SC Client Commercial", self.sales_person(self.salesperson)
		)
		self.other_customer = self.make_customer("_Test SC Client Autre", self.sales_person(self.other))
		self.docs = {}
		for doctype in ("Quotation", "Sales Order", "Sales Invoice"):
			own = self.selling_doc(doctype, LIST_RATE, customer=self.own_customer).insert()
			other = self.selling_doc(doctype, LIST_RATE, customer=self.other_customer).insert()
			created = self.selling_doc(doctype, LIST_RATE, customer=self.other_customer).insert()
			frappe.db.set_value(doctype, created.name, "owner", self.salesperson)
			self.docs[doctype] = {"own": own.name, "other": other.name, "created": created.name}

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
			return set(frappe.get_list(doctype, filters={"name": ("in", list(names))}, pluck="name"))

	def test_off_by_default_nothing_changes(self):
		with self.settings():
			self.assertEqual(
				self.visible(self.salesperson, "Customer"), {self.own_customer, self.other_customer}
			)
			for doctype, names in self.docs.items():
				with self.subTest(doctype=doctype):
					self.assertEqual(self.visible(self.salesperson, doctype), set(names.values()))
			self.assertEqual(sales_controls.customer_query_conditions(self.salesperson), "")
			self.assertTrue(
				frappe.has_permission(
					"Sales Order", "read", doc=self.docs["Sales Order"]["other"], user=self.salesperson
				)
			)

	def test_a_limited_salesperson_sees_their_customers_and_documents(self):
		with self.settings(limiter_commerciaux=1, role_commercial_limite=LIMITED_ROLE):
			self.assertEqual(self.visible(self.salesperson, "Customer"), {self.own_customer})
			self.assertEqual(self.visible(self.other, "Customer"), {self.other_customer})
			for doctype, names in self.docs.items():
				with self.subTest(doctype=doctype):
					self.assertEqual(
						self.visible(self.salesperson, doctype), {names["own"], names["created"]}
					)
					self.assertEqual(self.visible(self.other, doctype), {names["other"], names["created"]})

	def test_has_permission_denies_another_customers_documents(self):
		with self.settings(limiter_commerciaux=1, role_commercial_limite=LIMITED_ROLE):
			user = self.salesperson
			self.assertTrue(frappe.has_permission("Customer", "read", doc=self.own_customer, user=user))
			self.assertFalse(frappe.has_permission("Customer", "read", doc=self.other_customer, user=user))
			for doctype, names in self.docs.items():
				with self.subTest(doctype=doctype):
					self.assertTrue(frappe.has_permission(doctype, "read", doc=names["own"], user=user))
					self.assertTrue(frappe.has_permission(doctype, "read", doc=names["created"], user=user))
					self.assertFalse(frappe.has_permission(doctype, "read", doc=names["other"], user=user))
			with as_user(user), self.assertRaises(frappe.PermissionError):
				frappe.get_doc("Sales Order", self.docs["Sales Order"]["other"]).check_permission("read")

	def test_a_user_without_sales_person_sees_only_what_they_created(self):
		with self.settings(limiter_commerciaux=1, role_commercial_limite=LIMITED_ROLE):
			self.assertEqual(self.visible(self.no_sales_person, "Customer"), set())
			order = self.docs["Sales Order"]["other"]
			frappe.db.set_value("Sales Order", order, "owner", self.no_sales_person)
			self.assertEqual(self.visible(self.no_sales_person, "Sales Order"), {order})

	def test_system_manager_and_users_without_the_role_are_not_limited(self):
		plain = make_user("_test_sc_plain_salesperson@example.com", *SELLING_ROLES, case=self)
		with self.settings(limiter_commerciaux=1, role_commercial_limite=LIMITED_ROLE):
			for user in (self.manager, plain):
				with self.subTest(user=user):
					self.assertEqual(self.visible(user, "Customer"), {self.own_customer, self.other_customer})
					self.assertEqual(
						self.visible(user, "Sales Order"), set(self.docs["Sales Order"].values())
					)
