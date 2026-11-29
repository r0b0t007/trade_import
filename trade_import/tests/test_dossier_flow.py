from frappe.tests import UnitTestCase

from trade_import.dossier import rules


class TestComputeStatus(UnitTestCase):
	def status(
		self, has_lines=True, departed=False, arrived=False, all_received=False, finalised=False, current=None
	):
		return rules.compute_status(has_lines, departed, arrived, all_received, finalised, current)

	def test_no_lines_is_a_draft(self):
		self.assertEqual(self.status(has_lines=False), rules.STATUS_DRAFT)

	def test_lines_make_it_ordered(self):
		self.assertEqual(self.status(), rules.STATUS_ORDERED)

	def test_departure_makes_it_in_transit(self):
		self.assertEqual(self.status(departed=True), rules.STATUS_IN_TRANSIT)

	def test_arrival_makes_it_in_customs(self):
		self.assertEqual(self.status(departed=True, arrived=True), rules.STATUS_IN_CUSTOMS)

	def test_full_reception_wins_over_the_dates(self):
		self.assertEqual(self.status(all_received=True), rules.STATUS_RECEIVED)

	def test_finalised_follows_the_flag_and_needs_the_goods_received(self):
		self.assertEqual(self.status(all_received=True, finalised=True), rules.STATUS_FINALISED)
		self.assertEqual(self.status(all_received=False, finalised=True), rules.STATUS_ORDERED)

	def test_closed_is_kept(self):
		self.assertEqual(
			self.status(all_received=True, finalised=False, current=rules.STATUS_CLOSED), rules.STATUS_CLOSED
		)
		self.assertEqual(self.status(has_lines=False, current=rules.STATUS_CLOSED), rules.STATUS_CLOSED)

	def test_a_dossier_that_was_finalised_goes_back_when_a_late_invoice_arrives(self):
		self.assertEqual(
			self.status(all_received=True, finalised=False, current=rules.STATUS_FINALISED),
			rules.STATUS_RECEIVED,
		)


class TestUnitWeight(UnitTestCase):
	def test_kilograms_or_unset_unit_are_used(self):
		self.assertEqual(rules.unit_weight_kg(2.5, "Kg"), 2.5)
		self.assertEqual(rules.unit_weight_kg(2.5, None), 2.5)
		self.assertEqual(rules.unit_weight_kg(2.5, ""), 2.5)

	def test_other_units_are_ignored(self):
		self.assertEqual(rules.unit_weight_kg(2.5, "Gram"), 0.0)


class TestPackingValues(UnitTestCase):
	def test_entered_values_are_kept_and_marked_as_packing_list(self):
		self.assertEqual(rules.packing_values("", 120.0, 0.8, 100, 1.0, 0.01), (120.0, 0.8, rules.FROM_LIST))

	def test_empty_values_come_from_the_item_card(self):
		self.assertEqual(rules.packing_values("", 0, 0, 100, 1.5, 0.002), (150.0, 0.2, rules.FROM_ITEM))

	def test_a_missing_dimension_is_filled_from_the_item_card(self):
		weight, volume, source = rules.packing_values("", 120.0, 0, 100, 1.0, 0.002)
		self.assertEqual((weight, volume, source), (120.0, 0.2, rules.FROM_LIST))

	def test_rows_marked_item_card_follow_the_item_card_again(self):
		self.assertEqual(
			rules.packing_values(rules.FROM_ITEM, 150.0, 0.2, 200, 1.5, 0.002), (300.0, 0.4, rules.FROM_ITEM)
		)

	def test_nothing_known_gives_zero_and_no_source(self):
		self.assertEqual(rules.packing_values("", 0, 0, 100, 0, 0), (0.0, 0.0, ""))


class TestLandedUnitCost(UnitTestCase):
	def test_goods_plus_charges_per_stock_unit(self):
		self.assertEqual(rules.landed_unit_cost(3147, 0, 100, 2), 31.47)
		self.assertEqual(rules.landed_unit_cost(2700, 357.14, 100, 2), 30.57)
		self.assertEqual(rules.landed_unit_cost(540, 92.86, 10, 2), 63.29)

	def test_no_quantity_gives_zero(self):
		self.assertEqual(rules.landed_unit_cost(100, 10, 0, 2), 0.0)


class TestSuggestedPrice(UnitTestCase):
	def test_a_markup_on_cost(self):
		self.assertEqual(rules.suggested_price(31.47, 25, 2), 39.34)
		self.assertEqual(rules.suggested_price(63.40, 25, 2), 79.25)
		self.assertEqual(rules.suggested_price(30.57, 25, 2), 38.21)

	def test_only_the_result_is_rounded(self):
		# the estimated unit costs of the worked example, kept to 6 decimals
		self.assertEqual(rules.suggested_price(30.5714, 25, 2), 38.21)
		self.assertEqual(rules.suggested_price(63.286, 25, 2), 79.11)
		self.assertEqual(rules.suggested_price(0.0451, 25, 4), 0.0564)

	def test_no_markup_gives_the_cost(self):
		self.assertEqual(rules.suggested_price(31.47, 0, 2), 31.47)
