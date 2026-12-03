import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.permissions import add_permission
from frappe.tests import IntegrationTestCase

from trade_import import cost_confidentiality
from trade_import.tests.utils import as_user, make_user

COST_READER = "_test_cc_cost_reader@example.com"
NO_COST = "_test_cc_no_cost@example.com"
ROLE_COST_READER = "_Test CC Cost Reader"
ROLE_NO_COST = "_Test CC No Cost"
CARD = "Total Stock Value"  # standard ERPNext card: SUM of Bin.stock_value
TOUCHED_DOCTYPES = ("Bin", "Supplier", "Payment Entry")


class CostConfidentialityTestCase(IntegrationTestCase):
	"""Two throwaway roles: one reads Bin at permlevel 0 and 1 and reads Supplier, the other reads
	Bin at permlevel 0 only. Bin.stock_value is moved to permlevel 1, as a tenant does."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("test_cost_confidentiality")
		# the meta cache outlives the rollback: drop it once the custom permissions are gone
		for doctype in TOUCHED_DOCTYPES:
			self.addCleanup(frappe.clear_cache, doctype=doctype)

		for role in (ROLE_COST_READER, ROLE_NO_COST):
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
					ignore_permissions=True
				)
			add_permission("Bin", role, 0)
			add_permission("Payment Entry", role, 0)
		add_permission("Bin", ROLE_COST_READER, 1)
		add_permission("Supplier", ROLE_COST_READER, 0)
		make_property_setter("Bin", "stock_value", "permlevel", 1, "Int", validate_fields_for_doctype=False)
		frappe.clear_cache(doctype="Bin")

		self.cost_reader = make_user(COST_READER, ROLE_COST_READER, "Desk User", case=self)
		self.no_cost = make_user(NO_COST, ROLE_NO_COST, "Desk User", case=self)

	def tearDown(self):
		frappe.db.rollback(save_point="test_cost_confidentiality")
		super().tearDown()


class TestNumberCards(CostConfidentialityTestCase):
	def test_the_setup_moves_the_field_to_permlevel_1(self):
		self.assertEqual(frappe.get_meta("Bin").get_field("stock_value").permlevel, 1)
		self.assertFalse(frappe.has_permission("Supplier", "read", user=self.no_cost))

	def test_the_stock_value_card_is_hidden_from_a_user_without_the_cost_level(self):
		self.assertFalse(frappe.has_permission("Number Card", "read", doc=CARD, user=self.no_cost))
		with as_user(self.no_cost):
			self.assertEqual(frappe.get_list("Number Card", filters={"name": CARD}, pluck="name"), [])

	def test_the_stock_value_card_stays_visible_to_a_cost_reader(self):
		self.assertTrue(frappe.has_permission("Number Card", "read", doc=CARD, user=self.cost_reader))
		with as_user(self.cost_reader):
			self.assertEqual(frappe.get_list("Number Card", filters={"name": CARD}, pluck="name"), [CARD])

	def test_a_count_card_on_the_same_doctype_stays_visible(self):
		card = frappe._dict(type="Document Type", function="Count", document_type="Bin")
		self.assertTrue(cost_confidentiality.number_card_has_permission(card, "read", self.no_cost))

	def test_frappe_rules_still_apply(self):
		# our condition is added to Frappe's, never replaces it: a Count card our rule lets through
		# stays hidden when the user cannot read its DocType
		card = frappe.get_all(
			"Number Card",
			filters={
				"type": "Document Type",
				"function": "Count",
				"document_type": ("not in", TOUCHED_DOCTYPES),
			},
			pluck="name",
			limit=1,
		)
		if not card:
			self.skipTest("no standard Count card on this site")
		card = frappe.get_doc("Number Card", card[0])
		self.assertTrue(cost_confidentiality.number_card_has_permission(card, "read", self.no_cost))
		self.assertFalse(frappe.has_permission("Number Card", "read", doc=card, user=self.no_cost))
		with as_user(self.no_cost):
			self.assertEqual(frappe.get_list("Number Card", filters={"name": card.name}, pluck="name"), [])

	def test_the_card_result_cannot_be_fetched_without_the_cost_level(self):
		card = frappe.get_doc("Number Card", CARD).as_dict()
		with as_user(self.no_cost), self.assertRaises(frappe.PermissionError):
			cost_confidentiality.get_number_card_result(card, [])
		with as_user(self.no_cost), self.assertRaises(frappe.PermissionError):
			cost_confidentiality.get_number_card_percentage_difference(card, [], 0)
		with as_user(self.cost_reader):
			self.assertIsInstance(cost_confidentiality.get_number_card_result(card, []), float)

	def test_a_crafted_card_on_an_expression_is_refused(self):
		card = {
			"function": "Sum",
			"document_type": "Bin",
			"aggregate_function_based_on": "`tabBin`.stock_value",
		}
		with as_user(self.no_cost), self.assertRaises(frappe.PermissionError):
			cost_confidentiality.get_number_card_result(card, [])

	def test_the_desk_calls_go_through_the_guard(self):
		for method in ("get_result", "get_percentage_difference"):
			with self.subTest(method=method):
				self.assertTrue(
					frappe.override_whitelisted_method(
						f"frappe.desk.doctype.number_card.number_card.{method}"
					).startswith("trade_import.cost_confidentiality.")
				)


class TestSupplierPayments(CostConfidentialityTestCase):
	def setUp(self):
		super().setUp()
		# bare rows are enough for a permission check; the rollback removes them
		self.entries = {}
		for party_type in ("Supplier", "Customer"):
			entry = frappe.get_doc(
				{
					"doctype": "Payment Entry",
					"name": f"_Test CC PE {party_type}",
					"payment_type": "Pay" if party_type == "Supplier" else "Receive",
					"party_type": party_type,
					"party": f"_Test CC {party_type}",
				}
			)
			entry.db_insert()
			self.entries[party_type] = entry
		self.names = [entry.name for entry in self.entries.values()]

	def visible(self, user):
		with as_user(user):
			return sorted(
				frappe.get_list("Payment Entry", filters={"name": ("in", self.names)}, pluck="name")
			)

	def test_a_user_without_supplier_read_does_not_see_supplier_payments(self):
		self.assertEqual(self.visible(self.no_cost), [self.entries["Customer"].name])
		self.assertFalse(
			frappe.has_permission("Payment Entry", "read", doc=self.entries["Supplier"], user=self.no_cost)
		)
		self.assertTrue(
			frappe.has_permission("Payment Entry", "read", doc=self.entries["Customer"], user=self.no_cost)
		)

	def test_a_user_with_supplier_read_sees_them(self):
		self.assertEqual(self.visible(self.cost_reader), sorted(self.names))
		self.assertTrue(
			frappe.has_permission(
				"Payment Entry", "read", doc=self.entries["Supplier"], user=self.cost_reader
			)
		)

	def test_an_entry_without_party_stays_visible(self):
		entry = frappe._dict(doctype="Payment Entry", party_type=None)
		self.assertTrue(cost_confidentiality.payment_entry_has_permission(entry, "read", self.no_cost))
