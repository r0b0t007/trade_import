from frappe.tests import UnitTestCase

from trade_import.dossier.split import SplitError, split_amount

ROWS = [
	{"key": "a", "valeur": 2700.0, "quantite": 100.0, "poids": 200.0, "volume": 1.0},
	{"key": "b", "valeur": 900.0, "quantite": 100.0, "poids": 50.0, "volume": 3.0},
	{"key": "c", "valeur": 400.0, "quantite": 50.0, "poids": 50.0, "volume": 1.0},
]


class TestSplitAmount(UnitTestCase):
	def test_by_value(self):
		shares = split_amount(ROWS, 400, "Valeur", 2)
		self.assertEqual(shares, {"a": 270.0, "b": 90.0, "c": 40.0})

	def test_by_quantity_weight_and_volume(self):
		self.assertEqual(split_amount(ROWS, 250, "Quantité", 2), {"a": 100.0, "b": 100.0, "c": 50.0})
		self.assertEqual(split_amount(ROWS, 300, "Poids", 2), {"a": 200.0, "b": 50.0, "c": 50.0})
		self.assertEqual(split_amount(ROWS, 500, "Volume", 2), {"a": 100.0, "b": 300.0, "c": 100.0})

	def test_shares_add_up_to_the_amount_exactly(self):
		rows = [{"key": k, "valeur": 1.0, "quantite": 1, "poids": 1, "volume": 1} for k in "abc"]
		shares = split_amount(rows, 100, "Valeur", 2)  # 33.33 x 3 = 99.99
		self.assertEqual(round(sum(shares.values()), 2), 100.0)
		self.assertEqual(sorted(shares.values()), [33.33, 33.33, 33.34])

	def test_the_leftover_goes_to_the_row_with_the_largest_basis(self):
		rows = [
			{"key": "small", "valeur": 1.0, "quantite": 1, "poids": 1, "volume": 1},
			{"key": "big", "valeur": 2.0, "quantite": 1, "poids": 1, "volume": 1},
		]
		shares = split_amount(rows, 100.01, "Valeur", 2)
		self.assertEqual(round(shares["small"] + shares["big"], 2), 100.01)
		self.assertEqual(shares["small"], 33.34)  # round(33.3367, 2); the leftover (0.01) went to "big"
		self.assertEqual(shares["big"], 66.67)

	def test_a_negative_amount_splits_with_the_same_proportions(self):
		self.assertEqual(split_amount(ROWS, -400, "Valeur", 2), {"a": -270.0, "b": -90.0, "c": -40.0})

	def test_percentages(self):
		shares = split_amount(ROWS, 200, "Pourcentage", 2, {"a": 50, "b": 30, "c": 20})
		self.assertEqual(shares, {"a": 100.0, "b": 60.0, "c": 40.0})

	def test_percentages_must_add_up_to_100(self):
		with self.assertRaisesRegex(SplitError, "100"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 50, "b": 30, "c": 10})

	def test_manual_amounts_must_add_up_to_the_cost(self):
		self.assertEqual(
			split_amount(ROWS, 200, "Montant manuel", 2, {"a": 120, "b": 50, "c": 30}),
			{"a": 120.0, "b": 50.0, "c": 30.0},
		)
		with self.assertRaisesRegex(SplitError, "somme"):
			split_amount(ROWS, 200, "Montant manuel", 2, {"a": 120, "b": 50, "c": 20})

	def test_a_manual_or_percentage_split_must_name_every_row_and_only_them(self):
		with self.assertRaisesRegex(SplitError, "incomplète"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 60, "b": 40})
		with self.assertRaisesRegex(SplitError, "inconnue"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 50, "b": 30, "c": 10, "z": 10})
		with self.assertRaisesRegex(SplitError, "incomplète"):
			split_amount(ROWS, 200, "Montant manuel", 2, None)

	def test_a_zero_basis_total_is_refused(self):
		rows = [{"key": "a", "valeur": 100.0, "quantite": 1, "poids": 0.0, "volume": 0.0}]
		with self.assertRaisesRegex(SplitError, "poids"):
			split_amount(rows, 50, "Poids", 2)

	def test_a_negative_basis_is_refused(self):
		rows = [
			{"key": "a", "valeur": -5.0, "quantite": 1, "poids": 1, "volume": 1},
			{"key": "b", "valeur": 10.0, "quantite": 1, "poids": 1, "volume": 1},
		]
		with self.assertRaisesRegex(SplitError, "négative"):
			split_amount(rows, 50, "Valeur", 2)

	def test_no_rows_is_refused(self):
		with self.assertRaisesRegex(SplitError, "Aucune ligne"):
			split_amount([], 50, "Valeur", 2)

	def test_an_unknown_method_is_refused(self):
		with self.assertRaisesRegex(SplitError, "Méthode"):
			split_amount(ROWS, 50, "Au hasard", 2)

	def test_the_precision_is_respected(self):
		shares = split_amount(ROWS, 1, "Valeur", 3)
		self.assertEqual(round(sum(shares.values()), 3), 1.0)
		self.assertTrue(all(round(v, 3) == v for v in shares.values()))
