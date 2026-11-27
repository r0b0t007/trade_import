import frappe
from frappe.tests import IntegrationTestCase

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
