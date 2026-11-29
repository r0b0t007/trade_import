from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import add_days, flt, getdate, nowdate

from trade_import.dossier import api
from trade_import.tests.test_dossier_pricing import ITEM_B, PricingTestCase
from trade_import.tests.utils import as_user, make_user
from trade_import.trade_import.report.dossier_importation_tracking import (
	dossier_importation_tracking as tracking,
)
from trade_import.trade_import.report.landed_cost_per_item import landed_cost_per_item as per_item

READERS = {"System Manager", "Responsable Import", "Purchase Manager", "Purchase User", "Accounts User"}


class TestTrackingRules(UnitTestCase):
	def test_gap_percent(self):
		self.assertEqual(tracking.gap_percent(450, 500), 11.11)
		self.assertIsNone(tracking.gap_percent(0, 500))
		self.assertIsNone(tracking.gap_percent(450, 0))

	def test_transit_days_between_departure_and_arrival(self):
		today = getdate("2026-11-28")
		for status in ("En transit", "Clôturé", "Commandé"):
			self.assertEqual(
				tracking.transit_days(getdate("2026-11-01"), getdate("2026-11-15"), today, status), 14
			)

	def test_transit_days_count_up_to_today_only_while_in_transit(self):
		today = getdate("2026-11-28")
		departed = getdate("2026-11-20")
		self.assertEqual(tracking.transit_days(departed, None, today, "En transit"), 8)
		self.assertEqual(tracking.transit_days(departed, None, today, "En dédouanement"), 8)
		for status in ("Commandé", "Annulé", "Clôturé", "Réceptionné"):
			self.assertIsNone(tracking.transit_days(departed, None, today, status))

	def test_transit_days_without_departure_or_with_arrival_before_departure(self):
		today = getdate("2026-11-28")
		self.assertIsNone(tracking.transit_days(None, None, today, "En transit"))
		self.assertIsNone(tracking.transit_days(None, getdate("2026-11-15"), today, "En transit"))
		self.assertIsNone(
			tracking.transit_days(getdate("2026-11-15"), getdate("2026-11-01"), today, "En transit")
		)


class ReportCase(PricingTestCase):
	def other_company(self):
		if not frappe.db.exists("Company", "_Test DI Other Reports"):
			frappe.get_doc(
				{
					"doctype": "Company",
					"company_name": "_Test DI Other Reports",
					"abbr": "TDR",
					"default_currency": self.company_currency,
					"country": frappe.db.get_value("Company", self.company, "country"),
				}
			).insert(ignore_permissions=True)
		return frappe.get_doc("Company", "_Test DI Other Reports")

	def restricted_user(self, email, *roles):
		"""A user whose User Permission limits them to another company."""
		other = self.other_company()
		user = make_user(email, *roles, case=self)
		permission = frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": other.name}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", permission.name, force=True)
		frappe.clear_cache(user=user)
		return user


class TestTrackingReport(ReportCase):
	def shipped(self):
		"""2700 of goods, estimates 400 + 50, invoices 440 + 60, departed 1 Nov, arrived 15 Nov."""
		order = self.order()
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.date_depart_reelle, dossier.date_arrivee_reelle = "2026-11-01", "2026-11-15"
		dossier.append("frais", {"type_frais": "Fret international", "montant_estime": 400})
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 50})
		dossier.save()
		self.cost_invoice(dossier, ("Fret international", 440), ("Assurance", 60))
		return dossier

	def run_report(self, **filters):
		columns, data, _message = tracking.execute({"company": self.company, **filters})
		return columns, {row.name: row for row in data}

	def test_one_row_per_dossier_with_costs_gap_and_transit(self):
		dossier = self.shipped()
		_columns, rows = self.run_report()
		row = rows[dossier.name]
		self.assertEqual(row.status, "En dédouanement")
		self.assertEqual(
			(flt(row.total_valeur_mad), flt(row.total_frais_estime), flt(row.total_frais_reel)),
			(2700, 450, 500),
		)
		self.assertEqual((flt(row.ecart_pct), row.jours_transit), (11.11, 14))

	def test_filters(self):
		dossier = self.shipped()
		self.assertIn(dossier.name, self.run_report(status="En dédouanement")[1])
		self.assertNotIn(dossier.name, self.run_report(status="Commandé")[1])
		self.assertIn(dossier.name, self.run_report(supplier=self.supplier_a)[1])
		self.assertNotIn(dossier.name, self.run_report(supplier=self.supplier_b)[1])

	def test_a_truncated_result_says_so(self):
		self.shipped()
		self.assertIsNone(tracking.execute({"company": self.company})[2])
		with patch.object(tracking, "ROW_LIMIT", 1):
			self.shipped()
			_columns, data, message = tracking.execute({"company": self.company})
		self.assertEqual(len(data), 1)
		self.assertEqual(message, "Résultat tronqué à 1 lignes : affinez les filtres.")

	def test_the_columns_are_in_french(self):
		columns, _rows = self.run_report()
		labels = {column["fieldname"]: column["label"] for column in columns}
		self.assertEqual(
			(labels["total_frais_reel"], labels["jours_transit"]), ("Frais réels", "Jours de transit")
		)

	def test_a_company_is_required(self):
		with self.assertRaisesRegex(frappe.ValidationError, "société"):
			tracking.execute({})

	def test_an_accounts_user_sees_the_dossiers(self):
		dossier = self.shipped()
		with as_user(make_user("_test_di_accounts@example.com", "Accounts User", case=self)):
			self.assertIn(dossier.name, self.run_report()[1])

	def test_a_user_limited_to_another_company_sees_no_row(self):
		dossier = self.shipped()
		user = self.restricted_user("_test_di_restricted_t@example.com", "Purchase Manager")
		with as_user(user):
			self.assertNotIn(dossier.name, self.run_report()[1])

	def test_the_report_is_for_the_dossier_readers(self):
		roles = {row.role for row in frappe.get_doc("Report", "Dossier Importation Tracking").roles}
		self.assertEqual(roles, READERS)


class TestLandedCostReport(ReportCase):
	def test_the_actual_unit_cost_per_item_and_dossier(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		_columns, data, _message, chart = per_item.execute(
			{"company": self.company, "item_code": self.item_code}
		)
		mine = [row for row in data if row.dossier == dossier.name]
		self.assertEqual(
			[(row.item_code, flt(row.cout_unitaire, 2), row.source_cout) for row in mine],
			[(self.item_code, 31.47, "Réel")],
		)
		self.assertEqual(mine[0].date_reception, getdate())
		self.assertEqual(chart["type"], "line")

	def test_actual_only_leaves_out_the_estimates(self):
		estimated = self.groupage()  # nothing received
		_columns, data, _message, _chart = per_item.execute({"company": self.company, "reel_seulement": 1})
		self.assertNotIn(estimated.name, {row.dossier for row in data})
		_columns, data, _message, _chart = per_item.execute({"company": self.company, "item_code": ITEM_B})
		self.assertEqual(
			[(row.dossier, flt(row.cout_unitaire, 2)) for row in data if row.dossier == estimated.name],
			[(estimated.name, 63.29)],
		)

	def test_a_truncated_result_says_so(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		self.assertIsNone(per_item.execute({"company": self.company})[2])
		with patch.object(per_item, "ROW_LIMIT", 1):
			_columns, data, message, _chart = per_item.execute({"company": self.company})
		self.assertEqual(len(data), 1)
		self.assertEqual(message, "Résultat tronqué à 1 lignes : affinez les filtres.")

	def test_the_cap_keeps_the_newest_rows_of_the_company(self):
		old, new, foreign = self.groupage(), self.groupage(), self.groupage()
		frappe.db.set_value("Dossier Importation", foreign.name, "company", self.other_company().name)
		for dossier, days in ((old, -30), (new, -1), (foreign, 0)):
			for row in dossier.prix:
				frappe.db.set_value(
					"Dossier Importation Prix", row.name, "date_reception", add_days(nowdate(), days)
				)
		with patch.object(per_item, "ROW_LIMIT", 2):
			_columns, data, message, _chart = per_item.execute({"company": self.company})
		# the other company's rows, the newest, take no place under the cap; the oldest is dropped
		self.assertEqual(
			[(row.dossier, row.item_code) for row in data], [(new.name, self.item_code), (new.name, ITEM_B)]
		)
		self.assertEqual(message, "Résultat tronqué à 2 lignes : affinez les filtres.")

	def test_the_estimates_without_a_reception_date_come_last(self):
		estimated = self.groupage()
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		_columns, data, _message, _chart = per_item.execute({"company": self.company})
		dates = [row.date_reception for row in data]
		self.assertIn(None, dates)
		first_none = dates.index(None)
		self.assertTrue(all(date is None for date in dates[first_none:]))
		self.assertIn(estimated.name, {row.dossier for row in data[first_none:]})

	def test_a_user_limited_to_another_company_sees_no_row(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		user = self.restricted_user("_test_di_restricted_l@example.com", "Purchase Manager")
		with as_user(user):
			_columns, data, _message, _chart = per_item.execute({"company": self.company})
		self.assertNotIn(dossier.name, {row.dossier for row in data})

	def test_the_report_is_for_the_dossier_readers(self):
		roles = {row.role for row in frappe.get_doc("Report", "Landed Cost per Item").roles}
		self.assertEqual(roles, READERS)
