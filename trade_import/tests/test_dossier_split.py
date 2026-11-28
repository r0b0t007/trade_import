import random
from decimal import ROUND_HALF_UP, Decimal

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

	def test_the_leftover_cent_goes_to_the_largest_remainder_not_the_largest_basis(self):
		rows = [
			{"key": "small", "valeur": 1.0, "quantite": 1, "poids": 1, "volume": 1},
			{"key": "big", "valeur": 2.0, "quantite": 1, "poids": 1, "volume": 1},
		]
		shares = split_amount(rows, 100.01, "Valeur", 2)
		self.assertEqual(round(shares["small"] + shares["big"], 2), 100.01)
		# exact shares 33.3367 and 66.6733: both floor to 33.33 and 66.67, and the leftover cent goes
		# to "small", whose remainder (0.0067) beats that of "big" (0.0033) though its basis is smaller
		self.assertEqual(shares["small"], 33.34)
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


def _row(key, valeur=1.0, quantite=1.0, poids=1.0, volume=1.0):
	return {"key": key, "valeur": valeur, "quantite": quantite, "poids": poids, "volume": volume}


def _total(shares):
	return sum((Decimal(str(v)) for v in shares.values()), Decimal(0))


class TestSplitAmountExact(UnitTestCase):
	def test_a_tiny_amount_over_many_rows_has_no_negative_share(self):
		rows = [_row(str(i)) for i in range(8)]
		shares = split_amount(rows, 0.05, "Valeur", 2)
		self.assertTrue(all(v >= 0 for v in shares.values()))
		self.assertEqual(_total(shares), Decimal("0.05"))

	def test_an_unrounded_amount_is_rounded_first(self):
		rows = [_row("a", 10.0), _row("b", 7.0), _row("c", 3.0)]
		shares = split_amount(rows, 352.935, "Valeur", 2)
		self.assertEqual(_total(shares), Decimal("352.94"))

	def test_a_negative_amount_keeps_every_share_non_positive(self):
		rows = [_row("a", 10.0), _row("b", 7.0), _row("c", 3.0)]
		shares = split_amount(rows, -100, "Valeur", 2)
		self.assertTrue(all(v <= 0 for v in shares.values()))
		self.assertEqual(_total(shares), Decimal("-100"))

	def test_precision_zero_gives_the_first_row_the_tie(self):
		rows = [_row(k) for k in "abc"]
		self.assertEqual(split_amount(rows, 10, "Valeur", 0), {"a": 4.0, "b": 3.0, "c": 3.0})

	def test_bad_percentages_are_refused(self):
		for pcts in ({"a": 50, "b": 30, "c": 19.995}, {"a": 50, "b": 30, "c": 20.01}):
			with self.assertRaisesRegex(SplitError, "100"):
				split_amount(ROWS, 200, "Pourcentage", 2, pcts)
		with self.assertRaisesRegex(SplitError, "négatif"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 120, "b": -30, "c": 10})

	def test_manual_amounts_are_compared_after_rounding(self):
		rows = [_row("a"), _row("b")]
		with self.assertRaisesRegex(SplitError, "somme"):
			split_amount(rows, 20.008, "Montant manuel", 2, {"a": 10.004, "b": 10.004})

	def test_a_manual_amount_of_the_wrong_sign_is_refused(self):
		rows = [_row("a"), _row("b")]
		with self.assertRaisesRegex(SplitError, "signe"):
			split_amount(rows, 100, "Montant manuel", 2, {"a": 150, "b": -50})
		with self.assertRaisesRegex(SplitError, "signe"):
			split_amount(rows, 0, "Montant manuel", 2, {"a": 1, "b": -1})

	def test_non_numeric_values_are_refused(self):
		rows = [_row("a"), _row("b")]
		for bad in ("abc", "1,5", float("nan"), float("inf")):
			with self.assertRaisesRegex(SplitError, "non numérique"):
				split_amount([_row("a", bad), _row("b")], 10, "Valeur", 2)
			with self.assertRaisesRegex(SplitError, "non numérique"):
				split_amount(rows, 10, "Pourcentage", 2, {"a": bad, "b": 50})
			with self.assertRaisesRegex(SplitError, "non numérique"):
				split_amount(rows, 10, "Montant manuel", 2, {"a": bad, "b": 5})
		with self.assertRaisesRegex(SplitError, "non numérique"):
			split_amount(rows, "abc", "Valeur", 2)

	def test_rounding_is_half_up(self):
		self.assertEqual(split_amount([_row("a")], 2.675, "Valeur", 2), {"a": 2.68})

	def test_property_shares_add_up_exactly(self):
		rng = random.Random(1234)
		methods = ["Valeur", "Quantité", "Poids", "Volume"]
		for _ in range(2000):
			n = rng.randint(1, 12)
			rows = []
			for i in range(n):
				rows.append(
					{
						"key": str(i),
						"valeur": rng.choice([0, 0, round(rng.uniform(0, 5000), 2)]),
						"quantite": rng.choice([0, 0, rng.randint(1, 500)]),
						"poids": rng.choice([0, 0, round(rng.uniform(0, 900), 3)]),
						"volume": rng.choice([0, 0, round(rng.uniform(0, 20), 4)]),
					}
				)
			method = rng.choice(methods)
			field = {"Valeur": "valeur", "Quantité": "quantite", "Poids": "poids", "Volume": "volume"}[method]
			if not any(r[field] > 0 for r in rows):
				rows[rng.randrange(n)][field] = 1
			precision = rng.choice([0, 2, 3])
			decimals = rng.randint(0, 4)
			amount = round(rng.uniform(-100000, 100000), decimals)
			shares = split_amount(rows, amount, method, precision)
			quantum = Decimal(1).scaleb(-precision)
			expected = Decimal(str(amount)).quantize(quantum, rounding=ROUND_HALF_UP)
			self.assertEqual(_total(shares), expected, (rows, amount, method, precision))
			for v in shares.values():
				if expected >= 0:
					self.assertGreaterEqual(v, 0)
				else:
					self.assertLessEqual(v, 0)
