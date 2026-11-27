import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from trade_import.tests.test_dossier_importation import DossierTestCase

SHIPPED = {
	"Fret international": "Poids",
	"Assurance": "Valeur",
	"Droits de douane": "Valeur",
	"Transit / dédouanement": "Valeur",
	"Magasinage / frais de port": "Volume",
	"Transport local": "Poids",
	"Frais bancaires": "Valeur",
	"Commission": "Valeur",
	"Autre": "Valeur",
}


class TestCostTypes(IntegrationTestCase):
	def test_the_shipped_cost_types_exist_with_their_default_method(self):
		for name, method in SHIPPED.items():
			self.assertEqual(
				frappe.db.get_value("Type Frais Importation", name, "methode_par_defaut"), method, name
			)

	def test_invoice_lines_and_vouchers_can_point_to_cost_types_and_dossiers(self):
		line_field = frappe.get_meta("Purchase Invoice Item").get_field("type_frais_importation")
		self.assertEqual(line_field.options, "Type Frais Importation")
		voucher_field = frappe.get_meta("Landed Cost Voucher").get_field("dossier_importation")
		self.assertEqual(voucher_field.options, "Dossier Importation")


class TestCostLines(DossierTestCase):
	def cost_dossier(self, *costs):
		"""A Dossier with one order line (100 x 2.5 EUR at 10.8 = 2700) and the given (type, method, estimate) lines."""
		order = self.order()
		dossier = self.dossier()
		from trade_import.dossier import api

		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		for type_frais, methode, estimate in costs:
			dossier.append(
				"frais", {"type_frais": type_frais, "methode": methode, "montant_estime": estimate}
			)
		dossier.save()
		return dossier

	def test_totals_and_percentage_of_goods_value(self):
		dossier = self.cost_dossier(("Fret international", "Poids", 400), ("Assurance", "Valeur", 50))
		self.assertEqual(flt(dossier.total_frais_estime), 450)
		self.assertEqual(flt(dossier.total_frais_reel), 0)
		self.assertAlmostEqual(flt(dossier.pourcentage_frais), 450 / 2700 * 100, places=2)

	def test_the_gap_is_actual_minus_estimate(self):
		dossier = self.cost_dossier(("Assurance", "Valeur", 50))
		dossier.frais[0].montant_reel = 62.5
		dossier.save()
		self.assertEqual(flt(dossier.frais[0].ecart), 12.5)
		# once costs are invoiced the percentage follows the actual total
		self.assertAlmostEqual(flt(dossier.pourcentage_frais), 62.5 / 2700 * 100, places=2)

	def test_a_cost_type_appears_once(self):
		with self.assertRaisesRegex(frappe.ValidationError, "une seule fois"):
			self.cost_dossier(("Assurance", "Valeur", 50), ("Assurance", "Quantité", 10))

	def test_an_estimate_cannot_be_negative(self):
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			self.cost_dossier(("Assurance", "Valeur", -5))

	def test_the_method_defaults_to_the_cost_type_default(self):
		order = self.order()
		dossier = self.dossier()
		from trade_import.dossier import api

		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.append("frais", {"type_frais": "Fret international"})
		dossier.save()
		self.assertEqual(dossier.frais[0].methode, "Poids")
