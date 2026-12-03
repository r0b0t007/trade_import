from unittest.mock import patch

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.desk import reportview
from frappe.desk.doctype.dashboard_chart import dashboard_chart
from frappe.desk.doctype.number_card import number_card
from frappe.permissions import add_permission
from frappe.tests import IntegrationTestCase

from trade_import import cost_confidentiality
from trade_import.tests.utils import as_user, clear_request_cache, make_user

COST_READER = "_test_cc_cost_reader@example.com"
NO_COST = "_test_cc_no_cost@example.com"
ROLE_COST_READER = "_Test CC Cost Reader"
ROLE_NO_COST = "_Test CC No Cost"
CARD = "Total Stock Value"  # standard ERPNext card: SUM of Bin.stock_value
CHILD_CARD = "_Test CC Valorisation des receptions"
SETTINGS = "Trade Import Settings"
TOUCHED_DOCTYPES = ("Bin", "Supplier", "Payment Entry", "Purchase Receipt", "Purchase Receipt Item")


class CostConfidentialityTestCase(IntegrationTestCase):
	"""Two throwaway roles: one reads Bin and Purchase Receipt at permlevel 0 and 1 and reads
	Supplier, the other reads them at permlevel 0 only. Bin.stock_value and Purchase Receipt
	Item.valuation_rate are moved to permlevel 1, as a tenant does."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("test_cost_confidentiality")
		# the meta cache outlives the rollback: drop it once the custom permissions are gone
		for doctype in TOUCHED_DOCTYPES:
			self.addCleanup(frappe.clear_cache, doctype=doctype)
		self.addCleanup(clear_request_cache)
		self.addCleanup(frappe.clear_document_cache, SETTINGS, SETTINGS)

		for role in (ROLE_COST_READER, ROLE_NO_COST):
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
					ignore_permissions=True
				)
			for doctype in ("Bin", "Payment Entry", "Purchase Receipt"):
				add_permission(doctype, role, 0)
		add_permission("Bin", ROLE_COST_READER, 1)
		add_permission("Purchase Receipt", ROLE_COST_READER, 1)
		add_permission("Supplier", ROLE_COST_READER, 0)
		make_property_setter("Bin", "stock_value", "permlevel", 1, "Int", validate_fields_for_doctype=False)
		make_property_setter(
			"Purchase Receipt Item",
			"valuation_rate",
			"permlevel",
			1,
			"Int",
			validate_fields_for_doctype=False,
		)
		for doctype in TOUCHED_DOCTYPES:
			frappe.clear_cache(doctype=doctype)

		self.cost_reader = make_user(COST_READER, ROLE_COST_READER, "Desk User", case=self)
		self.no_cost = make_user(NO_COST, ROLE_NO_COST, "Desk User", case=self)
		clear_request_cache()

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
		# on a DocType with its own permissions, Frappe 16.61 refuses this already; the guard agrees
		card = frappe.get_doc("Number Card", CARD).as_dict()
		with as_user(self.no_cost), self.assertRaises(frappe.PermissionError):
			number_card.get_result(card, [])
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

	def test_a_card_on_something_else_than_a_field_name_is_a_permission_error(self):
		for value in ({"SUM": "stock_value"}, ["stock_value"], 1):
			with self.subTest(value=value):
				card = {"function": "Sum", "document_type": "Bin", "aggregate_function_based_on": value}
				with as_user(self.no_cost), self.assertRaises(frappe.PermissionError):
					cost_confidentiality.get_number_card_result(card, [])
				self.assertFalse(
					cost_confidentiality.number_card_has_permission(
						frappe._dict(card, type="Document Type"), "read", self.no_cost
					)
				)
		with as_user(self.no_cost), self.assertRaises(frappe.PermissionError):
			cost_confidentiality.get_number_card_result("[1, 2]", [])

	def test_the_hidden_cards_are_listed_once_per_request(self):
		with patch.object(frappe, "get_all", wraps=frappe.get_all) as get_all:
			first = cost_confidentiality.number_card_query_conditions(self.no_cost)
			second = cost_confidentiality.number_card_query_conditions(self.no_cost)
		self.assertEqual(first, second)
		self.assertIn(frappe.db.escape(CARD), first)
		card_queries = [call for call in get_all.call_args_list if call.args[:1] == ("Number Card",)]
		self.assertEqual(len(card_queries), 1)


class TestChildTableAggregates(CostConfidentialityTestCase):
	"""Frappe 16.61 skips its permlevel check on an aggregate of a child-table field: these tests
	show the core function answering and the guard refusing."""

	def child_card(self):
		return frappe._dict(
			doctype="Number Card",
			label=CHILD_CARD,
			type="Document Type",
			function="Sum",
			document_type="Purchase Receipt Item",
			parent_document_type="Purchase Receipt",
			aggregate_function_based_on="valuation_rate",
			is_public=1,
			filters_json="[]",
		)

	def chart(self, **values):
		return frappe._dict(
			{
				"name": "_Test CC Graphique valorisation",
				"chart_type": "Sum",
				"type": "Line",
				"document_type": "Purchase Receipt Item",
				"parent_document_type": "Purchase Receipt",
				"based_on": "creation",
				"value_based_on": "valuation_rate",
				"timespan": "Last Year",
				"time_interval": "Monthly",
				"filters_json": "[]",
				**values,
			}
		)

	def test_core_returns_a_child_table_sum_the_guard_refuses_it(self):
		card = self.child_card()
		with as_user(self.no_cost):
			# without the guard, the sum comes back to a user without the cost level
			self.assertIsInstance(number_card.get_result(card, []), float)
			with self.assertRaises(frappe.PermissionError):
				cost_confidentiality.get_number_card_result(card, [])
		with as_user(self.cost_reader):
			self.assertIsInstance(cost_confidentiality.get_number_card_result(card, []), float)

	def test_a_saved_child_table_card_is_hidden(self):
		# Frappe's own rule already hides a card on a child DocType from everyone but System
		# Manager (the child is not in the user's readable DocTypes); the guard hides it as well,
		# so the rule holds when a tenant opens such cards to a role
		card = frappe.get_doc(self.child_card()).insert(ignore_permissions=True)
		clear_request_cache()
		self.assertFalse(cost_confidentiality.number_card_has_permission(card, "read", self.no_cost))
		self.assertTrue(cost_confidentiality.number_card_has_permission(card, "read", self.cost_reader))
		self.assertIn(
			frappe.db.escape(card.name), cost_confidentiality.number_card_query_conditions(self.no_cost)
		)
		self.assertNotIn(
			frappe.db.escape(card.name), cost_confidentiality.number_card_query_conditions(self.cost_reader)
		)

	def test_dashboard_charts_on_a_child_table_field_are_refused(self):
		charts = {
			"sum": self.chart(),
			"group by": self.chart(
				chart_type="Group By",
				type="Bar",
				value_based_on=None,
				group_by_type="Sum",
				group_by_based_on="item_code",
				aggregate_function_based_on="valuation_rate",
			),
		}
		for label, chart in charts.items():
			with self.subTest(chart=label), as_user(self.no_cost):
				# without the guard, Frappe computes the chart
				dashboard_chart.get(chart=frappe.as_json(chart), no_cache=1)
				with self.assertRaises(frappe.PermissionError):
					cost_confidentiality.get_dashboard_chart(chart=frappe.as_json(chart), no_cache=1)
			with self.subTest(chart=label, user="cost reader"), as_user(self.cost_reader):
				cost_confidentiality.get_dashboard_chart(chart=frappe.as_json(chart), no_cache=1)

	def test_a_saved_chart_is_checked_behind_its_cached_name(self):
		saved = frappe.get_doc(
			{"doctype": "Dashboard Chart", "chart_name": "_Test CC Graphique", **self.chart()}
		)
		saved.name = None
		saved.insert(ignore_permissions=True)
		harmless = self.chart(name=saved.name, value_based_on=None, chart_type="Count")
		with as_user(self.no_cost):
			with self.assertRaises(frappe.PermissionError):
				cost_confidentiality.get_dashboard_chart(chart_name=saved.name)
			with self.assertRaises(frappe.PermissionError):
				cost_confidentiality.get_dashboard_chart(chart=frappe.as_json(harmless))

	def report_view(self, user, function, **form):
		previous = frappe.local.form_dict
		self.addCleanup(setattr, frappe.local, "form_dict", previous)
		with as_user(user):
			# frappe.set_user resets the form dict: fill it as the user
			frappe.local.form_dict = frappe._dict(
				{
					"doctype": "Purchase Receipt",
					"fields": frappe.as_json(
						["`tabPurchase Receipt`.`name`", "`tabPurchase Receipt Item`.`item_code`"]
					),
					"filters": "[]",
					**form,
				}
			)
			return function()

	def test_report_builder_group_by_on_a_child_table_field_is_refused(self):
		form = {
			"group_by": "`tabPurchase Receipt`.`supplier`",
			"aggregate_function": "sum",
			"aggregate_on_doctype": "Purchase Receipt Item",
			"aggregate_on_field": "valuation_rate",
		}
		# without the guard, Frappe runs the query
		self.report_view(self.no_cost, reportview.get, **form)
		for function in (
			cost_confidentiality.report_view_get,
			cost_confidentiality.report_view_get_list,
			cost_confidentiality.report_view_export_query,
		):
			with self.subTest(function=function.__name__), self.assertRaises(frappe.PermissionError):
				self.report_view(self.no_cost, function, **form)
		self.report_view(self.cost_reader, cost_confidentiality.report_view_get, **form)
		# a count does not disclose the value
		self.report_view(
			self.no_cost, cost_confidentiality.report_view_get, **{**form, "aggregate_function": "count"}
		)

	def test_report_builder_aggregate_fields_on_a_child_table_field_are_refused(self):
		fields = frappe.as_json([{"SUM": "`tabPurchase Receipt Item`.`valuation_rate`", "as": "total"}])
		with self.assertRaises(frappe.PermissionError):
			self.report_view(self.no_cost, cost_confidentiality.report_view_get, fields=fields)
		self.report_view(self.no_cost, cost_confidentiality.report_view_get)


class TestOverrides(IntegrationTestCase):
	def test_the_guarded_methods_resolve_to_trade_import(self):
		self.assertEqual(cost_confidentiality.overridden_elsewhere(), {})
		for method, ours in cost_confidentiality.GUARDED_METHODS.items():
			with self.subTest(method=method):
				self.assertEqual(frappe.override_whitelisted_method(method), ours)
				self.assertTrue(frappe.get_attr(ours))

	def test_after_migrate_warns_when_another_app_wins(self):
		method = "frappe.desk.doctype.number_card.number_card.get_result"

		def resolve(name):
			return "other_app.cards.get_result" if name == method else frappe_resolve(name)

		frappe_resolve = frappe.override_whitelisted_method
		with (
			patch.object(frappe, "override_whitelisted_method", side_effect=resolve),
			patch.object(frappe, "log_error") as log_error,
			patch("builtins.print"),
		):
			self.assertEqual(
				cost_confidentiality.overridden_elsewhere(), {method: "other_app.cards.get_result"}
			)
			cost_confidentiality.warn_if_overridden_elsewhere()
		log_error.assert_called_once()
		self.assertIn("other_app.cards.get_result", log_error.call_args.kwargs["message"])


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

	def hiding(self, on=1):
		return self.change_settings(SETTINGS, {"masquer_paiements_fournisseurs": on})

	def visible(self, user):
		with as_user(user):
			return sorted(
				frappe.get_list("Payment Entry", filters={"name": ("in", self.names)}, pluck="name")
			)

	def test_off_by_default_everyone_with_payment_entry_read_sees_them(self):
		with self.hiding(0):
			self.assertEqual(self.visible(self.no_cost), sorted(self.names))
			self.assertEqual(cost_confidentiality.payment_entry_query_conditions(self.no_cost), "")
			self.assertTrue(
				frappe.has_permission(
					"Payment Entry", "read", doc=self.entries["Supplier"], user=self.no_cost
				)
			)

	def test_a_user_without_supplier_read_does_not_see_supplier_payments(self):
		with self.hiding():
			self.assertEqual(self.visible(self.no_cost), [self.entries["Customer"].name])
			self.assertFalse(
				frappe.has_permission(
					"Payment Entry", "read", doc=self.entries["Supplier"], user=self.no_cost
				)
			)
			self.assertTrue(
				frappe.has_permission(
					"Payment Entry", "read", doc=self.entries["Customer"], user=self.no_cost
				)
			)

	def test_a_user_with_supplier_read_sees_them(self):
		with self.hiding():
			self.assertEqual(self.visible(self.cost_reader), sorted(self.names))
			self.assertTrue(
				frappe.has_permission(
					"Payment Entry", "read", doc=self.entries["Supplier"], user=self.cost_reader
				)
			)

	def test_an_entry_without_party_stays_visible(self):
		entry = frappe._dict(doctype="Payment Entry", party_type=None)
		with self.hiding():
			self.assertTrue(cost_confidentiality.payment_entry_has_permission(entry, "read", self.no_cost))
