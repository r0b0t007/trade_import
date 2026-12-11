from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, nowdate

from trade_import.dossier import api, costs
from trade_import.tests.test_dossier_costs import CostTestCase
from trade_import.tests.test_dossier_importation import make_order
from trade_import.tests.utils import as_user, make_user

ITEM_B = "_Test DI Item B"
CARTON = "_Test DI Carton"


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

	def groupage(self, estimates=True, ordered_a=100, weight_b=4):
		"""A: 100 x 2.5 EUR at 10.8 (2700, 1 kg/unit); B: 10 x 5 EUR at 10.8 (540, 4 kg/unit); estimates 150 + 300.

		With `ordered_a` above 100, the order of A is larger and the Dossier line holds 100 of it.
		"""
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg", "volume_par_unite": 0}
		)
		frappe.db.set_value(
			"Item", ITEM_B, {"weight_per_unit": weight_b, "weight_uom": "Kg", "volume_par_unite": 0}
		)
		frappe.clear_document_cache("Item", self.item_code)
		frappe.clear_document_cache("Item", ITEM_B)
		dossier = self.dossier()
		a = self.order(qty=ordered_a, price=2.5)
		b = make_order(self.supplier_a, "EUR", 10.8, 10, 5.0, ITEM_B, self.warehouse, self.company)
		api.add_order_lines(dossier.name, [a.items[0].name, b.items[0].name])
		dossier.reload()
		self.line(dossier, self.item_code).qty = 100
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

	def post_voucher(self, dossier):
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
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

	def lot(self, dossier, qty, item_code=None):
		"""The receipt of the received row of `item_code` (A by default) for `qty`."""
		item_code = item_code or self.item_code
		return next(
			row.purchase_receipt
			for row in dossier.receptions
			if row.item_code == item_code and flt(row.qty) == qty
		)

	def eur_payable(self):
		"""ERPNext wants a payable account in the invoice currency."""
		name = "_Test DI Creditors EUR - " + frappe.get_cached_value("Company", self.company, "abbr")
		if not frappe.db.exists("Account", name):
			frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": "_Test DI Creditors EUR",
					"parent_account": frappe.db.get_value(
						"Account", {"company": self.company, "root_type": "Liability", "is_group": 1}, "name"
					),
					"company": self.company,
					"account_type": "Payable",
					"account_currency": "EUR",
				}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.clear_document_cache, "Account", name)
		return name

	def goods_invoice(self, receipt=None, order=None, conversion_rate=11.5, submit=True):
		"""The supplier's goods invoice, made from a receipt or from an order, at another rate."""
		if receipt:
			from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice

			invoice = make_purchase_invoice(receipt)
		else:
			from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice

			invoice = make_purchase_invoice(order)
		invoice.bill_no = "_TEST-DI-GOODS"
		invoice.credit_to = self.eur_payable()
		invoice.conversion_rate = conversion_rate
		invoice.insert()
		if submit:
			invoice.submit()
		return invoice

	def receipt_outside_any_dossier(self):
		"""A submitted receipt of B (10 x 5 EUR at 10.8) whose order is in no Dossier."""
		from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

		order = make_order(self.supplier_a, "EUR", 10.8, 10, 5.0, ITEM_B, self.warehouse, self.company)
		receipt = make_purchase_receipt(order.name)
		receipt.insert()
		receipt.submit()
		self.assertFalse(receipt.get("dossier_importation"))
		return receipt

	def manual_voucher(self, receipt, amount):
		"""A Landed Cost Voucher made by hand, outside any Dossier, for `amount` by value on `receipt`.

		`receipt` is one receipt name or a list of them.
		"""
		voucher = frappe.new_doc("Landed Cost Voucher")
		voucher.company = self.company
		voucher.posting_date = nowdate()
		voucher.distribute_charges_based_on = "Amount"
		for name in [receipt] if isinstance(receipt, str) else receipt:
			voucher.append(
				"purchase_receipts", {"receipt_document_type": "Purchase Receipt", "receipt_document": name}
			)
		voucher.get_items_from_purchase_receipts()
		voucher.append(
			"taxes",
			{
				"description": "Manutention",
				"expense_account": frappe.get_cached_value(
					"Company", self.company, "default_expense_account"
				),
				"account_currency": self.company_currency,
				"exchange_rate": 1,
				"amount": amount,
				"base_amount": amount,
			},
		)
		voucher.insert()
		voucher.submit()
		return voucher

	def received_with_own_charge(self):
		"""100 x 2.5 EUR at 10.8 (2700, 2 kg/unit) received with a valuation charge of 5 EUR (54) on the receipt."""
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		order = self.order()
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
		return dossier

	def set_single(self, doctype, field, value):
		"""A setting changed for one test (no commit), with the cache cleared both ways."""
		previous = frappe.db.get_single_value(doctype, field)
		frappe.db.set_single_value(doctype, field, value)
		frappe.clear_document_cache(doctype, doctype)
		self.addCleanup(frappe.clear_document_cache, doctype, doctype)
		self.addCleanup(frappe.db.set_single_value, doctype, field, previous)


class TestLandedCost(PricingTestCase):
	def test_before_any_receipt_the_estimate_splits_the_estimated_costs(self):
		dossier = self.groupage()
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		# freight 150 by weight 100 / 40 -> 107.14 / 42.86; duties 300 by value 2700 / 540 -> 250 / 50
		self.assertEqual((flt(a.part_frais_estimee), flt(a.cout_revient_estime)), (357.14, 30.5714))
		self.assertEqual((flt(b.part_frais_estimee), flt(b.cout_revient_estime)), (92.86, 63.286))
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (0, 0))
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 100, 2700, 357.14, 30.5714, "Estimé"),
				(ITEM_B, 10, 540, 92.86, 63.286, "Estimé"),
			],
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

	def test_the_posted_figures_add_up_to_erpnexts_valuation(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		rows = frappe.get_all(
			"Purchase Receipt Item",
			filters={"name": ("in", [row.purchase_receipt_item for row in dossier.receptions])},
			fields=["valuation_rate", "stock_qty"],
		)
		posted = flt(sum(flt(row.valuation_rate) * flt(row.stock_qty) for row in rows), 2)
		self.assertEqual(posted, 3781)  # 1875 + 1272 + 634
		self.assertEqual(
			flt(sum(flt(row.valeur_marchandises) + flt(row.frais) for row in dossier.prix), 2), posted
		)
		self.assertEqual(
			flt(
				sum(flt(row.cout_revient_reel) * flt(row.stock_qty) for row in dossier.articles),
				2,
			),
			posted,
		)

	def test_two_order_lines_of_one_item_give_one_costing_row(self):
		dossier = self.two_item_dossier()  # one item: 2700 and 990, 100 kg each
		self.cost_invoice(dossier, ("Fret international", 200), ("Assurance", 36.9))
		self.post_voucher(dossier)
		# the lines got 127.00 and 109.90 (PR 2's test): 2827 / 100 and 1099.9 / 100
		by_line = {row.purchase_order_item: flt(row.cout_revient_reel) for row in dossier.articles}
		euro, dollar = dossier.articles[0].purchase_order_item, dossier.articles[1].purchase_order_item
		self.assertEqual(by_line, {euro: 28.27, dollar: 10.999})
		# the item: (3690 + 236.90) / 200 = 19.6345
		self.assertEqual(self.costing(dossier), [(self.item_code, 200, 3690, 236.9, 19.6345, "Réel")])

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
		dossier = self.received_with_own_charge()
		self.cost_invoice(dossier, ("Fret international", 400))
		self.post_voucher(dossier)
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
		self.assertEqual(
			[(flt(row.frais), flt(row.cout_unitaire), row.source_cout) for row in dossier.prix],
			[(454, 31.54, "Réel")],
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

	def test_a_cost_line_that_cannot_be_split_at_all_is_skipped(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 0, "volume_par_unite": 0})
		frappe.clear_document_cache("Item", self.item_code)
		order = self.order(price=0)  # no value, no weight: no basis for weight nor value
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.append(
			"frais", {"type_frais": "Fret international", "methode": "Poids", "montant_estime": 100}
		)
		dossier.append("frais", {"type_frais": "Droits de douane", "methode": "Valeur", "montant_estime": 50})
		dossier.save()
		self.assertEqual(
			(flt(dossier.articles[0].part_frais_estimee), flt(dossier.articles[0].cout_revient_estime)),
			(0, 0),
		)
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 0, 0, 0, "Estimé")])


class TestActualOnlyWhenComplete(PricingTestCase):
	def test_a_lot_received_after_the_voucher_keeps_the_item_estimated(self):
		dossier = self.receive_groupage(self.groupage(ordered_a=150))
		self.invoice_and_voucher(dossier)
		self.assertEqual([row.source_cout for row in dossier.prix], ["Réel", "Réel"])
		# the Dossier line takes the rest of the order: a third lot of 50 at 10.8 (1350, 50 kg)
		self.line(dossier, self.item_code).qty = 150
		dossier.save()
		(third,) = api.create_receipts(dossier.name)
		frappe.get_doc("Purchase Receipt", third).submit()
		dossier.reload()
		a = self.line(dossier, self.item_code)
		# the larger of two bases. In stock: lots 1 and 2 with the voucher's 225 + 152, lot 3 at 1350
		# (it missed the voucher, hence the hint), 4497. Full: 4120 + freight 140 by weight 60 / 40 /
		# 50 kg (44.21 / 29.48 / 36.84) + duties 331 by value 1650 / 1120 / 1350 (117.20 / 79.55 /
		# 95.89), 4523.17: the full basis wins, what cancelling and finalising again gives
		self.assertEqual((flt(a.part_frais_estimee), flt(a.cout_revient_estime)), (403.17, 30.154467))
		# A: 4523.17 / 150, the estimate. B has every row posted and keeps its figure, but the redo the
		# late lot asks for will move it: "Estimé" too
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 150, 4120, 403.17, 30.154467, "Estimé"),
				(ITEM_B, 10, 540, 94, 63.40, "Estimé"),
			],
		)

	def test_a_cost_invoice_after_the_voucher_is_estimated_until_a_second_voucher_posts_it(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		self.cost_invoice(dossier, ("Droits de douane", 54))  # a customs reassessment
		dossier.reload()
		# duties 385 by value 2770 / 540 -> 322.19 / 62.81, freight 100 / 40
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 100, 2770, 422.19, 31.9219, "Estimé"),
				(ITEM_B, 10, 540, 102.81, 64.281, "Estimé"),
			],
		)
		# the second voucher on the same receipts: 54 by value 1650 / 1120 / 540 -> 26.92 / 18.27 / 8.81
		second = self.post_voucher(dossier)
		self.assertEqual(len(second.items), 3)
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 100, 2770, 422.19, 31.9219, "Réel"),
				(ITEM_B, 10, 540, 102.81, 64.281, "Réel"),
			],
		)

	def test_several_vouchers_on_one_receipt(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()  # 100 x 2.5 EUR at 10.8 = 2700, one receipt
		self.cost_invoice(dossier, ("Fret international", 400))
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 400, 31.0, "Réel")])
		self.cost_invoice(dossier, ("Assurance", 45.5))
		self.post_voucher(dossier)
		# (2700 + 400 + 45.50) / 100
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 445.5, 31.455, "Réel")])
		self.assertEqual(flt(dossier.articles[0].cout_revient_reel), 31.455)

	def test_a_credit_note_netted_in_a_voucher(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()  # 2700
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		self.post_voucher(dossier)
		self.credit_note(invoice, 0.25)  # 100 back: not posted yet, so estimated
		dossier.reload()
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 300, 30.0, "Estimé")])
		# freight 150 - 100 = 50 and insurance 50 in the next voucher
		self.cost_invoice(dossier, ("Fret international", 150), ("Assurance", 50))
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 500, 32.0, "Réel")])


class TestActualRule(PricingTestCase):
	"""Réel: every received row is listed by every submitted voucher of the Dossier, and no cost is pending."""

	def test_a_lot_received_after_the_first_voucher_stays_estimated_after_the_second(self):
		dossier = self.receive_groupage(self.groupage(ordered_a=150))
		self.invoice_and_voucher(dossier)
		self.line(dossier, self.item_code).qty = 150
		dossier.save()
		(third,) = api.create_receipts(dossier.name)  # 50 at 10.8 (1350, 50 kg)
		frappe.get_doc("Purchase Receipt", third).submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Droits de douane", 54))
		second = self.post_voucher(dossier)
		self.assertEqual(len(second.items), 4)  # the third lot is in the second voucher only
		# 54 by value over 1650 / 1120 / 1350 / 540 -> 19.12 / 12.98 / 15.64 / 6.26
		# A in stock: 4497 + 47.74 = 4544.74 (lot 3 missed the first voucher's costs). Full: 4120 +
		# freight 110.53 + duties 385 by value 136.32 / 92.53 / 111.54, 4570.92: the full basis wins
		# B, posted: 94 + 6.26, "Estimé" while lot 3 is not covered by the first voucher
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 150, 4120, 450.92, 30.4728, "Estimé"),
				(ITEM_B, 10, 540, 100.26, 64.026, "Estimé"),
			],
		)

	def test_a_line_with_a_lot_not_covered_shows_no_actual_figures(self):
		dossier = self.receive_groupage(self.groupage(ordered_a=150))
		self.invoice_and_voucher(dossier)
		a = self.line(dossier, self.item_code)
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (377, 31.47))
		a.qty = 150
		dossier.save()
		(third,) = api.create_receipts(dossier.name)
		frappe.get_doc("Purchase Receipt", third).submit()
		dossier.reload()
		# the third lot got none of the first voucher's costs: A's line shows no actual figures
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (0, 0))
		self.assertEqual((flt(b.part_frais_reelle), flt(b.cout_revient_reel)), (94, 63.40))

	def test_an_expected_cost_alone_holding_the_items_says_so(self):
		dossier = self.groupage()
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 30})
		dossier.save()
		dossier = self.receive_groupage(dossier)
		self.assertEqual([row.get("remarque") for row in dossier.prix], [None, None])  # no voucher yet
		self.invoice_and_voucher(dossier)  # freight and duties posted, insurance expected
		hint = "Un frais estimé n'a pas encore de facture : mettez son estimation à 0 s'il ne viendra pas."
		self.assertEqual([row.get("remarque") for row in dossier.prix], [hint, hint])
		self.cost_invoice(dossier, ("Assurance", 30))  # invoiced, not posted yet: another reason
		dossier.reload()
		self.assertEqual([row.get("remarque") for row in dossier.prix], [None, None])
		self.post_voucher(dossier)
		self.assertEqual(
			[(row.source_cout, row.get("remarque")) for row in dossier.prix], [("Réel", None)] * 2
		)

	def test_the_late_lot_hint_goes_before_the_expected_cost_hint_on_every_item(self):
		dossier = self.groupage(ordered_a=150)
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 30})
		dossier.save()
		dossier = self.receive_groupage(dossier)
		self.invoice_and_voucher(dossier)
		self.line(dossier, self.item_code).qty = 150
		dossier.save()
		(third,) = api.create_receipts(dossier.name)
		frappe.get_doc("Purchase Receipt", third).submit()
		dossier.reload()
		# the late lot holds every item, B too: the redo comes first, the expected insurance after
		late = "Un lot reçu après le bon de coût d'achat n'a pas reçu tous les frais : annulez les bons et finalisez à nouveau."
		self.assertEqual(
			[(row.item_code, row.get("remarque")) for row in dossier.prix],
			[(self.item_code, late), (ITEM_B, late)],
		)

	def test_a_lot_not_covered_by_every_voucher_shows_how_to_fix_it(self):
		dossier = self.receive_groupage(self.groupage(ordered_a=150))
		voucher = self.invoice_and_voucher(dossier)
		self.assertEqual([row.get("remarque") for row in dossier.prix], [None, None])
		self.line(dossier, self.item_code).qty = 150
		dossier.save()
		(third,) = api.create_receipts(dossier.name)
		frappe.get_doc("Purchase Receipt", third).submit()
		dossier.reload()
		# every item is held: the redo moves B's figure too (63.40 -> 60.783). B keeps its figure
		hint = "Un lot reçu après le bon de coût d'achat n'a pas reçu tous les frais : annulez les bons et finalisez à nouveau."
		self.assertEqual(
			[
				(row.item_code, row.source_cout, flt(row.cout_unitaire), row.get("remarque"))
				for row in dossier.prix
			],
			[(self.item_code, "Estimé", 30.154467, hint), (ITEM_B, "Estimé", 63.40, hint)],
		)
		voucher.cancel()
		dossier.reload()
		self.post_voucher(dossier)
		self.assertEqual(
			[
				(row.item_code, row.source_cout, flt(row.cout_unitaire), row.get("remarque"))
				for row in dossier.prix
			],
			[(self.item_code, "Réel", 30.154467, None), (ITEM_B, "Réel", 60.783, None)],
		)

	def test_an_expected_cost_not_invoiced_yet_keeps_the_items_estimated(self):
		dossier = self.groupage()
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 30})  # by value
		dossier.save()
		dossier = self.receive_groupage(dossier)
		self.invoice_and_voucher(dossier)  # freight and duties posted, insurance expected
		# insurance 30 by value 2770 / 540 -> 25.11 / 4.89 on top of 377 / 94
		figures = [(self.item_code, 100, 2770, 402.11, 31.7211), (ITEM_B, 10, 540, 98.89, 63.889)]
		self.assertEqual(self.costing(dossier), [(*row, "Estimé") for row in figures])
		self.cost_invoice(dossier, ("Assurance", 30))
		self.post_voucher(dossier)  # 30 by value over 1650 / 1120 / 540 -> 14.96 / 10.15 / 4.89
		self.assertEqual(self.costing(dossier), [(*row, "Réel") for row in figures])

	def test_an_expected_cost_set_to_zero_no_longer_holds_the_items(self):
		dossier = self.groupage()
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 30})
		dossier.save()
		dossier = self.receive_groupage(dossier)
		self.invoice_and_voucher(dossier)
		self.assertEqual([row.source_cout for row in dossier.prix], ["Estimé", "Estimé"])
		next(row for row in dossier.frais if row.type_frais == "Assurance").montant_estime = 0
		dossier.save()
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 377, 31.47, "Réel"), (ITEM_B, 10, 540, 94, 63.40, "Réel")],
		)

	def test_a_row_with_a_zero_share_is_listed_by_the_voucher_and_counts_as_covered(self):
		dossier = self.receive_groupage(self.groupage(estimates=False, weight_b=0))
		self.cost_invoice(dossier, ("Fret international", 140))  # by weight: 60 / 40 / 0 kg
		voucher = self.post_voucher(dossier)
		self.assertEqual(
			sorted((row.item_code, flt(row.applicable_charges)) for row in voucher.items),
			sorted([(self.item_code, 84), (self.item_code, 56), (ITEM_B, 0)]),
		)
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 140, 29.1, "Réel"), (ITEM_B, 10, 540, 0, 54, "Réel")],
		)


class TestOtherVouchers(PricingTestCase):
	def test_a_voucher_outside_the_dossier_refreshes_its_costing(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		voucher = self.manual_voucher(self.lot(dossier, 60), 100)
		dossier.reload()  # no save by hand
		# lot 1: 165 + 100; A: (2770 + 477) / 100. Every row is still listed by every voucher of the
		# Dossier and nothing is pending, so A stays "Réel"
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 477, 32.47, "Réel"), (ITEM_B, 10, 540, 94, 63.40, "Réel")],
		)
		voucher.cancel()
		dossier.reload()
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2770, 377, 31.47, "Réel"))

	def test_a_voucher_outside_the_dossier_before_its_own_leaves_the_estimate(self):
		dossier = self.receive_groupage(self.groupage())
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		# on every receipt row of the Dossier: counting it as covering would make the rows "Réel"
		voucher = self.manual_voucher(sorted({row.purchase_receipt for row in dossier.receptions}), 100)
		self.assertEqual(
			sorted(row.purchase_receipt_item for row in voucher.items),
			sorted(row.purchase_receipt_item for row in dossier.receptions),
		)
		dossier.reload()
		# no voucher of the Dossier lists any row yet: still estimated, on what is in stock. The 100 by
		# amount 1650 / 1120 / 540 -> 49.85 / 33.84 / 16.31 is in it, plus the 471 not posted yet:
		# A (2770 + 83.69 + 377) / 100, B (540 + 16.31 + 94) / 10
		self.assertEqual(
			[(row.source_cout, flt(row.cout_unitaire)) for row in dossier.prix],
			[("Estimé", 32.3069), ("Estimé", 65.031)],
		)

	def test_a_voucher_on_a_receipt_of_no_dossier_saves_no_dossier(self):
		receipt = self.receipt_outside_any_dossier()
		with patch.object(costs, "refresh_costs") as refresh:
			self.manual_voucher(receipt.name, 50)
		refresh.assert_not_called()


class TestGoodsInvoice(PricingTestCase):
	def test_a_goods_invoice_at_another_rate_updates_the_unit_cost(self):
		self.set_single("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 1)
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		# 60 x 2.5 EUR at 11.5 = 1725, 75 more than the receipt's 1650
		invoice = self.goods_invoice(receipt=self.lot(dossier, 60))
		dossier.reload()  # no save by hand
		# lot 1: (1650 + 75 + 225) / 60 = 32.50; A: (1950 + 1272) / 100
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2845, 377, 32.22, "Réel"))
		self.assertEqual(flt(self.line(dossier, self.item_code).cout_revient_reel), 32.22)
		invoice.cancel()
		dossier.reload()
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2770, 377, 31.47, "Réel"))

	def test_a_goods_invoice_made_from_the_order_refreshes_the_dossier(self):
		self.set_single("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 1)
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		# order lines only (no receipt line): 100 x 2.5 EUR at 11.5 = 2875, spread over the lots by
		# quantity: 1725 for lot 1 (75 more) and 1150 for lot 2 (30 more)
		invoice = self.goods_invoice(order=self.line(dossier, self.item_code).purchase_order)
		self.assertFalse(any(row.get("pr_detail") for row in invoice.items))
		dossier.reload()
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2875, 377, 32.52, "Réel"))

	def test_a_goods_invoice_with_the_invoice_rate_setting_off_saves_no_dossier(self):
		self.set_single("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 0)
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		invoice = self.goods_invoice(receipt=self.lot(dossier, 60), submit=False)
		with patch.object(costs, "refresh_costs") as refresh:
			invoice.submit()
		refresh.assert_not_called()
		dossier.reload()
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2770, 377, 31.47, "Réel"))

	def test_a_goods_invoice_for_a_receipt_of_no_dossier_saves_no_dossier(self):
		self.set_single("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 1)
		receipt = self.receipt_outside_any_dossier()
		invoice = self.goods_invoice(receipt=receipt.name, submit=False)
		with patch.object(costs, "refresh_costs") as refresh:
			invoice.submit()
		refresh.assert_not_called()

	def test_a_goods_invoice_on_a_closed_dossier_refreshes_its_figures(self):
		self.set_single("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 1)
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		api.close_dossier(dossier.name)
		self.goods_invoice(receipt=self.lot(dossier, 60))
		dossier.reload()
		self.assertEqual(dossier.status, "Clôturé")
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2845, 377, 32.22, "Réel"))


class TestRefreshes(PricingTestCase):
	def test_refreshing_the_costs_locks_the_dossier(self):
		dossier = self.received_dossier()
		real_get_doc = frappe.get_doc
		loads = []

		def spy(*args, **kwargs):
			if args[:1] == ("Dossier Importation",):
				loads.append((args[1], bool(kwargs.get("for_update"))))
			return real_get_doc(*args, **kwargs)

		with patch.object(frappe, "get_doc", spy):
			costs.refresh_costs(dossier.name)
		# the first load takes the row lock (the save's own reload of the saved version comes after)
		self.assertEqual(loads[0], (dossier.name, True))

	def test_a_voucher_cancelled_amended_and_submitted_again_gives_the_same_figures(self):
		dossier = self.receive_groupage(self.groupage())
		voucher = self.invoice_and_voucher(dossier)
		voucher.cancel()
		amended = frappe.copy_doc(voucher)
		amended.docstatus = 0
		amended.amended_from = voucher.name
		amended.insert()
		amended.submit()
		dossier.reload()
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 377, 31.47, "Réel"), (ITEM_B, 10, 540, 94, 63.40, "Réel")],
		)

	def test_cancelling_a_receipt_refreshes_the_costing(self):
		dossier = self.receive_groupage(self.groupage())
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		frappe.get_doc("Purchase Receipt", self.lot(dossier, 40)).cancel()
		dossier.reload()
		# A: lot 1 (1650) and 40 still to come at lot 1's rate (1100); freight 100 / 40 by weight,
		# duties 331 by value 2750 / 540 -> 276.67 / 54.33
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 100, 2750, 376.67, 31.2667, "Estimé"),
				(ITEM_B, 10, 540, 94.33, 63.433, "Estimé"),
			],
		)

	def test_a_rejected_quantity_leaves_the_accepted_figures(self):
		# both settings: Buying Settings clears the valuation of rejected material unless it is billed
		self.set_single("Buying Settings", "bill_for_rejected_quantity_in_purchase_invoice", 1)
		self.set_single("Buying Settings", "set_valuation_rate_for_rejected_materials", 1)
		self.set_single("Stock Settings", "over_delivery_receipt_allowance", 10)
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		rejected = f"_Test DI Rejected - {abbr}"
		if not frappe.db.exists("Warehouse", rejected):
			frappe.get_doc(
				{"doctype": "Warehouse", "warehouse_name": "_Test DI Rejected", "company": self.company}
			).insert(ignore_permissions=True)
		order = self.order()  # 100 x 2.5 EUR at 10.8 = 2700
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		receipt.items[0].rejected_qty = 10
		receipt.items[0].received_qty = 110
		receipt.items[0].rejected_warehouse = rejected
		receipt.save()
		receipt.submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Fret international", 400))
		self.post_voucher(dossier)
		# a receipt bills its accepted quantity only: its net amount, its own charges and the voucher's
		# share are all on the 100 accepted units, valued at (2700 + 400) / 100
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 400, 31.0, "Réel")])
		row = frappe.db.get_value(
			"Purchase Receipt Item",
			dossier.receptions[0].purchase_receipt_item,
			["valuation_rate", "stock_qty"],
			as_dict=True,
		)
		self.assertEqual(flt(flt(row.valuation_rate) * flt(row.stock_qty), 2), 3100)


class TestPrecisionAndRows(PricingTestCase):
	def test_a_unit_cost_is_kept_to_six_decimals(self):
		# 1000 units at 0.04 in the company currency (40.00) and 5.10 of insurance
		order = make_order(
			self.forwarder, self.company_currency, 1, 1000, 0.04, self.item_code, self.warehouse, self.company
		)
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0]).submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Assurance", 5.10))
		dossier.reload()
		self.assertEqual(flt(dossier.articles[0].cout_revient_estime), 0.0451)
		self.post_voucher(dossier)
		self.assertEqual(flt(dossier.articles[0].cout_revient_reel), 0.0451)
		self.assertEqual(self.costing(dossier), [(self.item_code, 1000, 40, 5.1, 0.0451, "Réel")])

	def test_saving_twice_keeps_the_costing_rows_and_adds_no_version(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		dossier.save()
		names = [row.name for row in dossier.prix]
		versions = frappe.db.count("Version", {"ref_doctype": "Dossier Importation", "docname": dossier.name})
		dossier.reload()
		dossier.save()
		dossier.reload()
		self.assertEqual([row.name for row in dossier.prix], names)
		self.assertEqual(
			frappe.db.count("Version", {"ref_doctype": "Dossier Importation", "docname": dossier.name}),
			versions,
		)

	def test_one_item_on_two_order_lines_at_two_units(self):
		if not frappe.db.exists("UOM", CARTON):
			frappe.get_doc({"doctype": "UOM", "uom_name": CARTON}).insert(ignore_permissions=True)
		item = frappe.get_doc("Item", self.item_code)
		if not any(row.uom == CARTON for row in item.uoms):
			item.append("uoms", {"uom": CARTON, "conversion_factor": 10})
			item.save(ignore_permissions=True)
		cartons = frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"supplier": self.supplier_a,
				"company": self.company,
				"currency": "EUR",
				"conversion_rate": 10.8,
				"schedule_date": add_days(nowdate(), 10),
				"items": [
					{
						"item_code": self.item_code,
						"qty": 5,
						"uom": CARTON,
						"conversion_factor": 10,
						"rate": 20,  # 5 cartons x 20 EUR at 10.8 = 1080, 50 units
						"warehouse": self.warehouse,
						"schedule_date": add_days(nowdate(), 10),
					}
				],
			}
		).insert()
		cartons.submit()
		units = self.order(qty=100, price=2.5)  # 2700, 100 units
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [cartons.items[0].name, units.items[0].name])
		dossier.reload()
		# 3780 / 150 units
		self.assertEqual(self.costing(dossier), [(self.item_code, 150, 3780, 0, 25.2, "Estimé")])
		for name in api.create_receipts(dossier.name):
			frappe.get_doc("Purchase Receipt", name).submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Assurance", 378))  # by value: 108 and 270
		self.post_voucher(dossier)
		by_line = {row.uom: flt(row.cout_revient_reel) for row in dossier.articles}
		self.assertEqual(by_line[CARTON], 23.76)  # (1080 + 108) / 50
		self.assertEqual(self.costing(dossier), [(self.item_code, 150, 3780, 378, 27.72, "Réel")])

	def test_a_user_save_cannot_forge_the_costing(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		self.line(dossier, self.item_code).cout_revient_reel = 999
		self.line(dossier, self.item_code).part_frais_reelle = 1
		dossier.prix[0].cout_unitaire = 1
		dossier.prix[0].source_cout = "Estimé"
		dossier.append("prix", {"item_code": "_Test DI Freight", "cout_unitaire": 5, "source_cout": "Réel"})
		dossier.save()
		dossier.reload()
		self.assertEqual(
			(
				flt(self.line(dossier, self.item_code).part_frais_reelle),
				flt(self.line(dossier, self.item_code).cout_revient_reel),
			),
			(377, 31.47),
		)
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 377, 31.47, "Réel"), (ITEM_B, 10, 540, 94, 63.40, "Réel")],
		)


class TestCostedItems(PricingTestCase):
	def test_a_held_fixed_asset_line_takes_no_share_and_has_no_costing_row(self):
		dossier = self.receive_groupage(self.groupage())
		# B becomes a fixed asset after its receipt (an item card changed later, as PR 2's tests do)
		frappe.db.set_value("Item", ITEM_B, "is_fixed_asset", 1)
		frappe.clear_document_cache("Item", ITEM_B)
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		dossier.reload()
		b = self.line(dossier, ITEM_B)
		self.assertEqual((flt(b.part_frais_estimee), flt(b.cout_revient_estime)), (0, 0))
		# A takes every cost: (2770 + 471) / 100
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2770, 471, 32.41, "Estimé")])
		voucher = self.post_voucher(dossier)
		self.assertEqual({row.item_code for row in voucher.items}, {self.item_code})
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2770, 471, 32.41, "Réel")])

	def test_an_over_received_line_is_divided_by_the_received_quantity(self):
		self.set_single("Stock Settings", "over_delivery_receipt_allowance", 10)
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		order = self.order()  # 100 x 2.5 EUR at 10.8
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		receipt.items[0].qty = receipt.items[0].received_qty = 105
		receipt.save()
		receipt.submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Assurance", 140))
		dossier.reload()
		# 105 x 27 = 2835 received: (2835 + 140) / 105
		self.assertEqual(flt(dossier.articles[0].cout_revient_estime), 28.333333)
		self.assertEqual(self.costing(dossier), [(self.item_code, 105, 2835, 140, 28.333333, "Estimé")])
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier), [(self.item_code, 105, 2835, 140, 28.333333, "Réel")])


class PriceTestCase(PricingTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.clear_document_cache, "Trade Import Settings", "Trade Import Settings")
		# the client price rules (client_prices) of a tenant site are tested on their own
		for field, value in (
			("role_prix_standard", None),
			("prix_client_date_fin_obligatoire", 0),
			("duree_max_prix_client", 0),
			("role_vente_sous_prix_liste", None),
		):
			self.set_single("Trade Import Settings", field, value)

	def price_list(self, name="_Test DI Vente", currency=None, selling=1, buying=0):
		if not frappe.db.exists("Price List", name):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": name,
					"currency": currency or self.company_currency,
					"selling": selling,
					"buying": buying,
					"enabled": 1,
				}
			).insert(ignore_permissions=True)
		return name

	def item_price(self, item_code, price_list, rate, **fields):
		return frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": item_code,
				"price_list": price_list,
				"uom": frappe.db.get_value("Item", item_code, "stock_uom"),
				"price_list_rate": rate,
				**fields,
			}
		).insert(ignore_permissions=True)

	def priced_groupage(self):
		"""The worked example with a 25 % markup on the selling list, received and finalised."""
		dossier = self.groupage()
		dossier.liste_prix = self.price_list()
		dossier.taux_marge = 25
		dossier.save()
		self.receive_groupage(dossier)
		self.invoice_and_voucher(dossier)
		return dossier

	def update_prices(self, dossier, prices):
		"""The update as the dialog sends it, with the Dossier's `modified` read just before."""
		return api.update_prices(
			dossier, prices, str(frappe.db.get_value("Dossier Importation", dossier, "modified"))
		)

	def prices_of(self, price_list, item_code):
		return frappe.get_all(
			"Item Price", filters={"price_list": price_list, "item_code": item_code}, pluck="price_list_rate"
		)


class TestPricingInputs(PriceTestCase):
	def test_a_new_dossier_takes_the_settings_defaults(self):
		selling = self.price_list()
		frappe.db.set_single_value(
			"Trade Import Settings", {"taux_marge_defaut": 25, "liste_prix_vente_defaut": selling}
		)
		frappe.clear_document_cache("Trade Import Settings", "Trade Import Settings")
		new = self.dossier()
		self.assertEqual((flt(new.taux_marge), new.liste_prix), (25, selling))
		self.assertEqual(flt(self.dossier(taux_marge=10).taux_marge), 10)  # a typed rate is kept

	def test_a_default_list_in_another_currency_is_not_applied(self):
		foreign = self.price_list("_Test DI Vente EUR", currency="EUR")
		frappe.db.set_single_value("Trade Import Settings", "liste_prix_vente_defaut", foreign)
		frappe.clear_document_cache("Trade Import Settings", "Trade Import Settings")
		self.assertFalse(self.dossier().liste_prix)

	def test_a_list_in_another_currency_is_refused(self):
		dossier = self.groupage()
		dossier.liste_prix = self.price_list("_Test DI Vente EUR", currency="EUR")
		with self.assertRaisesRegex(frappe.ValidationError, "devise de la société"):
			dossier.save()

	def test_a_buying_list_is_refused(self):
		dossier = self.groupage()
		dossier.liste_prix = self.price_list("_Test DI Achat", selling=0, buying=1)
		with self.assertRaisesRegex(frappe.ValidationError, "liste de vente"):
			dossier.save()

	def test_a_disabled_list_is_refused(self):
		dossier = self.groupage()
		dossier.liste_prix = self.price_list()
		frappe.db.set_value("Price List", dossier.liste_prix, "enabled", 0)
		with self.assertRaisesRegex(frappe.ValidationError, "désactivée"):
			dossier.save()

	def test_a_list_disabled_later_does_not_block_the_other_edits(self):
		dossier = self.groupage()
		dossier.liste_prix = self.price_list()
		dossier.save()
		frappe.db.set_value("Price List", dossier.liste_prix, "enabled", 0)
		dossier.reload()
		dossier.remarques = "Arrivée retardée"
		dossier.save()
		self.assertEqual(
			frappe.db.get_value("Dossier Importation", dossier.name, "remarques"), "Arrivée retardée"
		)

	def test_a_negative_markup_is_refused(self):
		dossier = self.groupage()
		dossier.taux_marge = -5
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			dossier.save()

	def test_the_settings_refuse_a_negative_markup_or_a_buying_list(self):
		# validate() alone: saving the settings would also create payable accounts (on_update)
		settings = frappe.get_single("Trade Import Settings")
		settings.taux_marge_defaut = -1
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			settings.validate()
		settings.taux_marge_defaut = 25
		settings.liste_prix_vente_defaut = self.price_list("_Test DI Achat", selling=0, buying=1)
		with self.assertRaisesRegex(frappe.ValidationError, "liste de vente"):
			settings.validate()


class TestSuggestedPrices(PriceTestCase):
	def test_the_estimate_gives_a_first_suggestion(self):
		dossier = self.groupage()
		dossier.liste_prix, dossier.taux_marge = self.price_list(), 25
		dossier.save()
		# 30.5714 x 1.25 = 38.21425; 63.286 x 1.25 = 79.1075: only the result is rounded
		self.assertEqual([flt(row.prix_suggere) for row in dossier.prix], [38.21, 79.11])

	def test_the_actual_cost_gives_the_final_suggestion(self):
		dossier = self.priced_groupage()
		self.assertEqual([row.source_cout for row in dossier.prix], ["Réel", "Réel"])
		self.assertEqual([flt(row.prix_suggere) for row in dossier.prix], [39.34, 79.25])

	def test_no_markup_suggests_the_unit_cost(self):
		dossier = self.groupage()
		self.assertEqual([flt(row.prix_suggere) for row in dossier.prix], [30.57, 63.29])

	def test_the_current_price_is_the_one_in_force_today_on_the_dossier_list(self):
		selling = self.price_list()
		self.item_price(self.item_code, selling, 35)
		self.item_price(self.item_code, selling, 99, valid_from=add_days(nowdate(), 10))
		self.item_price(self.item_code, self.price_list("_Test DI Vente 2"), 50)
		dossier = self.groupage()
		self.assertEqual([flt(row.prix_actuel) for row in dossier.prix], [0, 0])  # no list yet
		dossier.liste_prix = selling
		dossier.save()
		self.assertEqual([flt(row.prix_actuel) for row in dossier.prix], [35, 0])

	def test_a_customer_price_is_not_the_current_price(self):
		selling = self.price_list()
		customer = "_Test DI Customer"
		if not frappe.db.exists("Customer", customer):
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": customer,
					"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
					"territory": frappe.db.get_value("Territory", {"is_group": 0}, "name"),
				}
			).insert(ignore_permissions=True)
		self.item_price(self.item_code, selling, 30, customer=customer)
		dossier = self.groupage()
		dossier.liste_prix = selling
		dossier.save()
		self.assertEqual(flt(dossier.prix[0].prix_actuel), 0)


class TestPriceUpdate(PriceTestCase):
	def test_only_the_ticked_rows_are_written(self):
		dossier = self.priced_groupage()
		result = self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual((len(result["item_prices"]), result["warnings"]), (1, {}))
		self.assertEqual(self.prices_of("_Test DI Vente", self.item_code), [39.34])
		self.assertEqual(self.prices_of("_Test DI Vente", ITEM_B), [])
		dossier.reload()
		self.assertEqual(flt(dossier.prix[0].prix_actuel), 39.34)

	def test_an_edited_value_updates_the_same_item_price(self):
		dossier = self.priced_groupage()
		first = self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		second = self.update_prices(dossier.name, frappe.as_json([{"item_code": self.item_code, "rate": 40}]))
		self.assertEqual(first["item_prices"], second["item_prices"])
		self.assertEqual(self.prices_of("_Test DI Vente", self.item_code), [40])

	def test_nothing_is_written_on_its_own(self):
		self.priced_groupage()  # receipts, invoice and voucher submitted
		self.assertEqual(frappe.db.count("Item Price", {"price_list": "_Test DI Vente"}), 0)

	def test_an_estimated_row_is_written_when_ticked(self):
		dossier = self.groupage()
		dossier.liste_prix, dossier.taux_marge = self.price_list(), 25
		dossier.save()
		self.assertEqual(dossier.prix[1].source_cout, "Estimé")
		self.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.11}])
		self.assertEqual(self.prices_of("_Test DI Vente", ITEM_B), [79.11])

	def test_a_closed_dossier_updates_its_prices_and_stays_closed(self):
		dossier = self.priced_groupage()
		api.close_dossier(dossier.name)
		self.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.25}])
		dossier.reload()
		self.assertEqual((dossier.status, flt(dossier.prix[1].prix_actuel)), ("Clôturé", 79.25))

	def test_a_list_in_another_currency_is_refused_at_update(self):
		dossier = self.priced_groupage()
		frappe.db.set_value(
			"Dossier Importation",
			dossier.name,
			"liste_prix",
			self.price_list("_Test DI Vente EUR", currency="EUR"),
		)
		with self.assertRaisesRegex(frappe.ValidationError, "devise de la société"):
			self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])

	def test_what_the_update_refuses(self):
		dossier = self.priced_groupage()
		with self.assertRaisesRegex(frappe.ValidationError, "Cochez"):
			self.update_prices(dossier.name, [])
		with self.assertRaisesRegex(frappe.ValidationError, "pas dans ce dossier"):
			self.update_prices(dossier.name, [{"item_code": "_Test DI Freight", "rate": 10}])
		with self.assertRaisesRegex(frappe.ValidationError, "supérieur à zéro"):
			self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 0}])
		self.assertEqual(frappe.db.count("Item Price", {"price_list": "_Test DI Vente"}), 0)

	def test_a_dossier_without_a_list_is_refused(self):
		dossier = self.receive_groupage(self.groupage())
		with self.assertRaisesRegex(frappe.ValidationError, "liste de prix de vente du dossier"):
			self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])

	def test_an_import_manager_updates_prices_without_item_price_rights(self):
		dossier = self.priced_groupage()
		user = make_user("_test_di_import@example.com", "Responsable Import", case=self)
		self.assertFalse(frappe.has_permission("Item Price", "create", user=user))
		with as_user(user):
			(name,) = self.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.25}])["item_prices"]
		self.assertEqual(frappe.db.get_value("Item Price", name, ["owner", "price_list_rate"]), (user, 79.25))

	def test_a_user_who_manages_prices_writes_with_their_own_rights(self):
		dossier = self.priced_groupage()
		other = self.price_list("_Test DI Vente 2")
		user = make_user(
			"_test_di_price_manager@example.com", "Purchase User", "Sales Master Manager", case=self
		)
		permission = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Price List",
				"for_value": other,
				"apply_to_all_doctypes": 0,
				"applicable_for": "Item Price",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", permission.name, force=True)
		self.addCleanup(frappe.clear_cache, user=user)
		frappe.clear_cache(user=user)
		self.assertTrue(frappe.has_permission("Item Price", "create", user=user))
		self.assertTrue(frappe.has_permission("Dossier Importation", "read", doc=dossier.name, user=user))
		with as_user(user), self.assertRaises(frappe.PermissionError):
			self.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.25}])
		self.assertEqual(frappe.db.count("Item Price", {"price_list": "_Test DI Vente"}), 0)

	def test_a_user_restricted_to_another_list_cannot_update_a_price_on_the_dossiers_list(self):
		dossier = self.priced_groupage()
		price = self.item_price(self.item_code, dossier.liste_prix, 35)
		user = make_user(
			"_test_di_price_writer@example.com", "Purchase User", "Sales Master Manager", case=self
		)
		permission = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Price List",
				"for_value": self.price_list("_Test DI Vente 2"),
				"apply_to_all_doctypes": 0,
				"applicable_for": "Item Price",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", permission.name, force=True)
		self.addCleanup(frappe.clear_cache, user=user)
		frappe.clear_cache(user=user)
		with as_user(user), self.assertRaises(frappe.PermissionError):
			self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(frappe.db.get_value("Item Price", price.name, "price_list_rate"), 35)

	def test_a_purchase_manager_cannot_update_prices(self):
		dossier = self.priced_groupage()
		with as_user(make_user("_test_di_purchase_manager@example.com", "Purchase Manager", case=self)):
			with self.assertRaises(frappe.PermissionError):
				self.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.25}])
		self.assertEqual(frappe.db.count("Item Price", {"price_list": "_Test DI Vente"}), 0)


class TestWhichItemPrice(PriceTestCase):
	"""The update rewrites the open-ended price in force today for the stock unit, else adds one from today."""

	def refreshed(self, dossier):
		dossier.reload()
		dossier.save()
		return dossier

	def test_an_expired_price_does_not_block_the_update(self):
		dossier = self.priced_groupage()
		expired = self.item_price(
			self.item_code,
			dossier.liste_prix,
			30,
			valid_from=add_days(nowdate(), -30),
			valid_upto=add_days(nowdate(), -1),
		)
		frappe.db.set_value("Item Price", expired.name, "valid_from", None)  # open from the start
		self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(frappe.db.get_value("Item Price", expired.name, "price_list_rate"), 30)
		new = frappe.get_all(
			"Item Price",
			filters={
				"price_list": dossier.liste_prix,
				"item_code": self.item_code,
				"name": ("!=", expired.name),
			},
			fields=["price_list_rate", "valid_from", "valid_upto"],
		)
		self.assertEqual(
			[(flt(row.price_list_rate), str(row.valid_from), row.valid_upto) for row in new],
			[(39.34, nowdate(), None)],
		)

	def test_a_base_price_is_updated_and_a_dated_promotion_left_alone(self):
		dossier = self.priced_groupage()
		base = self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=add_days(nowdate(), -30))
		promotion = self.item_price(
			self.item_code,
			dossier.liste_prix,
			30,
			valid_from=add_days(nowdate(), -2),
			valid_upto=add_days(nowdate(), 5),
		)
		# a sale gets the promotion today: the price ERPNext picks, the latest valid_from
		self.assertEqual(flt(self.refreshed(dossier).prix[0].prix_actuel), 30)
		self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(frappe.db.get_value("Item Price", base.name, "price_list_rate"), 39.34)
		self.assertEqual(
			frappe.db.get_value("Item Price", promotion.name, ["price_list_rate", "valid_upto"]),
			(30, frappe.utils.getdate(add_days(nowdate(), 5))),
		)
		self.assertEqual(len(self.prices_of(dossier.liste_prix, self.item_code)), 2)

	def test_an_item_price_without_a_unit_counts_as_the_stock_unit(self):
		dossier = self.priced_groupage()
		price = self.item_price(self.item_code, dossier.liste_prix, 35)
		frappe.db.set_value("Item Price", price.name, "uom", None)
		self.assertEqual(flt(self.refreshed(dossier).prix[0].prix_actuel), 35)
		self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(self.prices_of(dossier.liste_prix, self.item_code), [39.34])
		self.assertEqual(frappe.db.get_value("Item Price", price.name, "price_list_rate"), 39.34)


class TestDatedPrices(PriceTestCase):
	"""A dated price the update must neither end nor hide without saying so."""

	def promotion(self, dossier, days_from=-2, days_to=5, rate=30):
		return self.item_price(
			self.item_code,
			dossier.liste_prix,
			rate,
			valid_from=add_days(nowdate(), days_from),
			valid_upto=add_days(nowdate(), days_to),
		)

	def update(self, dossier):
		return self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])

	def test_a_promotion_in_force_without_a_base_price_is_not_ended(self):
		dossier = self.priced_groupage()
		promotion = self.promotion(dossier)
		result = self.update(dossier)
		(new,) = result["item_prices"]
		self.assertEqual(
			frappe.db.get_value("Item Price", new, ["price_list_rate", "valid_from"]),
			(39.34, frappe.utils.getdate(add_days(nowdate(), 6))),
		)
		self.assertEqual(
			frappe.db.get_value("Item Price", promotion.name, ["price_list_rate", "valid_upto"]),
			(30, frappe.utils.getdate(add_days(nowdate(), 5))),
		)
		end = frappe.utils.formatdate(add_days(nowdate(), 5))
		start = frappe.utils.formatdate(add_days(nowdate(), 6))
		self.assertEqual(
			result["warnings"][self.item_code],
			f"Une promotion est en cours jusqu'au {end} : le nouveau prix s'applique à partir du {start}.",
		)

	def test_a_base_price_updated_under_a_promotion_in_force_warns(self):
		dossier = self.priced_groupage()
		self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=add_days(nowdate(), -30))
		self.promotion(dossier)
		result = self.update(dossier)
		end = frappe.utils.formatdate(add_days(nowdate(), 5))
		self.assertEqual(result["warnings"][self.item_code], f"Un prix daté prime jusqu'au {end}.")

	def test_a_base_price_updated_before_a_future_dated_price_warns(self):
		dossier = self.priced_groupage()
		self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=add_days(nowdate(), -30))
		self.item_price(self.item_code, dossier.liste_prix, 45, valid_from=add_days(nowdate(), 10))
		result = self.update(dossier)
		start = frappe.utils.formatdate(add_days(nowdate(), 10))
		self.assertEqual(result["warnings"][self.item_code], f"Un prix daté le remplace à partir du {start}.")

	def test_the_dialog_warns_of_a_promotion_in_force_without_a_base_price(self):
		dossier = self.priced_groupage()
		self.promotion(dossier)
		end = frappe.utils.formatdate(add_days(nowdate(), 5))
		start = frappe.utils.formatdate(add_days(nowdate(), 6))
		self.assertEqual(
			api.get_price_dialog(dossier.name)["warnings"],
			{
				self.item_code: f"Une promotion est en cours jusqu'au {end} : le nouveau prix s'applique à partir du {start}."
			},
		)

	def test_the_dialog_warns_of_a_dated_price_that_wins_or_starts_later(self):
		dossier = self.priced_groupage()
		self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=add_days(nowdate(), -30))
		self.promotion(dossier)
		end = frappe.utils.formatdate(add_days(nowdate(), 5))
		self.assertEqual(
			api.get_price_dialog(dossier.name)["warnings"],
			{self.item_code: f"Un prix daté prime jusqu'au {end}."},
		)
		self.item_price(self.item_code, dossier.liste_prix, 45, valid_from=add_days(nowdate(), 10))
		later = frappe.utils.formatdate(add_days(nowdate(), 10))
		self.assertEqual(
			api.get_price_dialog(dossier.name)["warnings"],
			{
				self.item_code: f"Un prix daté prime jusqu'au {end}. Un prix daté le remplace à partir du {later}."
			},
		)

	def test_the_dialog_has_no_dated_warning_for_a_plain_price(self):
		dossier = self.priced_groupage()
		self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=add_days(nowdate(), -30))
		self.assertEqual(api.get_price_dialog(dossier.name)["warnings"], {})

	def test_the_current_price_during_a_promotion_is_the_promotions(self):
		dossier = self.priced_groupage()
		self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=add_days(nowdate(), -30))
		self.promotion(dossier)
		self.assertEqual(api.get_price_dialog(dossier.name)["current"][self.item_code], 30)
		dossier.reload()
		dossier.save()
		self.assertEqual(flt(dossier.prix[0].prix_actuel), 30)

	def test_a_unit_set_on_a_price_that_would_duplicate_a_dated_one_is_refused_in_french(self):
		dossier = self.priced_groupage()
		start = add_days(nowdate(), -30)
		base = self.item_price(self.item_code, dossier.liste_prix, 35, valid_from=start)
		frappe.db.set_value("Item Price", base.name, "uom", None)
		self.item_price(
			self.item_code, dossier.liste_prix, 30, valid_from=start, valid_upto=add_days(nowdate(), 5)
		)
		with self.assertRaisesRegex(frappe.ValidationError, "même date"):
			self.update(dossier)
		self.assertEqual(frappe.db.get_value("Item Price", base.name, "price_list_rate"), 35)


class TestOtherUnits(PriceTestCase):
	"""The suggested price is per stock unit: a list or a price that would read it for another unit."""

	def carton_price(self, price_list, rate):
		if not frappe.db.exists("UOM", CARTON):
			frappe.get_doc({"doctype": "UOM", "uom_name": CARTON}).insert(ignore_permissions=True)
		item = frappe.get_doc("Item", self.item_code)
		if not any(row.uom == CARTON for row in item.uoms):
			item.append("uoms", {"uom": CARTON, "conversion_factor": 10})
			item.save(ignore_permissions=True)
		return self.item_price(self.item_code, price_list, rate, uom=CARTON)

	def test_a_list_with_one_price_for_every_unit_is_refused(self):
		dossier = self.priced_groupage()
		other = self.price_list("_Test DI Vente 2")
		frappe.db.set_value("Price List", other, "price_not_uom_dependent", 1)
		dossier.reload()
		dossier.liste_prix = other
		with self.assertRaisesRegex(frappe.ValidationError, "unité de stock"):
			dossier.save()
		frappe.db.set_value("Dossier Importation", dossier.name, "liste_prix", other)  # chosen before
		with self.assertRaisesRegex(frappe.ValidationError, "unité de stock"):
			self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(frappe.db.count("Item Price", {"price_list": other}), 0)

	def test_a_carton_price_is_kept_and_reported(self):
		dossier = self.priced_groupage()
		carton = self.carton_price(dossier.liste_prix, 380)
		warning = f"Un prix existe aussi en {CARTON} sur cette liste : il reste en vigueur pour les ventes en {CARTON}."
		self.assertEqual(api.get_price_dialog(dossier.name)["warnings"], {self.item_code: warning})
		result = self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(result["warnings"], {self.item_code: warning})
		self.assertEqual(
			frappe.db.get_value("Item Price", carton.name, ["uom", "price_list_rate"]), (CARTON, 380)
		)
		self.assertEqual(sorted(self.prices_of(dossier.liste_prix, self.item_code)), [39.34, 380])


class TestPricesExcludingTax(PriceTestCase):
	def test_the_prices_are_labelled_excluding_tax(self):
		meta = frappe.get_meta("Dossier Importation Prix")
		self.assertEqual(
			(meta.get_label("prix_actuel"), meta.get_label("prix_suggere")),
			("Prix actuel HT", "Prix suggéré HT"),
		)

	def test_a_default_sales_tax_included_in_the_price_is_reported(self):
		dossier = self.priced_groupage()
		self.assertIsNone(api.get_price_dialog(dossier.name)["tax_warning"])
		parent = frappe.db.get_value(
			"Account", {"company": self.company, "is_group": 1, "root_type": "Liability"}, "name"
		)
		account = frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": "_Test DI TVA",
				"parent_account": parent,
				"company": self.company,
				"account_type": "Tax",
				"tax_rate": 20,
			}
		).insert(ignore_permissions=True)
		template = frappe.get_doc(
			{
				"doctype": "Sales Taxes and Charges Template",
				"title": "_Test DI TVA",
				"company": self.company,
				"is_default": 1,
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": account.name,
						"description": "TVA",
						"rate": 20,
					}
				],
			}
		).insert(ignore_permissions=True)
		self.assertIsNone(api.get_price_dialog(dossier.name)["tax_warning"])  # tax added on top
		frappe.db.set_value("Sales Taxes and Charges", template.taxes[0].name, "included_in_print_rate", 1)
		self.assertEqual(
			api.get_price_dialog(dossier.name)["tax_warning"],
			"La taxe de vente par défaut est incluse dans le prix : ces prix HT seraient lus TTC.",
		)


class TestPricingDetails(PriceTestCase):
	def test_a_typed_zero_markup_is_kept(self):
		self.set_single("Trade Import Settings", "taux_marge_defaut", 25)
		self.assertEqual(flt(self.dossier(taux_marge=0).taux_marge), 0)
		self.assertEqual(flt(self.dossier().taux_marge), 25)  # unset: the default
		self.assertEqual(api.get_markup_default(), 25)  # what a new form shows

	def test_the_dialog_reads_the_current_price_when_it_opens(self):
		dossier = self.priced_groupage()
		self.item_price(self.item_code, dossier.liste_prix, 35)  # after the Dossier's last save
		saved = frappe.db.get_value(
			"Dossier Importation Prix", {"parent": dossier.name, "item_code": self.item_code}, "prix_actuel"
		)
		self.assertEqual(flt(saved), 0)
		self.assertEqual(api.get_price_dialog(dossier.name)["current"][self.item_code], 35)

	def test_an_unreadable_or_repeated_item_writes_nothing(self):
		dossier = self.priced_groupage()
		valid = {"item_code": self.item_code, "rate": 39.34}
		with self.assertRaisesRegex(frappe.ValidationError, "pas lisible"):
			self.update_prices(dossier.name, [valid, {"item_code": [ITEM_B], "rate": 79.25}])
		with self.assertRaisesRegex(frappe.ValidationError, "deux fois"):
			self.update_prices(dossier.name, [valid, {"item_code": self.item_code, "rate": 40}])
		self.assertEqual(frappe.db.count("Item Price", {"price_list": dossier.liste_prix}), 0)

	def test_the_settings_refuse_a_disabled_list(self):
		settings = frappe.get_single("Trade Import Settings")
		settings.liste_prix_vente_defaut = self.price_list("_Test DI Vente EUR", currency="EUR")
		settings.validate()  # the currency is checked against each Dossier's company
		settings.liste_prix_vente_defaut = self.price_list()
		frappe.db.set_value("Price List", settings.liste_prix_vente_defaut, "enabled", 0)
		with self.assertRaisesRegex(frappe.ValidationError, "désactivée"):
			settings.validate()


class TestEstimateFromStock(PriceTestCase):
	"""The estimate starts from what ERPNext holds in stock for each received row, plus what is not posted yet."""

	def test_a_late_cost_after_reopening_is_estimated_on_the_posted_value(self):
		self.set_single("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 1)
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		self.goods_invoice(receipt=self.lot(dossier, 60))  # lot 1 at 11.5: 75 more
		api.close_dossier(dossier.name)
		api.reopen_dossier(dossier.name, "Redressement des droits de douane")
		self.cost_invoice(dossier, ("Droits de douane", 54))
		dossier.reload()
		# in stock: A 1950 + 1272 = 3222, B 634; the 54 not posted yet by value 1650 / 1120 / 540
		# -> 26.92 / 18.27 / 8.81. A: (3222 + 45.19) / 100, B: (634 + 8.81) / 10
		figures = [(self.item_code, 100, 2845, 422.19, 32.6719), (ITEM_B, 10, 540, 102.81, 64.281)]
		self.assertEqual(self.costing(dossier), [(*row, "Estimé") for row in figures])
		self.post_voucher(dossier)  # the same 54 split the same way: the same figures, now posted
		self.assertEqual(self.costing(dossier), [(*row, "Réel") for row in figures])
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (422.19, 32.6719))
		self.assertEqual((flt(b.part_frais_reelle), flt(b.cout_revient_reel)), (102.81, 64.281))

	def test_the_line_actual_figures_stay_empty_while_a_cost_is_pending(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		self.cost_invoice(dossier, ("Droits de douane", 54))
		dossier.reload()
		for code in (self.item_code, ITEM_B):
			line = self.line(dossier, code)
			self.assertEqual((flt(line.part_frais_reelle), flt(line.cout_revient_reel)), (0, 0))
		# the line estimate: A (3147 + 45.19) / 100
		a = self.line(dossier, self.item_code)
		self.assertEqual((flt(a.part_frais_estimee), flt(a.cout_revient_estime)), (422.19, 31.9219))

	def test_a_receipts_own_charge_is_in_the_estimate_before_any_voucher(self):
		dossier = self.received_with_own_charge()
		# in stock: 2700 + 54 = 2754
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 54, 27.54, "Estimé")])
		self.cost_invoice(dossier, ("Fret international", 400))
		dossier.reload()
		# (2754 + 400) / 100: the voucher gives the same figure
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 454, 31.54, "Estimé")])
		self.assertEqual(
			(flt(dossier.articles[0].part_frais_estimee), flt(dossier.articles[0].cout_revient_estime)),
			(454, 31.54),
		)
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 454, 31.54, "Réel")])

	def test_a_manual_voucher_stays_in_the_estimate_of_a_late_cost(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		self.manual_voucher(self.lot(dossier, 60), 100)  # outside the Dossier, on lot 1 only
		self.cost_invoice(dossier, ("Droits de douane", 54))
		dossier.reload()
		# in stock: A 1975 + 1272 = 3247, B 634; plus the 54 by value -> A 45.19, B 8.81
		figures = [(self.item_code, 100, 2770, 522.19, 32.9219), (ITEM_B, 10, 540, 102.81, 64.281)]
		self.assertEqual(self.costing(dossier), [(*row, "Estimé") for row in figures])
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier), [(*row, "Réel") for row in figures])

	def test_a_price_update_between_two_vouchers_keeps_the_written_price(self):
		dossier = self.priced_groupage()  # A Réel 31.47, suggested 39.34
		dossier.append("frais", {"type_frais": "Assurance", "methode": "Valeur", "montant_estime": 50})
		dossier.save()
		# 50 expected, by value 1650 / 1120 / 540 -> 24.92 / 16.92 / 8.16. A: (3147 + 41.84) / 100
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2770, 418.84, 31.8884, "Estimé"))
		self.assertEqual(flt(dossier.prix[0].prix_suggere), 39.86)  # 31.8884 x 1.25 = 39.8605
		self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.86}])
		self.assertEqual(self.prices_of(dossier.liste_prix, self.item_code), [39.86])
		# the insurance comes in at 33.10, by value -> 16.50 / 11.20 / 5.40. A: (3147 + 27.70) / 100
		self.cost_invoice(dossier, ("Assurance", 33.1))
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 100, 2770, 404.7, 31.747, "Réel"))
		row = dossier.prix[0]
		self.assertEqual((flt(row.prix_suggere), flt(row.prix_actuel)), (39.68, 39.86))  # 39.68375
		self.assertEqual(self.prices_of(dossier.liste_prix, self.item_code), [39.86])

	def test_a_credit_note_after_a_price_update_lowers_the_costing_not_the_price(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()  # 100 x 2.5 EUR at 10.8 = 2700
		dossier.liste_prix, dossier.taux_marge = self.price_list(), 25
		dossier.save()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		self.post_voucher(dossier)
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 400, 31.0, "Réel")])
		self.assertEqual(flt(dossier.prix[0].prix_suggere), 38.75)
		self.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 38.75}])
		self.credit_note(invoice, 0.25)  # 100 back, not posted yet: (3100 - 100) / 100
		dossier.reload()
		self.assertEqual(self.costing(dossier), [(self.item_code, 100, 2700, 300, 30.0, "Estimé")])
		row = dossier.prix[0]
		self.assertEqual((flt(row.prix_suggere), flt(row.prix_actuel)), (37.5, 38.75))
		self.assertEqual(self.prices_of(dossier.liste_prix, self.item_code), [38.75])


class TestTheLargerBasis(PricingTestCase):
	"""An item's estimate is the larger of what is in stock plus what is not posted, and the full split."""

	def late_lot(self, dossier):
		"""A's Dossier line takes the rest of its order: a third lot of 50 at 10.8 (1350, 50 kg), after the voucher."""
		self.line(dossier, self.item_code).qty = 150
		dossier.save()
		(third,) = api.create_receipts(dossier.name)
		frappe.get_doc("Purchase Receipt", third).submit()
		dossier.reload()
		return dossier

	def in_stock(self, dossier, item_code):
		rows = frappe.get_all(
			"Purchase Receipt Item",
			filters={
				"name": ("in", [row.purchase_receipt_item for row in dossier.receptions]),
				"item_code": item_code,
			},
			fields=["valuation_rate", "stock_qty"],
		)
		return flt(sum(flt(row.valuation_rate) * flt(row.stock_qty) for row in rows), 2)

	def test_the_full_basis_wins_for_a_lot_received_after_the_voucher(self):
		dossier = self.receive_groupage(self.groupage(ordered_a=150))
		voucher = self.invoice_and_voucher(dossier)
		dossier = self.late_lot(dossier)
		# in stock 1875 + 1272 + 1350 = 4497 (29.98); the full split gives 4120 + 403.17
		self.assertEqual(self.in_stock(dossier, self.item_code), 4497)
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 150, 4120, 403.17, 30.154467, "Estimé"))
		# cancelling and finalising again spreads every cost over the four rows: the same figure, now
		# "Réel"; B: 540 + freight 29.47 + duties 38.36
		voucher.cancel()
		dossier.reload()
		self.post_voucher(dossier)
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 150, 4120, 403.17, 30.154467, "Réel"),
				(ITEM_B, 10, 540, 67.83, 60.783, "Réel"),
			],
		)

	def test_the_full_basis_keeps_a_manual_vouchers_charges_for_a_late_lot(self):
		dossier = self.receive_groupage(self.groupage(ordered_a=150))
		voucher = self.invoice_and_voucher(dossier)
		self.manual_voucher(self.lot(dossier, 60), 100)  # lot 1: 165 + 60 + 100
		dossier.reload()  # the voucher refreshed the Dossier
		dossier = self.late_lot(dossier)
		# in stock 1975 + 1272 + 1350 = 4597 (frais 225 + 100 + 152). Full: 4120 + the full split
		# 403.17 + the manual 100, which stays in stock through a redo, 4623.17: the full basis wins
		self.assertEqual(self.in_stock(dossier, self.item_code), 4597)
		a = self.line(dossier, self.item_code)
		self.assertEqual((flt(a.part_frais_estimee), flt(a.cout_revient_estime)), (503.17, 30.821133))
		self.assertEqual(self.costing(dossier)[0], (self.item_code, 150, 4120, 503.17, 30.821133, "Estimé"))
		# cancelling and finalising again: lot 1 1650 + 44.21 + 117.20 + 100, lot 2 1120 + 29.48 + 79.55,
		# lot 3 1350 + 36.84 + 95.89, the same 4623.17, now "Réel"; B 540 + 29.47 + 38.36
		voucher.cancel()
		dossier.reload()
		self.post_voucher(dossier)
		self.assertEqual(self.in_stock(dossier, self.item_code), 4623.17)
		self.assertEqual(
			self.costing(dossier),
			[
				(self.item_code, 150, 4120, 503.17, 30.821133, "Réel"),
				(ITEM_B, 10, 540, 67.83, 60.783, "Réel"),
			],
		)


class TestPriceDialogFromStoredFigures(PriceTestCase):
	def test_the_dialog_returns_the_stored_rows(self):
		dossier = self.priced_groupage()
		dialog = api.get_price_dialog(dossier.name)
		uom = frappe.db.get_value("Item", self.item_code, "stock_uom")
		self.assertEqual(
			dialog["rows"],
			[
				{
					"item_code": self.item_code,
					"stock_uom": uom,
					"source_cout": "Réel",
					"cout_unitaire": 31.47,
					"prix_suggere": 39.34,
					"remarque": None,
				},
				{
					"item_code": ITEM_B,
					"stock_uom": frappe.db.get_value("Item", ITEM_B, "stock_uom"),
					"source_cout": "Réel",
					"cout_unitaire": 63.4,
					"prix_suggere": 79.25,
					"remarque": None,
				},
			],
		)
		self.assertEqual(
			dialog["modified"], str(frappe.db.get_value("Dossier Importation", dossier.name, "modified"))
		)

	def test_an_update_with_an_outdated_modified_is_refused_and_writes_nothing(self):
		dossier = self.priced_groupage()
		dialog = api.get_price_dialog(dossier.name)
		self.cost_invoice(dossier, ("Droits de douane", 54))  # meanwhile: the costing moves
		ticked = [{"item_code": self.item_code, "rate": 39.34}]
		with self.assertRaisesRegex(frappe.ValidationError, "a changé depuis l'ouverture"):
			api.update_prices(dossier.name, ticked, dialog["modified"])
		with self.assertRaisesRegex(frappe.ValidationError, "a changé depuis l'ouverture"):
			api.update_prices(dossier.name, ticked)  # no `modified` at all
		self.assertEqual(frappe.db.count("Item Price", {"price_list": dossier.liste_prix}), 0)
