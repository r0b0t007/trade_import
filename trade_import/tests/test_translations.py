"""French names for what the app shows by its English name: module, DocTypes and reports."""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.translate import get_translation_dict_from_file

FR_FILE = frappe.get_app_path("trade_import", "translations", "fr.csv")


class TestFrenchTranslations(IntegrationTestCase):
	def setUp(self):
		self.translations = get_translation_dict_from_file(FR_FILE, "fr", "trade_import", throw=True)

	def test_every_doctype_report_and_the_module_has_a_french_name(self):
		names = ["Trade Import"]
		names += frappe.get_all("DocType", filters={"module": "Trade Import"}, pluck="name")
		names += frappe.get_all("Report", filters={"module": "Trade Import"}, pluck="name")
		with open(frappe.get_app_path("trade_import", "fixtures", "role.json"), encoding="utf-8") as file:
			names += [role["name"] for role in json.load(file)]
		missing = [name for name in names if not self.translations.get(name)]
		self.assertEqual(missing, [], "Ajoutez ces noms à translations/fr.csv")

	def test_no_translation_is_left_in_english(self):
		same = [source for source, target in self.translations.items() if source == target]
		self.assertEqual(same, [])

	def test_a_french_user_sees_the_french_name(self):
		lang = frappe.local.lang
		self.addCleanup(setattr, frappe.local, "lang", lang)
		frappe.local.lang = "fr"
		frappe.translate.clear_cache()
		self.addCleanup(frappe.translate.clear_cache)
		self.assertEqual(frappe._("Trade Import Settings"), "Paramètres d'importation")
		self.assertEqual(frappe._("Type Frais Importation"), "Type de frais d'importation")
