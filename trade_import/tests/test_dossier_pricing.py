import frappe
from frappe.utils import flt

from trade_import.dossier import api, costs
from trade_import.tests.test_dossier_costs import CostTestCase
from trade_import.tests.test_dossier_importation import make_order

ITEM_B = "_Test DI Item B"


class PricingTestCase(CostTestCase):
	"""The worked example of the PR 3 plan: item A received in two lots, item B in one."""

	def setUp(self):
		super().setUp()
		if not frappe.db.exists("Item", ITEM_B):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": ITEM_B,
					"item_name": ITEM_B,
					"item_group": frappe.db.get_value("Item", self.item_code, "item_group"),
					"stock_uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
					"is_stock_item": 1,
				}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.clear_document_cache, "Item", ITEM_B)

	def groupage(self, estimates=True):
		"""A: 100 x 2.5 EUR at 10.8 (2700, 1 kg/unit); B: 10 x 5 EUR at 10.8 (540, 4 kg/unit); estimates 150 + 300."""
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg", "volume_par_unite": 0}
		)
		frappe.db.set_value("Item", ITEM_B, {"weight_per_unit": 4, "weight_uom": "Kg", "volume_par_unite": 0})
		frappe.clear_document_cache("Item", self.item_code)
		frappe.clear_document_cache("Item", ITEM_B)
		dossier = self.dossier()
		a = self.order(qty=100, price=2.5)
		b = make_order(self.supplier_a, "EUR", 10.8, 10, 5.0, ITEM_B, self.warehouse, self.company)
		api.add_order_lines(dossier.name, [a.items[0].name, b.items[0].name])
		dossier.reload()
		if estimates:
			dossier.append("frais", {"type_frais": "Fret international", "montant_estime": 150})
			dossier.append("frais", {"type_frais": "Droits de douane", "montant_estime": 300})
			dossier.save()
		return dossier

	def receive_groupage(self, dossier):
		"""A: 60 at 11.0 (1650) then 40 at 11.2 (1120); B: 10 at 10.8 (540)."""
		first, second = api.create_receipts(dossier.name)  # one per order, A first
		lot_1 = frappe.get_doc("Purchase Receipt", first)
		lot_1.items[0].qty = lot_1.items[0].received_qty = 60
		lot_1.conversion_rate = 11.0
		lot_1.save()
		lot_1.submit()
		frappe.get_doc("Purchase Receipt", second).submit()
		(rest,) = api.create_receipts(dossier.name)
		lot_2 = frappe.get_doc("Purchase Receipt", rest)
		lot_2.conversion_rate = 11.2
		lot_2.save()
		lot_2.submit()
		dossier.reload()
		return dossier

	def invoice_and_voucher(self, dossier, submit_voucher=True):
		"""Fret international 140 (by weight) and Droits de douane 331 (by value), then the voucher."""
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		if submit_voucher:
			voucher.submit()
		dossier.reload()
		return voucher

	def line(self, dossier, item_code):
		return next(row for row in dossier.articles if row.item_code == item_code)

	def costing(self, dossier):
		return [
			(
				row.item_code,
				flt(row.stock_qty),
				flt(row.valeur_marchandises),
				flt(row.frais),
				flt(row.cout_unitaire),
				row.source_cout,
			)
			for row in dossier.prix
		]


class TestLandedCost(PricingTestCase):
	def test_before_any_receipt_the_estimate_splits_the_estimated_costs(self):
		dossier = self.groupage()
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		# freight 150 by weight 100 / 40 -> 107.14 / 42.86; duties 300 by value 2700 / 540 -> 250 / 50
		self.assertEqual((flt(a.part_frais_estimee), flt(a.cout_revient_estime)), (357.14, 30.57))
		self.assertEqual((flt(b.part_frais_estimee), flt(b.cout_revient_estime)), (92.86, 63.29))
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (0, 0))
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2700, 357.14, 30.57, "Estimé"), (ITEM_B, 10, 540, 92.86, 63.29, "Estimé")],
		)

	def test_invoiced_amounts_replace_the_estimates_before_the_voucher(self):
		dossier = self.receive_groupage(self.groupage())
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		dossier.reload()
		self.assertEqual(flt(self.line(dossier, self.item_code).cout_revient_estime), 31.47)
		self.assertEqual(flt(self.line(dossier, ITEM_B).cout_revient_estime), 63.40)
		self.assertEqual([row.source_cout for row in dossier.prix], ["Estimé", "Estimé"])

	def test_after_the_voucher_the_actual_cost_is_what_erpnext_posted(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		# lot 1: 60 + 165 = 225, lot 2: 40 + 112 = 152; B: 40 + 54 = 94
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (377, 31.47))
		self.assertEqual((flt(b.part_frais_reelle), flt(b.cout_revient_reel)), (94, 63.40))
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 377, 31.47, "Réel"), (ITEM_B, 10, 540, 94, 63.40, "Réel")],
		)
		# the same figures as ERPNext's valuation rate of each received row
		rates = {
			row.purchase_receipt_item: flt(
				frappe.db.get_value("Purchase Receipt Item", row.purchase_receipt_item, "valuation_rate"), 2
			)
			for row in dossier.receptions
		}
		self.assertEqual(sorted(rates.values()), [31.25, 31.80, 63.40])

	def test_two_order_lines_of_one_item_give_one_costing_row(self):
		dossier = self.two_item_dossier()  # one item: 2700 and 990, 100 kg each
		self.cost_invoice(dossier, ("Fret international", 200), ("Assurance", 36.9))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		# the lines got 127.00 and 109.90 (PR 2's test): 2827 / 100 and 1099.9 / 100
		self.assertEqual(sorted(flt(row.cout_revient_reel) for row in dossier.articles), [11.0, 28.27])
		# the item: (3690 + 236.90) / 200 = 19.6345
		self.assertEqual(self.costing(dossier), [(self.item_code, 200, 3690, 236.9, 19.63, "Réel")])

	def test_cancelling_the_voucher_brings_the_estimate_back(self):
		dossier = self.receive_groupage(self.groupage())
		voucher = self.invoice_and_voucher(dossier)
		voucher.cancel()
		dossier.reload()
		a = self.line(dossier, self.item_code)
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (0, 0))
		self.assertEqual(
			[(row.source_cout, flt(row.cout_unitaire)) for row in dossier.prix],
			[("Estimé", 31.47), ("Estimé", 63.40)],
		)

	def test_the_receipts_own_valuation_charges_are_in_the_actual_cost(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		order = self.order()  # 100 x 2.5 EUR at 10.8 = 2700
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		account = frappe.get_cached_value(
			"Company", self.company, "expenses_included_in_valuation"
		) or frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Expenses Included In Valuation", "is_group": 0},
			"name",
		)
		receipt.append(
			"taxes",
			{
				"category": "Valuation",
				"add_deduct_tax": "Add",
				"charge_type": "Actual",
				"account_head": account,
				"description": "Manutention",
				"tax_amount": 5,  # in the receipt currency: 5 EUR at 10.8 = 54
				"cost_center": frappe.get_cached_value("Company", self.company, "cost_center"),
			},
		)
		receipt.save()
		receipt.submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		# (2700 + 54 + 400) / 100
		self.assertEqual(flt(dossier.articles[0].cout_revient_reel), 31.54)
		self.assertEqual(
			flt(
				frappe.db.get_value(
					"Purchase Receipt Item", dossier.receptions[0].purchase_receipt_item, "valuation_rate"
				),
				2,
			),
			31.54,
		)

	def test_an_estimate_never_blocks_a_save(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 0, "volume_par_unite": 0})
		frappe.clear_document_cache("Item", self.item_code)
		order = self.order()  # 2700, no weight
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.append(
			"frais", {"type_frais": "Fret international", "methode": "Poids", "montant_estime": 100}
		)
		dossier.append("frais", {"type_frais": "Assurance", "methode": "Pourcentage", "montant_estime": 50})
		dossier.save()
		# both go by value: 100 + 50 on the only line
		self.assertEqual(flt(dossier.articles[0].part_frais_estimee), 150)
		self.assertEqual(flt(dossier.articles[0].cout_revient_estime), 28.5)
