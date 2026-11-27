from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from trade_import.dossier import api, costs
from trade_import.tests.test_dossier_importation import DossierTestCase, make_supplier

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


class CostTestCase(DossierTestCase):
	def setUp(self):
		super().setUp()
		# Orders and receipts copy the item's weight UOM, and the test site may have no "Kg" UOM.
		if not frappe.db.exists("UOM", "Kg"):
			frappe.get_doc({"doctype": "UOM", "uom_name": "Kg"}).insert()
		# a cost invoice may carry the same freight item on several lines (one per cost type)
		previous = frappe.db.get_single_value("Buying Settings", "allow_multiple_items")
		frappe.db.set_single_value("Buying Settings", "allow_multiple_items", 1)  # no commit
		frappe.clear_document_cache("Buying Settings", "Buying Settings")
		self.addCleanup(self._restore_multiple_items, previous)
		self.forwarder = make_supplier("_Test DI Forwarder", self.company_currency)
		if not frappe.db.exists("Item", "_Test DI Freight"):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": "_Test DI Freight",
					"item_name": "_Test DI Freight",
					"item_group": frappe.db.get_value("Item", self.item_code, "item_group"),
					"stock_uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)

	def _restore_multiple_items(self, previous):
		frappe.db.set_single_value("Buying Settings", "allow_multiple_items", previous)
		frappe.clear_document_cache("Buying Settings", "Buying Settings")

	def received_dossier(self, qty=100):
		"""A Dossier with one order line fully received (100 x 2.5 EUR at 10.8)."""
		from trade_import.dossier import api

		order = self.order(qty=qty)
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		receipt.submit()
		dossier.reload()
		return dossier

	def cost_invoice(self, dossier, *lines, submit=True, **fields):
		"""A cost invoice from the forwarder: lines are (cost type, amount)."""
		cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		expense = frappe.get_cached_value("Company", self.company, "default_expense_account")
		invoice = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"supplier": self.forwarder,
				"company": self.company,
				"currency": self.company_currency,
				"bill_no": "_TEST-DI",
				"dossier_importation": dossier.name if dossier else None,
				"items": [
					{
						"item_code": "_Test DI Freight",
						"qty": 1,
						"rate": amount,
						"expense_account": expense,
						"cost_center": cost_center,
						"type_frais_importation": type_frais,
					}
					for type_frais, amount in lines
				],
				**fields,
			}
		).insert()
		if submit:
			invoice.submit()
		return invoice


class TestCostInvoices(CostTestCase):
	def test_a_submitted_cost_invoice_sets_the_actual_amount_and_adds_the_line(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400), ("Assurance", 30))
		dossier.reload()
		rows = {r.type_frais: r for r in dossier.frais}
		self.assertEqual(flt(rows["Fret international"].montant_reel), 400)
		self.assertEqual(rows["Fret international"].methode, "Poids")  # the type's default
		self.assertEqual(flt(rows["Assurance"].montant_reel), 30)
		self.assertEqual(flt(dossier.total_frais_reel), 430)

	def test_several_invoices_add_up_and_a_cancel_takes_one_away(self):
		dossier = self.received_dossier()
		first = self.cost_invoice(dossier, ("Assurance", 30))
		self.cost_invoice(dossier, ("Assurance", 20))
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 50)
		first.cancel()
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 20)

	def test_an_estimate_is_kept_next_to_the_actual(self):
		dossier = self.received_dossier()
		dossier.append("frais", {"type_frais": "Assurance", "methode": "Valeur", "montant_estime": 25})
		dossier.save()
		self.cost_invoice(dossier, ("Assurance", 30))
		dossier.reload()
		self.assertEqual(
			(
				flt(dossier.frais[0].montant_estime),
				flt(dossier.frais[0].montant_reel),
				flt(dossier.frais[0].ecart),
			),
			(25, 30, 5),
		)

	def test_a_draft_invoice_does_not_count(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Assurance", 20), submit=False)
		self.cost_invoice(dossier, ("Assurance", 30))  # the submit refresh sees the draft
		dossier.reload()
		self.assertEqual(len(dossier.frais), 1)
		self.assertEqual(flt(dossier.frais[0].montant_reel), 30)

	def test_a_cost_line_needs_a_dossier(self):
		with self.assertRaisesRegex(frappe.ValidationError, "demande un dossier d'importation"):
			self.cost_invoice(None, ("Assurance", 30))

	def test_the_dossier_must_be_of_the_same_company(self):
		other = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "_Test DI Other",
				"abbr": "TDO",
				"default_currency": self.company_currency,
				"country": frappe.db.get_value("Company", self.company, "country"),
			}
		).insert(ignore_permissions=True)
		dossier = frappe.get_doc({"doctype": "Dossier Importation", "company": other.name}).insert()
		with self.assertRaisesRegex(frappe.ValidationError, "appartient à la société"):
			self.cost_invoice(dossier, ("Assurance", 30))

	def test_a_stock_invoice_cannot_carry_cost_lines(self):
		dossier = self.received_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "met à jour le stock"):
			self.cost_invoice(dossier, ("Assurance", 30), update_stock=1)

	def test_an_invoice_without_cost_lines_is_left_alone(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, (None, 30))
		dossier.reload()
		self.assertEqual(len(dossier.frais), 0)

	def test_a_goods_invoice_linked_to_the_dossier_is_accepted(self):
		dossier = self.received_dossier()
		invoice = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"supplier": self.forwarder,
				"company": self.company,
				"currency": self.company_currency,
				"bill_no": "_TEST-DI-GOODS",
				"update_stock": 1,
				"dossier_importation": dossier.name,
				"items": [
					{
						"item_code": self.item_code,
						"qty": 1,
						"rate": 10,
						"warehouse": self.warehouse,
					}
				],
			}
		).insert()
		self.assertTrue(invoice.name)
		dossier.reload()
		self.assertEqual(len(dossier.frais), 0)

	def test_a_missing_dossier_gets_a_clear_message(self):
		invoice = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"supplier": self.forwarder,
				"company": self.company,
				"items": [{"item_code": "_Test DI Freight", "qty": 1, "rate": 5}],
			}
		)
		invoice.dossier_importation = "DI-0000-99999"
		invoice.items[0].type_frais_importation = "Assurance"
		with self.assertRaisesRegex(frappe.ValidationError, "n'existe pas"):
			costs.invoice_validate(invoice)


class TestPostedAndFinalised(CostTestCase):
	def claim(self, invoice, amount):
		frappe.db.set_value("Purchase Invoice", invoice.name, "claimed_landed_cost_amount", amount)

	def refresh(self, dossier, voucher=True):
		with patch.object(costs, "_has_submitted_voucher", return_value=voucher):
			costs.refresh_costs(dossier.name)
		dossier.reload()

	def test_posted_only_when_the_claim_covers_the_whole_invoice(self):
		dossier = self.received_dossier()
		invoice = self.cost_invoice(dossier, ("Assurance", 30), ("Fret international", 70))
		self.refresh(dossier, voucher=False)
		self.assertEqual(sum(flt(r.montant_comptabilise) for r in dossier.frais), 0)
		self.claim(invoice, 100)
		self.refresh(dossier)
		self.assertEqual(sum(flt(r.montant_comptabilise) for r in dossier.frais), 100)
		self.assertEqual(dossier.couts_finalises, 1)
		self.assertEqual(dossier.status, "Coûts finalisés")

	def test_a_partial_claim_is_not_posted_and_reopens_the_dossier(self):
		dossier = self.received_dossier()
		invoice = self.cost_invoice(dossier, ("Assurance", 100))
		self.claim(invoice, 100)
		self.refresh(dossier)
		self.assertEqual(
			(flt(dossier.frais[0].montant_comptabilise), dossier.status), (100, "Coûts finalisés")
		)
		self.claim(invoice, 50)
		self.refresh(dossier)
		self.assertEqual(flt(dossier.frais[0].montant_comptabilise), 0)
		self.assertEqual(dossier.couts_finalises, 0)
		self.assertEqual(dossier.status, "Réceptionné")

	def test_a_late_unclaimed_invoice_reopens_a_finalised_dossier(self):
		dossier = self.received_dossier()
		first = self.cost_invoice(dossier, ("Assurance", 100))
		self.claim(first, 100)
		self.refresh(dossier)
		self.assertEqual(dossier.status, "Coûts finalisés")
		self.cost_invoice(dossier, ("Fret international", 40))
		self.refresh(dossier)
		self.assertEqual(dossier.couts_finalises, 0)
		self.assertEqual(dossier.status, "Réceptionné")


class TestVoucher(CostTestCase):
	def weighted_dossier(self):
		"""One line 100 x 2.5 EUR at 10.8 received (value 2700), 200 kg."""
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		return self.received_dossier()

	def test_the_voucher_carries_each_item_share_and_claims_the_invoices(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400), ("Droits de douane", 270))
		name = costs.create_voucher(dossier.name)
		voucher = frappe.get_doc("Landed Cost Voucher", name)
		self.assertEqual(voucher.docstatus, 0)
		self.assertEqual(voucher.dossier_importation, dossier.name)
		self.assertEqual(voucher.distribute_charges_based_on, "Distribute Manually")
		self.assertEqual(len(voucher.items), 1)
		self.assertEqual(flt(voucher.items[0].applicable_charges), 670)
		self.assertEqual(flt(voucher.total_taxes_and_charges), 670)
		self.assertEqual(
			sum(flt(i.applicable_charges) for i in voucher.items),
			flt(voucher.total_taxes_and_charges),
		)
		self.assertEqual(sum(flt(v.amount) for v in voucher.vendor_invoices), 670)
		self.assertEqual(
			{t.description: flt(t.amount) for t in voucher.taxes},
			{"Fret international": 400, "Droits de douane": 270},
		)
		self.assertEqual(
			[(v.vendor_invoice, flt(v.amount)) for v in voucher.vendor_invoices], [(invoice.name, 670)]
		)

	def test_two_items_are_split_by_each_costs_own_method(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg"})
		dossier = self.dossier()
		a = self.order(qty=100, price=2.5)  # 2700 MAD, 100 kg
		api.add_order_lines(dossier.name, [a.items[0].name])
		b = self.order(
			supplier="_Test DI Supplier B", currency="USD", rate=9.9, qty=100, price=1.0
		)  # 990 MAD, 100 kg
		api.add_order_lines(dossier.name, [b.items[0].name])
		for name in api.create_receipts(dossier.name):
			frappe.get_doc("Purchase Receipt", name).submit()
		self.cost_invoice(dossier, ("Fret international", 200), ("Assurance", 36.9))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		by_item = sorted(voucher.items, key=lambda i: i.amount, reverse=True)
		# freight by weight: 100 / 100 kg -> 100 each; insurance by value: 2700 / 990 of 36.90 -> 27.00 and 9.90
		self.assertEqual([flt(i.applicable_charges) for i in by_item], [127.0, 109.9])

	def test_a_late_invoice_gets_a_second_voucher_for_itself_only(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		first = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		first.submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		late = self.cost_invoice(dossier, ("Fret international", 50))
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")  # a late invoice reopens it
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(second.total_taxes_and_charges), 50)
		self.assertEqual([v.vendor_invoice for v in second.vendor_invoices], [late.name])

	def test_submitting_the_voucher_finalises_the_dossier_and_values_the_stock(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400), ("Droits de douane", 270))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		self.assertEqual(dossier.couts_finalises, 1)
		rows = {r.type_frais: r for r in dossier.frais}
		self.assertEqual(flt(rows["Fret international"].montant_comptabilise), 400)
		receipt_item = dossier.receptions[0].purchase_receipt_item
		self.assertEqual(
			flt(frappe.db.get_value("Purchase Receipt Item", receipt_item, "landed_cost_voucher_amount")), 670
		)

	def test_cancelling_the_voucher_reopens_the_dossier(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		voucher.cancel()
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")
		self.assertEqual(flt(dossier.frais[0].montant_comptabilise), 0)

	def test_finalising_needs_everything_received(self):
		order = self.order()
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		self.cost_invoice(dossier, ("Fret international", 400))
		with self.assertRaisesRegex(frappe.ValidationError, "reçues"):
			costs.create_voucher(dossier.name)

	def test_finalising_needs_a_cost_invoice_not_yet_claimed(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "facture de frais"):
			costs.create_voucher(dossier.name)

	def test_a_partly_claimed_invoice_is_refused(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		frappe.db.set_value("Purchase Invoice", invoice.name, "claimed_landed_cost_amount", 200)
		with self.assertRaisesRegex(frappe.ValidationError, "partiellement"):
			costs.create_voucher(dossier.name)

	def test_a_second_draft_voucher_is_refused(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		costs.create_voucher(dossier.name)
		with self.assertRaisesRegex(frappe.ValidationError, "brouillon"):
			costs.create_voucher(dossier.name)

	def test_a_percentage_split_uses_the_saved_repartition(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Assurance", 100))
		dossier.reload()
		row = dossier.frais[0]
		row.methode = "Pourcentage"
		row.repartition = frappe.as_json({dossier.receptions[0].purchase_receipt_item: 100})
		dossier.save()
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(voucher.items[0].applicable_charges), 100)

	def test_a_split_error_reaches_the_user_in_french(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 0})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))  # by weight, no weight known
		with self.assertRaisesRegex(frappe.ValidationError, "poids"):
			costs.create_voucher(dossier.name)

	def test_closing_needs_finalised_costs_and_no_draft(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "finalisés"):
			api.close_dossier(dossier.name)
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		with self.assertRaisesRegex(frappe.ValidationError, "finalisés"):
			api.close_dossier(dossier.name)
		voucher.submit()
		api.close_dossier(dossier.name)
		self.assertEqual(frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Clôturé")
