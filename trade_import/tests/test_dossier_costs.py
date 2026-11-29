import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from trade_import.dossier import api, costs
from trade_import.tests.test_dossier_importation import DossierTestCase, make_supplier
from trade_import.tests.utils import as_user, make_user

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

	def test_only_handling_transport_and_other_may_be_paid_in_cash(self):
		allowed = set(frappe.get_all("Type Frais Importation", filters={"autorise_especes": 1}, pluck="name"))
		self.assertEqual(allowed, {"Magasinage / frais de port", "Transport local", "Autre"})
		self.assertEqual(len(SHIPPED), 9)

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
		# the actual amount is the server's (an invoice sets it); stand in for one, then save
		frappe.db.set_value("Dossier Importation Frais", dossier.frais[0].name, "montant_reel", 62.5)
		dossier.reload()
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
		# the tests change Items and the Company through the database; the rollback does not reach the cache
		self.addCleanup(frappe.clear_document_cache, "Item", self.item_code)
		self.addCleanup(frappe.clear_document_cache, "Item", "_Test DI Freight")
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)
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

	def receipt(self, content="reçu"):
		"""The file_url of a real uploaded receipt (Frappe reuses the file of an identical content)."""
		file = frappe.get_doc(
			{"doctype": "File", "file_name": "recu.txt", "content": content, "is_private": 1}
		).insert()
		self.addCleanup(self._delete_receipt, file.name)
		return file.file_url

	def _delete_receipt(self, name):
		if frappe.db.exists("File", name):
			frappe.delete_doc("File", name, force=True, ignore_permissions=True)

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
		"""A cost invoice from the forwarder: lines are (cost type, amount[, expense account])."""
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
						"rate": line[1],
						"expense_account": line[2] if len(line) > 2 else expense,
						"cost_center": cost_center,
						"type_frais_importation": line[0],
					}
					for line in lines
				],
				**fields,
			}
		).insert()
		if submit:
			invoice.submit()
		return invoice

	def make_account(self, name, root_type="Expense", account_type=None):
		"""A leaf account of the test company under a group of the given root type."""
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		full_name = f"{name} - {abbr}"
		if not frappe.db.exists("Account", full_name):
			parent = frappe.db.get_value(
				"Account", {"company": self.company, "root_type": root_type, "is_group": 1}, "name"
			)
			frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": name,
					"parent_account": parent,
					"company": self.company,
					**({"account_type": account_type} if account_type else {}),
				}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.clear_document_cache, "Account", full_name)
		return full_name

	def credit_note(self, invoice, share=1.0, only=None):
		"""A submitted supplier credit note for a share of the invoice (of one cost type if `only`)."""
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		if only:
			credit.items = [row for row in credit.items if row.type_frais_importation == only]
		for row in credit.items:
			row.qty = flt(row.qty) * share
		credit.insert()
		credit.submit()
		return credit

	def two_item_dossier(self):
		"""Two items of 100 kg each, worth 2700 and 990, received: freight by weight, insurance by value."""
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
		dossier.reload()
		return dossier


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

	def test_an_invoice_whose_cost_lines_total_zero_or_less_is_refused(self):
		"""ERPNext refuses a negative rate or grand total by default; a zero total, or negative cost lines
		under a positive grand total once negative rates are allowed, would be "posted" with no claim."""
		dossier = self.received_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "total des lignes de frais"):
			self.cost_invoice(dossier, ("Assurance", 0))
		previous = frappe.db.get_single_value("Buying Settings", "allow_negative_rates_for_items")
		frappe.db.set_single_value("Buying Settings", "allow_negative_rates_for_items", 1)  # no commit
		frappe.clear_document_cache("Buying Settings", "Buying Settings")
		self.addCleanup(frappe.clear_document_cache, "Buying Settings", "Buying Settings")
		self.addCleanup(
			frappe.db.set_single_value, "Buying Settings", "allow_negative_rates_for_items", previous
		)
		with self.assertRaisesRegex(frappe.ValidationError, "total des lignes de frais"):
			self.cost_invoice(dossier, ("Assurance", -30), (None, 100))  # grand total 70, cost lines -30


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


class TestServerOwnedState(CostTestCase):
	"""A user save (the REST API or the form, without `from_linked_document`) cannot set what the server computes."""

	def closed_dossier(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		api.close_dossier(dossier.name)
		dossier.reload()
		self.assertEqual(dossier.status, "Clôturé")
		return dossier

	def saved(self, dossier, fields):
		return frappe.db.get_value("Dossier Importation", dossier.name, fields)

	def test_a_user_save_cannot_close_the_dossier(self):
		dossier = self.received_dossier()
		dossier.status = "Clôturé"
		dossier.save()
		self.assertEqual(self.saved(dossier, "status"), "Réceptionné")

	def test_a_user_save_cannot_finalise_the_costs(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Assurance", 30))
		dossier.reload()
		dossier.couts_finalises = 1
		dossier.status = "Coûts finalisés"
		dossier.save()
		self.assertEqual(self.saved(dossier, ["couts_finalises", "status"]), (0, "Réceptionné"))

	def test_a_user_save_cannot_reopen_a_closed_dossier(self):
		dossier = self.closed_dossier()
		dossier.status = "Réceptionné"
		with self.assertRaisesRegex(frappe.ValidationError, "est clôturé"):
			dossier.save()
		self.assertEqual(self.saved(dossier, "status"), "Clôturé")

	def test_a_closed_dossier_refuses_a_user_save(self):
		dossier = self.closed_dossier()
		dossier.remarques = "Modifié après la clôture"
		with self.assertRaisesRegex(frappe.ValidationError, "est clôturé"):
			dossier.save()

	def test_a_user_save_keeps_the_order_figures_of_a_line(self):
		order = self.order()  # 100 x 2.5 EUR at 10.8
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		row = dossier.articles[0]
		# what a REST client could send: other figures than the order's
		row.item_code = "_Test DI Freight"
		row.currency, row.rate, row.exchange_rate, row.conversion_factor = "USD", 1, 20, 3
		order_uom = row.uom
		row.uom = "Kg"
		dossier.save()
		dossier.reload()
		row = dossier.articles[0]
		self.assertEqual(
			(row.item_code, row.currency, flt(row.rate), flt(row.exchange_rate), flt(row.conversion_factor)),
			(self.item_code, "EUR", 2.5, 10.8, 1),
		)
		self.assertEqual(row.uom, order_uom)
		self.assertEqual(
			(flt(row.stock_qty), flt(row.valeur_mad), flt(dossier.total_valeur_mad)), (100, 2700, 2700)
		)

	def test_a_user_save_keeps_the_rate_of_the_receipt(self):
		dossier = self.received_dossier()  # received at the order's 10.8
		dossier.articles[0].exchange_rate = 99
		dossier.save()
		dossier.reload()
		self.assertEqual(
			(flt(dossier.articles[0].exchange_rate), flt(dossier.articles[0].valeur_mad)), (10.8, 2700)
		)

	def test_a_user_save_cannot_change_the_reception_rows(self):
		dossier = self.two_item_dossier()
		other = self.received_dossier()
		foreign = other.receptions[0]

		def snapshot(doc):
			return [
				(r.name, r.purchase_receipt_item, r.item_code, flt(r.qty), flt(r.base_net_amount))
				for r in doc.receptions
			]

		saved = snapshot(dossier)
		dossier.receptions[0].purchase_receipt_item = foreign.purchase_receipt_item
		dossier.receptions[0].base_net_amount = 1
		dossier.receptions[1].qty = 999
		dossier.receptions.reverse()
		dossier.append(
			"receptions",
			{
				"purchase_order_item": foreign.purchase_order_item,
				"purchase_receipt": foreign.purchase_receipt,
				"purchase_receipt_item": foreign.purchase_receipt_item,
				"item_code": foreign.item_code,
				"qty": 1,
				"stock_qty": 1,
				"base_net_amount": 5000,
			},
		)
		dossier.save()
		dossier.reload()
		self.assertEqual(snapshot(dossier), saved)
		other.reload()
		self.assertEqual(snapshot(other)[0][1], foreign.purchase_receipt_item)

	def test_a_user_save_cannot_change_the_actual_or_posted_amount(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		dossier.reload()
		row = dossier.frais[0]
		row.montant_reel, row.montant_comptabilise, row.ecart = 1, 400, 0
		row.montant_estime, row.methode = 350, "Valeur"  # the user's own fields
		dossier.save()
		dossier.reload()
		row = dossier.frais[0]
		self.assertEqual((flt(row.montant_reel), flt(row.montant_comptabilise), flt(row.ecart)), (400, 0, 50))
		self.assertEqual((flt(row.montant_estime), row.methode), (350, "Valeur"))
		self.assertEqual(flt(dossier.total_frais_reel), 400)

	def test_a_new_cost_line_starts_without_actual_or_posted_amount(self):
		dossier = self.received_dossier()
		dossier.append(
			"frais",
			{
				"type_frais": "Assurance",
				"montant_estime": 20,
				"montant_reel": 500,
				"montant_comptabilise": 500,
			},
		)
		dossier.save()
		dossier.reload()
		row = dossier.frais[0]
		self.assertEqual((flt(row.montant_reel), flt(row.montant_comptabilise), flt(row.ecart)), (0, 0, -20))

	def test_a_cost_line_with_an_actual_amount_cannot_be_removed_or_retyped(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		dossier.reload()
		dossier.set("frais", [])
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être retirée"):
			dossier.save()
		dossier.reload()
		dossier.frais[0].type_frais = "Assurance"
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être retirée"):
			dossier.save()

	def test_a_cost_line_without_an_actual_amount_can_be_removed(self):
		dossier = self.received_dossier()
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 20})
		dossier.save()
		dossier.set("frais", [])
		dossier.save()
		dossier.reload()
		self.assertEqual(len(dossier.frais), 0)

	def test_a_user_save_cannot_set_the_received_quantity(self):
		order = self.order()
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.articles[0].received_qty = dossier.articles[0].qty
		dossier.save()
		dossier.reload()
		self.assertEqual((flt(dossier.articles[0].received_qty), dossier.status), (0, "Commandé"))

	def test_a_received_line_cannot_be_removed(self):
		dossier = self.received_dossier()
		dossier.set("articles", [])
		with self.assertRaisesRegex(frappe.ValidationError, "déjà reçu"):
			dossier.save()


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
		dossier = self.two_item_dossier()
		self.cost_invoice(dossier, ("Fret international", 200), ("Assurance", 36.9))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		by_item = sorted(voucher.items, key=lambda i: i.amount, reverse=True)
		# freight by weight: 100 / 100 kg -> 100 each; insurance by value: 2700 / 990 of 36.90 -> 27.00 and 9.90
		self.assertEqual([flt(i.applicable_charges) for i in by_item], [127.0, 109.9])
		self.assertEqual(
			sum(flt(i.applicable_charges) for i in voucher.items),
			flt(voucher.total_taxes_and_charges),
		)
		self.assertEqual(
			flt(voucher.total_taxes_and_charges), sum(flt(v.amount) for v in voucher.vendor_invoices)
		)
		self.assertEqual(flt(voucher.total_taxes_and_charges), 236.9)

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
		draft = self.cost_invoice(dossier, ("Assurance", 10), submit=False)  # a draft left on the Dossier
		with self.assertRaisesRegex(frappe.ValidationError, "brouillon"):
			api.close_dossier(dossier.name)
		draft.delete()
		api.close_dossier(dossier.name)
		self.assertEqual(frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Clôturé")


class TestCreditNotes(CostTestCase):
	def weighted_dossier(self):
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		return self.received_dossier()

	def posted_voucher(self, dossier, *lines):
		invoice = self.cost_invoice(dossier, *lines)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		return invoice, voucher

	def test_a_credit_note_after_a_posted_voucher_is_not_posted_and_lowers_the_actual(self):
		dossier = self.weighted_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400), ("Droits de douane", 270))
		self.assertEqual(dossier.status, "Coûts finalisés")
		credit = self.credit_note(invoice, 0.25, only="Fret international")
		self.assertEqual(credit.dossier_importation, dossier.name)  # carried over from the invoice
		dossier.reload()
		rows = {r.type_frais: r for r in dossier.frais}
		self.assertEqual(flt(rows["Fret international"].montant_reel), 300)
		self.assertEqual(flt(rows["Fret international"].montant_comptabilise), 400)
		self.assertEqual((dossier.couts_finalises, dossier.status), (0, "Réceptionné"))

	def test_the_next_voucher_carries_the_credit_note_as_a_negative_charge(self):
		dossier = self.weighted_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400), ("Droits de douane", 270))
		credit = self.credit_note(invoice, 0.25, only="Fret international")
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			[(t.description, flt(t.amount)) for t in voucher.taxes], [("Fret international", -100)]
		)
		self.assertEqual(list(voucher.vendor_invoices), [])
		self.assertEqual(json.loads(voucher.avoirs_frais), [credit.name])
		self.assertEqual(flt(voucher.total_taxes_and_charges), -100)
		self.assertEqual(flt(voucher.items[0].applicable_charges), -100)
		voucher.submit()
		dossier.reload()
		self.assertEqual((dossier.couts_finalises, dossier.status), (1, "Coûts finalisés"))
		rows = {r.type_frais: r for r in dossier.frais}
		self.assertEqual(flt(rows["Fret international"].montant_comptabilise), 300)
		receipt_item = dossier.receptions[0].purchase_receipt_item
		self.assertEqual(
			flt(frappe.db.get_value("Purchase Receipt Item", receipt_item, "landed_cost_voucher_amount")), 570
		)
		# the credit note is covered now: a new voucher has nothing left
		with self.assertRaisesRegex(frappe.ValidationError, "Aucune facture de frais"):
			costs.create_voucher(dossier.name)

	def test_a_credit_note_is_netted_with_a_positive_cost_of_the_same_type(self):
		dossier = self.weighted_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400))
		credit = self.credit_note(invoice, 0.25)
		self.cost_invoice(dossier, ("Fret international", 150), ("Assurance", 50))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			{t.description: flt(t.amount) for t in voucher.taxes}, {"Fret international": 50, "Assurance": 50}
		)
		self.assertEqual(flt(voucher.items[0].applicable_charges), 100)
		self.assertEqual(json.loads(voucher.avoirs_frais), [credit.name])
		self.assertEqual(sum(flt(v.amount) for v in voucher.vendor_invoices), 200)
		voucher.submit()
		dossier.reload()
		self.assertEqual((dossier.couts_finalises, dossier.status), (1, "Coûts finalisés"))

	def test_a_credit_note_that_takes_back_more_than_an_item_was_charged_is_refused(self):
		dossier = self.two_item_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400))  # 200 on each item
		dossier.reload()
		row = dossier.frais[0]
		row.methode = "Pourcentage"
		row.repartition = frappe.as_json(
			{dossier.receptions[0].purchase_receipt_item: 100, dossier.receptions[1].purchase_receipt_item: 0}
		)
		dossier.save()
		self.credit_note(invoice, 1.0)  # 400 on the first item, which only carries 200
		with self.assertRaisesRegex(frappe.ValidationError, "dépassent"):
			costs.create_voucher(dossier.name)

	def test_a_covered_credit_note_cannot_be_cancelled(self):
		dossier = self.weighted_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400))
		credit = self.credit_note(invoice, 0.25)
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		second.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "pris en compte par le bon"):
			credit.cancel()
		second.cancel()
		credit.reload()
		credit.cancel()
		self.assertEqual(credit.docstatus, 2)

	def test_a_credit_note_of_another_dossier_is_refused(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		dossier = self.weighted_dossier()
		other = self.dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		credit.dossier_importation = other.name
		with self.assertRaisesRegex(frappe.ValidationError, "retourne"):
			credit.insert()

	def test_a_total_of_zero_is_refused(self):
		dossier = self.weighted_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400))
		self.credit_note(invoice, 0.25)  # -100
		self.cost_invoice(dossier, ("Fret international", 100))  # +100 of the same type and account
		with self.assertRaisesRegex(frappe.ValidationError, "s'annulent"):
			costs.create_voucher(dossier.name)

	def test_a_negative_share_under_a_positive_total_is_refused(self):
		dossier = self.two_item_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400))  # 200 on each item
		self.cost_invoice(dossier, ("Droits de douane", 120))
		self.credit_note(invoice, 0.25, only="Fret international")  # -100: -50 on each item by weight
		dossier.reload()
		first, second = (row.purchase_receipt_item for row in dossier.receptions)
		duty = next(row for row in dossier.frais if row.type_frais == "Droits de douane")
		duty.methode = "Pourcentage"
		duty.repartition = frappe.as_json({first: 100, second: 0})  # +120 on the first item only
		dossier.save()
		# total +20, but the second item would get -50: ours comes before ERPNext's own check
		with self.assertRaisesRegex(frappe.ValidationError, "part négative"):
			costs.create_voucher(dossier.name)

	def test_a_positive_share_under_a_negative_total_is_refused(self):
		dossier = self.two_item_dossier()
		invoice, _ = self.posted_voucher(dossier, ("Fret international", 400))  # 200 on each item
		self.credit_note(invoice, 1.0)  # -400: -200 on each item by weight
		self.cost_invoice(dossier, ("Droits de douane", 300))  # +300, same account
		dossier.reload()
		first, second = (row.purchase_receipt_item for row in dossier.receptions)
		duty = next(row for row in dossier.frais if row.type_frais == "Droits de douane")
		duty.methode = "Pourcentage"
		duty.repartition = frappe.as_json({first: 100, second: 0})
		dossier.save()
		# total -100, but the first item would get -200 + 300 = +100
		with self.assertRaisesRegex(frappe.ValidationError, "part positive"):
			costs.create_voucher(dossier.name)

	def test_a_credit_note_must_keep_the_account_of_the_line_it_returns(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		dossier = self.weighted_dossier()
		freight_account = self.make_account("_Test DI Freight A")
		other_account = self.make_account("_Test DI Other B")
		invoice = self.cost_invoice(dossier, ("Fret international", 400, freight_account))
		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		credit.items[0].expense_account = other_account
		with self.assertRaisesRegex(frappe.ValidationError, "garder le type de frais"):
			credit.insert()
		credit.items[0].expense_account = freight_account
		credit.insert()  # the returned line's own account is accepted

	def test_a_credit_note_cost_type_the_invoice_did_not_have_is_refused(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		credit.items[0].type_frais_importation = "Assurance"  # the invoice has no such line
		with self.assertRaisesRegex(frappe.ValidationError, "garder le type de frais"):
			credit.insert()

	def test_a_credit_note_cannot_clear_the_cost_type_of_its_line(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		credit.items[0].type_frais_importation = None
		with self.assertRaisesRegex(frappe.ValidationError, "garder le type de frais"):
			credit.insert()

	def test_a_credit_note_line_without_a_source_cost_line_cannot_carry_a_type(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		credit.items[0].purchase_invoice_item = None
		with self.assertRaisesRegex(frappe.ValidationError, "ligne de frais de la facture"):
			credit.insert()

	def test_two_lines_of_one_cost_type_are_returned_on_their_own_account(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		dossier = self.weighted_dossier()
		account_a = self.make_account("_Test DI Freight A")
		account_b = self.make_account("_Test DI Freight B")
		invoice = self.cost_invoice(
			dossier, ("Fret international", 200, account_a), ("Fret international", 200, account_b)
		)
		credit = make_return_doc("Purchase Invoice", invoice.name)
		credit.bill_no = "_TEST-DI-RET"
		credit.items = [credit.items[0]]  # the line on account A, same cost type and item as the other
		credit.items[0].qty = -0.5
		credit.items[0].expense_account = account_b  # the other line's account
		with self.assertRaisesRegex(frappe.ValidationError, "garder le type de frais"):
			credit.insert()
		credit.items[0].expense_account = account_a
		credit.insert()  # its own line's account is accepted

	def test_a_negative_voucher_over_several_accounts_is_refused(self):
		dossier = self.weighted_dossier()
		freight_account = self.make_account("_Test DI Freight Expense")
		duty_account = self.make_account("_Test DI Duty Expense")
		invoice, _ = self.posted_voucher(
			dossier, ("Fret international", 400, freight_account), ("Droits de douane", 270, duty_account)
		)
		self.credit_note(invoice, 0.25)
		with self.assertRaisesRegex(frappe.ValidationError, "plusieurs comptes"):
			costs.create_voucher(dossier.name)


class TestVoucherGuards(CostTestCase):
	def weighted_dossier(self):
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		return self.received_dossier()

	def other_cost_center(self):
		parent = frappe.db.get_value("Cost Center", {"company": self.company, "is_group": 1}, "name")
		return (
			frappe.get_doc(
				{
					"doctype": "Cost Center",
					"cost_center_name": "_Test DI Centre",
					"parent_cost_center": parent,
					"company": self.company,
					"is_group": 0,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def make_project(self):
		return (
			frappe.get_doc({"doctype": "Project", "project_name": "_Test DI Projet", "company": self.company})
			.insert(ignore_permissions=True)
			.name
		)

	def allow_invoice_repost(self):
		"""ERPNext reposts an invoice whose cost centre or project changes after submit, if its type may be reposted."""
		self.addCleanup(frappe.clear_document_cache, "Accounts Settings", "Accounts Settings")
		settings = frappe.get_single("Accounts Settings")
		if not any(
			row.document_type == "Purchase Invoice" for row in settings.get("repost_allowed_types") or []
		):
			settings.append("repost_allowed_types", {"document_type": "Purchase Invoice"})
			settings.save()

	def test_the_cost_centre_of_a_submitted_cost_line_can_change(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		cost_center = self.other_cost_center()
		self.allow_invoice_repost()
		invoice.reload()
		invoice.items[0].cost_center = cost_center
		invoice.save()
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice Item", invoice.items[0].name, "cost_center"), cost_center
		)

	def test_the_project_of_a_submitted_cost_line_can_change(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		project = self.make_project()
		self.allow_invoice_repost()
		invoice.reload()
		invoice.items[0].project = project
		invoice.save()
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice Item", invoice.items[0].name, "project"), project
		)

	def test_deleting_the_invoice_row_of_a_draft_is_refused(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.remove(voucher.vendor_invoices[0])
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			voucher.save()

	def test_changing_an_item_charge_of_a_draft_is_refused(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.items[0].applicable_charges = 300
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			voucher.save()

	def test_a_draft_is_left_alone_when_nothing_changed(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.save()  # no error

	def test_a_late_invoice_makes_the_draft_fail_at_submit(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.cost_invoice(dossier, ("Assurance", 50))
		voucher.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			voucher.submit()

	def received_with_a_second_item(self, second_is_stock):
		"""Two items received (100 x 2.5 EUR and 10 x 5 EUR); the second is flipped to non-stock after."""
		from trade_import.tests.test_dossier_importation import make_order

		if not frappe.db.exists("Item", "_Test DI Item B"):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": "_Test DI Item B",
					"item_name": "_Test DI Item B",
					"item_group": frappe.db.get_value("Item", self.item_code, "item_group"),
					"stock_uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
					"is_stock_item": 1,
				}
			).insert(ignore_permissions=True)
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg"})
		dossier = self.dossier()
		goods = self.order(qty=100, price=2.5)
		second = make_order(
			self.supplier_a, "EUR", 10.8, 10, 5.0, "_Test DI Item B", self.warehouse, self.company
		)
		api.add_order_lines(dossier.name, [goods.items[0].name, second.items[0].name])
		for name in api.create_receipts(dossier.name):
			frappe.get_doc("Purchase Receipt", name).submit()
		frappe.db.set_value("Item", "_Test DI Item B", "is_stock_item", 1 if second_is_stock else 0)
		self.addCleanup(frappe.clear_document_cache, "Item", "_Test DI Item B")
		frappe.clear_document_cache("Item", "_Test DI Item B")
		dossier.reload()
		return dossier

	def test_only_stock_items_take_costs(self):
		"""Only stock items enter a Dossier (owner decision 2026-11-28): a service line is refused there."""
		from trade_import.tests.test_dossier_importation import make_order

		service = make_order(
			self.supplier_a, "EUR", 10.8, 1, 50.0, "_Test DI Freight", self.warehouse, self.company
		)
		dossier = self.dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "Seuls les articles stockés"):
			api.add_order_lines(dossier.name, [service.items[0].name])

	def test_an_item_made_non_stock_after_its_receipt_takes_no_cost(self):
		"""The voucher keeps its own stock-item guard for an item card changed after the receipt."""
		dossier = self.received_with_a_second_item(second_is_stock=False)
		self.cost_invoice(dossier, ("Fret international", 400), ("Assurance", 100))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual([i.item_code for i in voucher.items], [self.item_code])
		self.assertEqual(flt(voucher.items[0].applicable_charges), 500)

	def test_nothing_to_value_without_a_stock_item(self):
		dossier = self.received_with_a_second_item(second_is_stock=False)
		frappe.db.set_value("Item", self.item_code, "is_stock_item", 0)
		frappe.clear_document_cache("Item", self.item_code)
		self.cost_invoice(dossier, ("Fret international", 400))
		with self.assertRaisesRegex(frappe.ValidationError, "Aucun article stocké"):
			costs.create_voucher(dossier.name)

	def test_get_split_rows_lists_only_the_stock_rows(self):
		dossier = self.received_with_a_second_item(second_is_stock=False)
		rows = api.get_split_rows(dossier.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(
			set(rows[0]),
			{"purchase_receipt_item", "item_code", "qty", "poids_kg", "base_net_amount"},
		)
		stock_row = next(r for r in dossier.receptions if r.item_code == self.item_code)
		self.assertEqual(rows[0]["item_code"], self.item_code)
		self.assertEqual(rows[0]["purchase_receipt_item"], stock_row.purchase_receipt_item)
		self.assertEqual(flt(rows[0]["qty"]), flt(stock_row.stock_qty))
		self.assertEqual(flt(rows[0]["poids_kg"]), flt(stock_row.poids_kg))
		self.assertEqual(flt(rows[0]["base_net_amount"]), flt(stock_row.base_net_amount))

	def test_get_split_rows_is_empty_without_a_stock_row(self):
		dossier = self.received_with_a_second_item(second_is_stock=False)
		frappe.db.set_value("Item", self.item_code, "is_stock_item", 0)
		frappe.clear_document_cache("Item", self.item_code)
		self.assertEqual(api.get_split_rows(dossier.name), [])

	def test_get_split_rows_needs_read_permission_on_the_dossier(self):
		dossier = self.received_with_a_second_item(second_is_stock=True)
		email = "_test_di_nobody@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Test DI Nobody", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		admin = frappe.session.user
		frappe.set_user(email)
		try:
			with self.assertRaises(frappe.PermissionError):
				api.get_split_rows(dossier.name)
		finally:
			frappe.set_user(admin)

	def test_a_submitted_cost_invoice_stays_on_its_dossier(self):
		dossier = self.weighted_dossier()
		other = self.dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		invoice.dossier_importation = other.name
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être changé"):
			invoice.save()

	def test_a_cost_type_without_a_line_gets_a_clear_message(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.db.delete("Dossier Importation Frais", {"parent": dossier.name})
		with self.assertRaisesRegex(frappe.ValidationError, "ligne de frais"):
			costs.create_voucher(dossier.name)

	def test_a_cost_line_cannot_use_a_tax_account(self):
		dossier = self.weighted_dossier()
		tax_account = frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Tax", "is_group": 0}, "name"
		)
		with self.assertRaisesRegex(frappe.ValidationError, "TVA à l'importation récupérable"):
			self.cost_invoice(dossier, ("Fret international", 400, tax_account))

	def test_a_cost_line_cannot_be_a_stock_item(self):
		dossier = self.weighted_dossier()
		frappe.db.set_value("Item", "_Test DI Freight", "is_stock_item", 1)
		with self.assertRaisesRegex(frappe.ValidationError, "article de service"):
			self.cost_invoice(dossier, ("Fret international", 400))

	def test_a_cost_line_cannot_use_an_asset_account(self):
		dossier = self.weighted_dossier()
		transit = self.make_account("_Test DI Transit", root_type="Asset")  # a TVA "transitoire" stand-in
		with self.assertRaisesRegex(frappe.ValidationError, "compte de charges"):
			self.cost_invoice(dossier, ("Fret international", 400, transit))

	def test_a_cost_line_on_an_expense_account_is_accepted(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400, self.make_account("_Test DI Cost")))
		self.assertEqual(invoice.docstatus, 1)
		self.cost_invoice(dossier, ("Assurance", 10))  # the company's own expense account too

	def test_unsuitable_expense_account_types_are_refused(self):
		dossier = self.weighted_dossier()
		for account_type in ("Depreciation", "Round Off", "Stock Adjustment"):
			with self.subTest(account_type=account_type):
				account = self.make_account(f"_Test DI {account_type}", account_type=account_type)
				with self.assertRaisesRegex(
					frappe.ValidationError, "ne convient pas à un frais d'importation"
				):
					self.cost_invoice(dossier, ("Fret international", 400, account))

	def test_a_closed_dossier_accepts_no_new_voucher(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		with self.assertRaisesRegex(frappe.ValidationError, "est clôturé"):
			costs.create_voucher(dossier.name)

	def test_a_closed_dossier_cannot_have_a_voucher_cancelled(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		with self.assertRaisesRegex(frappe.ValidationError, "est clôturé"):
			voucher.cancel()

	def test_a_cost_invoice_on_a_closed_dossier_is_refused(self):
		dossier = self.weighted_dossier()
		draft = self.cost_invoice(dossier, ("Fret international", 400), submit=False)
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		with self.assertRaisesRegex(frappe.ValidationError, "clôturé"):
			draft.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "clôturé"):
			self.cost_invoice(dossier, ("Assurance", 10))

	def test_vouchers_are_cancelled_newest_first(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		first = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		first.submit()
		self.cost_invoice(dossier, ("Assurance", 50))
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		second.submit()
		first.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "plus récent"):
			first.cancel()
		second.cancel()
		first.reload()
		first.cancel()
		self.assertEqual(first.docstatus, 2)

	def test_the_dossier_of_a_submitted_voucher_cannot_change(self):
		dossier = self.weighted_dossier()
		other = self.dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		voucher.dossier_importation = other.name
		with self.assertRaises(frappe.UpdateAfterSubmitError):
			voucher.save()

	def test_a_broken_credit_note_list_gets_a_french_message(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.avoirs_frais = "{pas du json"
		with self.assertRaisesRegex(frappe.ValidationError, "liste valide"):
			voucher.save()

	def test_the_expense_account_of_a_submitted_cost_line_cannot_change(self):
		dossier = self.weighted_dossier()
		other = self.make_account("_Test DI Other Cost")
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		invoice.items[0].expense_account = other
		with self.assertRaisesRegex(frappe.ValidationError, "compte de charges d'une ligne de frais validée"):
			invoice.save()
		invoice.reload()
		credit = self.credit_note(invoice, 0.25)
		credit.items[0].expense_account = other
		with self.assertRaisesRegex(frappe.ValidationError, "compte de charges d'une ligne de frais validée"):
			credit.save()

	def test_a_draft_whose_charges_are_not_in_company_currency_is_refused(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400), ("Droits de douane", 200))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		rows = {row.description: row for row in voucher.taxes}
		# the amounts and the total (200 + 400 = 600) stay, only the exchange rates differ
		for description, rate in (("Fret international", 0.5), ("Droits de douane", 2)):
			rows[description].account_currency = "EUR"
			rows[description].exchange_rate = rate
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			voucher.save()


class TestVoucherLedger(CostTestCase):
	GOODS = 2700
	COSTS = 670

	def setUp(self):
		super().setUp()
		self.addCleanup(self._reset_perpetual_flag)
		self.cost_account = self.make_account("_Test DI Cost Expense")
		self.abbr = frappe.get_cached_value("Company", self.company, "abbr")
		self.vat = f"VAT 20% - {self.abbr}"

	def _reset_perpetual_flag(self):
		frappe.local.enable_perpetual_inventory = {}

	def account(self, account_type):
		return frappe.db.get_value(
			"Account", {"company": self.company, "account_type": account_type, "is_group": 0}, "name"
		)

	def set_perpetual(self, on):
		frappe.db.set_value(
			"Company",
			self.company,
			{
				"enable_perpetual_inventory": 1 if on else 0,
				"default_inventory_account": self.account("Stock"),
				"stock_received_but_not_billed": self.account("Stock Received But Not Billed"),
			},
		)
		frappe.clear_document_cache("Company", self.company)
		frappe.local.enable_perpetual_inventory = {}

	def balance(self, account):
		rows = frappe.get_all(
			"GL Entry",
			filters={"account": account, "company": self.company, "is_cancelled": 0},
			fields=["debit", "credit"],
		)
		return flt(sum(r.debit for r in rows) - sum(r.credit for r in rows), 2)

	def stock_value(self, dossier):
		receipts = list({row.purchase_receipt for row in dossier.receptions})
		rows = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": ("in", receipts), "is_cancelled": 0},
			fields=["stock_value_difference"],
		)
		return flt(sum(r.stock_value_difference for r in rows), 2)

	def assert_item_values(self, dossier, expected):
		"""Literal check per receipt item: {goods amount: (landed cost voucher amount, stock value)}.

		The stock value is the sum of the item's Stock Ledger Entries, so a swap of charges between
		two items fails.
		"""
		self.assertEqual(sorted(flt(r.base_net_amount) for r in dossier.receptions), sorted(expected))
		for row in dossier.receptions:
			landed, value = expected[flt(row.base_net_amount)]
			label = f"item of {row.base_net_amount}"
			self.assertEqual(
				flt(
					frappe.db.get_value(
						"Purchase Receipt Item", row.purchase_receipt_item, "landed_cost_voucher_amount"
					),
					2,
				),
				landed,
				label,
			)
			rows = frappe.get_all(
				"Stock Ledger Entry",
				filters={"voucher_detail_no": row.purchase_receipt_item, "is_cancelled": 0},
				fields=["stock_value_difference"],
			)
			self.assertEqual(flt(sum(r.stock_value_difference for r in rows), 2), value, label)

	def vat_taxes(self):
		return [
			{
				"category": "Total",
				"add_deduct_tax": "Add",
				"charge_type": "On Net Total",
				"account_head": self.vat,
				"description": "TVA 20 %",
				"rate": 20,
			}
		]

	def scenario(self):
		"""100 x 2.5 EUR at 10.8 (2700), a cost invoice of 400 + 270 and 20 % TVA, one voucher."""
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		invoice = self.cost_invoice(
			dossier,
			("Fret international", 400, self.cost_account),
			("Droits de douane", 270, self.cost_account),
			taxes=self.vat_taxes(),
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		return dossier, invoice, voucher

	def test_perpetual_inventory_on(self):
		self.set_perpetual(True)
		dossier, invoice, voucher = self.scenario()
		self.assertEqual(self.balance(self.cost_account), 0)  # invoice debit, voucher credit
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS + self.COSTS)
		self.assertEqual(self.balance(self.vat), 134)
		self.assertEqual(
			frappe.db.count("GL Entry", {"account": self.vat, "voucher_no": invoice.name, "is_cancelled": 0}),
			1,
		)
		self.assertEqual(self.stock_value(dossier), self.GOODS + self.COSTS)
		self.assert_item_values(dossier, {2700: (670, 3370)})
		voucher.cancel()
		self.assertEqual(self.balance(self.cost_account), self.COSTS)
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS)
		self.assertEqual(self.balance(self.vat), 134)
		self.assertEqual(self.stock_value(dossier), self.GOODS)
		self.assert_item_values(dossier, {2700: (0, 2700)})

	def test_perpetual_inventory_off(self):
		self.set_perpetual(False)
		dossier, _invoice, voucher = self.scenario()
		# the voucher posts nothing (ERPNext would post under the Purchase Receipt): the stock account
		# is untouched and the cost stays on the expense account
		self.assertEqual(self.balance(self.account("Stock")), 0)
		self.assertEqual(self.balance(self.cost_account), self.COSTS)
		self.assertEqual(
			frappe.db.count(
				"GL Entry", {"voucher_no": dossier.receptions[0].purchase_receipt, "is_cancelled": 0}
			),
			0,
		)
		self.assertEqual(self.stock_value(dossier), self.GOODS + self.COSTS)
		self.assert_item_values(dossier, {2700: (670, 3370)})
		voucher.cancel()
		self.assertEqual(self.stock_value(dossier), self.GOODS)
		self.assert_item_values(dossier, {2700: (0, 2700)})

	def test_two_items_in_one_voucher(self):
		self.set_perpetual(True)
		dossier = self.two_item_dossier()  # 2700 + 990
		self.cost_invoice(
			dossier, ("Fret international", 200, self.cost_account), ("Assurance", 36.9, self.cost_account)
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(self.account("Stock")), 3690 + 236.9)
		self.assertEqual(self.stock_value(dossier), 3690 + 236.9)
		# freight by weight: 100 each; insurance by value: 27.00 on the 2700 item, 9.90 on the 990 one
		self.assert_item_values(dossier, {2700: (127, 2827), 990: (109.9, 1099.9)})
		self.assertEqual(sorted(flt(i.applicable_charges) for i in voucher.items), [109.9, 127.0])

	def test_a_positive_total_with_a_negative_row(self):
		self.set_perpetual(True)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400, self.cost_account))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		credit = self.credit_note(invoice, 0.25)  # -100 freight
		self.cost_invoice(dossier, ("Droits de douane", 300, self.cost_account))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			{t.description: flt(t.amount) for t in voucher.taxes},
			{"Fret international": -100, "Droits de douane": 300},
		)
		self.assertEqual(json.loads(voucher.avoirs_frais), [credit.name])
		voucher.submit()
		dossier.reload()
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS + 400 + 200)
		self.assert_item_values(dossier, {2700: (600, 3300)})

	def test_a_netted_credit_note_is_posted(self):
		self.set_perpetual(True)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400, self.cost_account))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		self.credit_note(invoice, 0.25)  # -100
		self.cost_invoice(
			dossier, ("Fret international", 150, self.cost_account), ("Assurance", 50, self.cost_account)
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			{t.description: flt(t.amount) for t in voucher.taxes}, {"Fret international": 50, "Assurance": 50}
		)
		voucher.submit()
		dossier.reload()
		self.assertEqual((dossier.couts_finalises, dossier.status), (1, "Coûts finalisés"))
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS + 400 + 100)
		self.assert_item_values(dossier, {2700: (500, 3200)})

	def test_a_negative_voucher_on_one_account_is_merged_and_posted(self):
		self.set_perpetual(True)
		dossier, invoice, _ = self.scenario()
		self.credit_note(invoice, 0.25)  # -100 freight, -67.50 duties, same account
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			[(t.description, flt(t.amount)) for t in voucher.taxes],
			[("Droits de douane, Fret international", -167.5)],
		)
		voucher.submit()
		dossier.reload()
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS + self.COSTS - 167.5)
		self.assert_item_values(dossier, {2700: (502.5, 3202.5)})

	def test_a_cost_line_on_an_included_in_valuation_account_posts(self):
		self.set_perpetual(True)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		included = self.make_account("_Test DI Included", account_type="Expenses Included In Valuation")
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400, included), ("Droits de douane", 270, included))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		self.assertEqual(self.balance(included), 0)
		self.assertEqual(self.balance(self.account("Stock")), 2700 + 670)
		self.assert_item_values(dossier, {2700: (670, 3370)})

	def test_mixed_signs_over_two_accounts_and_two_items(self):
		self.set_perpetual(True)
		dossier = self.two_item_dossier()  # 2700 and 990, 100 kg each
		freight_account = self.make_account("_Test DI Freight A")
		customs_account = self.make_account("_Test DI Customs B")
		invoice = self.cost_invoice(dossier, ("Fret international", 400, freight_account))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		self.credit_note(invoice, 0.25)  # freight -100 on account A: -50 on each item by weight
		self.cost_invoice(dossier, ("Droits de douane", 300, customs_account))  # +300 by value
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			sorted((t.expense_account, flt(t.amount)) for t in voucher.taxes),
			sorted([(freight_account, -100), (customs_account, 300)]),
		)
		voucher.submit()
		dossier.reload()
		# ERPNext books the summed (item, account) entries, each rounded on its own
		# (stock_controller.get_item_account_wise_lcv_entries): account A gets -84.755 and -15.245,
		# which can drift by a cent. The 0.01 bound holds because each receipt has one item.
		freight, customs = self.balance(freight_account), self.balance(customs_account)
		self.assertAlmostEqual(freight, 0, delta=0.01)
		self.assertAlmostEqual(customs, 0, delta=0.01)
		receipts = list({row.purchase_receipt for row in dossier.receptions})
		round_off = frappe.get_all(
			"GL Entry",
			filters={
				"account": frappe.get_cached_value("Company", self.company, "round_off_account"),
				"voucher_no": ("in", receipts),
				"is_cancelled": 0,
			},
			fields=["debit", "credit"],
		)
		round_off_balance = sum(r.debit - r.credit for r in round_off)
		self.assertEqual(flt(freight + customs + round_off_balance, 2), 0)
		self.assertEqual(self.balance(self.account("Stock")), 3690 + 400 + 200)
		# 2700 item: 200 - 50 + 219.51 (300 x 2700 / 3690); 990 item: 200 - 50 + 80.49
		self.assert_item_values(dossier, {2700: (369.51, 3069.51), 990: (230.49, 1220.49)})

	def credit_note_run(self, perpetual):
		self.set_perpetual(perpetual)
		dossier, invoice, _ = self.scenario()
		self.credit_note(invoice, 0.25, only="Fret international")  # 100 back
		self.assertEqual(self.balance(self.vat), 134 - 20)  # the credit note reverses its TVA
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		second.submit()
		dossier.reload()
		self.assertEqual(self.stock_value(dossier), self.GOODS + self.COSTS - 100)
		self.assert_item_values(dossier, {2700: (570, 3270)})
		if perpetual:
			self.assertEqual(self.balance(self.account("Stock")), self.GOODS + self.COSTS - 100)
			# invoice 670 - credit note 100 - first voucher 670 + second voucher (-100 stock, +100 expense)
			self.assertEqual(self.balance(self.cost_account), 0)
		else:
			self.assertEqual(self.balance(self.account("Stock")), 0)
			self.assertEqual(self.balance(self.cost_account), self.COSTS - 100)
		second.cancel()
		self.assertEqual(self.stock_value(dossier), self.GOODS + self.COSTS)
		self.assert_item_values(dossier, {2700: (670, 3370)})
		self.assertEqual(self.balance(self.vat), 114)
		if perpetual:
			self.assertEqual(self.balance(self.account("Stock")), self.GOODS + self.COSTS)
			self.assertEqual(self.balance(self.cost_account), -100)  # the credit note stands alone again
		else:
			self.assertEqual(self.balance(self.cost_account), self.COSTS - 100)

	def test_a_credit_note_with_perpetual_inventory_on(self):
		self.credit_note_run(True)

	def test_a_credit_note_with_perpetual_inventory_off(self):
		self.credit_note_run(False)

	def test_a_cost_invoice_and_a_cash_cost_in_one_voucher(self):
		self.set_perpetual(True)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		cash_account = frappe.get_cached_value("Company", self.company, "default_cash_account")
		cash_before = self.balance(cash_account)
		cash_expense = self.make_account("_Test DI Cash Expense")
		self.cost_invoice(dossier, ("Fret international", 400, self.cost_account))
		costs.create_cash_cost(
			dossier.name,
			"Transport local",
			150,
			"Manutention au port, bon n° 12",
			self.receipt(),
			expense_account=cash_expense,
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			sorted((t.expense_account, flt(t.amount)) for t in voucher.taxes),
			sorted([(self.cost_account, 400), (cash_expense, 150)]),
		)
		voucher.submit()
		dossier.reload()
		# each account is debited by its own document and credited by the voucher for the same amount
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(cash_expense), 0)
		self.assertEqual(self.balance(cash_account) - cash_before, -150)
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS + 550)
		self.assertEqual(self.stock_value(dossier), self.GOODS + 550)
		self.assert_item_values(dossier, {2700: (550, 3250)})
		self.assertEqual(sum(flt(r.montant_comptabilise) for r in dossier.frais), 550)

	def test_a_cost_invoice_in_euros_is_charged_in_dirhams(self):
		"""A forwarder billing 40 EUR at 10.85: the voucher charges 434 MAD and clears the expense account."""
		self.set_perpetual(True)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		forwarder = make_supplier("_Test DI Forwarder EUR", "EUR")
		# ERPNext wants a payable account in the invoice currency
		payable_group = frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Liability", "is_group": 1}, "name"
		)
		payable = frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": "_Test DI Creditors EUR",
				"parent_account": payable_group,
				"company": self.company,
				"account_type": "Payable",
				"account_currency": "EUR",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.clear_document_cache, "Account", payable.name)
		invoice = self.cost_invoice(
			dossier,
			("Fret international", 40, self.cost_account),
			supplier=forwarder,
			currency="EUR",
			conversion_rate=10.85,
			credit_to=payable.name,
		)
		self.assertEqual(flt(invoice.base_net_total), 434)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(
			[(t.expense_account, flt(t.amount), flt(t.base_amount)) for t in voucher.taxes],
			[(self.cost_account, 434, 434)],
		)
		self.assertEqual(
			[(v.vendor_invoice, flt(v.amount)) for v in voucher.vendor_invoices], [(invoice.name, 434)]
		)
		voucher.submit()
		dossier.reload()
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(self.account("Stock")), self.GOODS + 434)
		self.assertEqual(self.stock_value(dossier), self.GOODS + 434)
		self.assert_item_values(dossier, {2700: (434, 3134)})
		self.assertEqual(flt(dossier.frais[0].montant_comptabilise), 434)

	def test_a_claimed_cost_invoice_cannot_be_cancelled(self):
		self.set_perpetual(True)
		_dossier, invoice, voucher = self.scenario()
		invoice.reload()
		with self.assertRaises(frappe.LinkExistsError) as ctx:
			invoice.cancel()
		self.assertIn(voucher.name, str(ctx.exception))

	def test_a_cancelled_voucher_amended_and_submitted_again_posts_the_same(self):
		self.set_perpetual(True)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400, self.cost_account))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		credit = self.credit_note(invoice, 0.25)  # -100 freight
		cash = costs.create_cash_cost(
			dossier.name,
			"Transport local",
			150,
			"Manutention au port, bon n° 12",
			self.receipt(),
			expense_account=self.cost_account,
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		expected = {2700: (450, 3150)}  # 400 - 100 + 150
		self.assert_item_values(dossier, expected)
		posted = (
			self.balance(self.cost_account),
			self.balance(self.account("Stock")),
			self.stock_value(dossier),
		)
		self.assertEqual(posted, (0, self.GOODS + 450, self.GOODS + 450))
		voucher.cancel()
		dossier.reload()
		self.assert_item_values(dossier, {2700: (400, 3100)})
		# what the desk's Amend does: a copy of the cancelled voucher, no_copy fields included
		amended = frappe.copy_doc(voucher)
		amended.amended_from = voucher.name
		amended.docstatus = 0
		for row in amended.get_all_children():
			row.docstatus = 0
		amended.insert()
		self.assertEqual(
			(
				amended.dossier_importation,
				json.loads(amended.avoirs_frais),
				json.loads(amended.entrees_especes),
			),
			(dossier.name, [credit.name], [cash]),
		)
		amended.submit()
		dossier.reload()
		self.assert_item_values(dossier, expected)
		self.assertEqual(
			(self.balance(self.cost_account), self.balance(self.account("Stock")), self.stock_value(dossier)),
			posted,
		)
		self.assertEqual((dossier.couts_finalises, dossier.status), (1, "Coûts finalisés"))

	def test_a_cash_cost_with_perpetual_inventory_off(self):
		self.set_perpetual(False)
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.received_dossier()
		cash_account = frappe.get_cached_value("Company", self.company, "default_cash_account")
		cash_before = self.balance(cash_account)
		costs.create_cash_cost(
			dossier.name,
			"Transport local",
			150,
			"Manutention au port, bon n° 12",
			self.receipt(),
			expense_account=self.cost_account,
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		# the voucher posts nothing: the expense account keeps the cost, the stock account is untouched
		self.assertEqual(frappe.db.count("GL Entry", {"voucher_no": voucher.name, "is_cancelled": 0}), 0)
		self.assertEqual(self.balance(self.cost_account), 150)
		self.assertEqual(self.balance(cash_account) - cash_before, -150)
		self.assertEqual(self.balance(self.account("Stock")), 0)
		self.assertEqual(self.stock_value(dossier), self.GOODS + 150)
		self.assert_item_values(dossier, {2700: (150, 2850)})

	def test_a_cash_cost_is_split_by_weight_over_two_items(self):
		"""100 units (2700, 100 kg) and 60 units (594, 120 kg typed from the packing list).

		The method of "Transport local" is by weight: 220 gives 100 and 120. By quantity it would
		give 137.50 and 82.50, by value 180.33 and 39.67.
		"""
		self.set_perpetual(True)
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg"})
		dossier = self.dossier()
		a = self.order(qty=100, price=2.5)
		b = self.order(supplier="_Test DI Supplier B", currency="USD", rate=9.9, qty=60, price=1.0)
		api.add_order_lines(dossier.name, [a.items[0].name])
		api.add_order_lines(dossier.name, [b.items[0].name])
		dossier.reload()
		dossier.articles[1].poids_kg = 120
		dossier.save()
		for name in api.create_receipts(dossier.name):
			frappe.get_doc("Purchase Receipt", name).submit()
		dossier.reload()
		cash_account = frappe.get_cached_value("Company", self.company, "default_cash_account")
		cash_before = self.balance(cash_account)
		costs.create_cash_cost(
			dossier.name,
			"Transport local",
			220,
			"Manutention au port, bon n° 12",
			self.receipt(),
			expense_account=self.cost_account,
		)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		self.assertEqual(self.balance(self.cost_account), 0)
		self.assertEqual(self.balance(cash_account) - cash_before, -220)
		self.assertEqual(self.balance(self.account("Stock")), 3294 + 220)
		receipts = list({row.purchase_receipt for row in dossier.receptions})
		stock_debit = frappe.get_all(
			"GL Entry",
			filters={
				"account": self.account("Stock"),
				"voucher_no": ("in", receipts),
				"is_cancelled": 0,
			},
			fields=["debit"],
		)
		self.assertEqual(flt(sum(r.debit for r in stock_debit), 2), 3294 + 220)
		self.assertEqual(self.stock_value(dossier), 3294 + 220)
		self.assert_item_values(dossier, {2700: (100, 2800), 594: (120, 714)})


class TestCashCosts(CostTestCase):
	def weighted_dossier(self):
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		return self.received_dossier()

	def cash(
		self,
		dossier,
		type_frais="Transport local",
		amount=150,
		description="Manutention au port, bon n° 12",
		justificatif=None,
		**fields,
	):
		if justificatif is None:
			justificatif = self.receipt()
		return costs.create_cash_cost(dossier.name, type_frais, amount, description, justificatif, **fields)

	def rows(self, debit_account=None, credit_account=None, debit=40, credit=40):
		cash = frappe.get_cached_value("Company", self.company, "default_cash_account")
		expense = frappe.get_cached_value("Company", self.company, "default_expense_account")
		cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		return [
			{
				"account": debit_account or expense,
				"debit_in_account_currency": debit,
				"debit": debit,
				"cost_center": cost_center,
			},
			{
				"account": credit_account or cash,
				"credit_in_account_currency": credit,
				"credit": credit,
				"cost_center": cost_center,
			},
		]

	def hand_made_entry(self, dossier, rows=None, **fields):
		"""A valid hand-made cash cost; each test changes one thing."""
		values = {
			"doctype": "Journal Entry",
			"voucher_type": "Cash Entry",
			"company": self.company,
			"posting_date": frappe.utils.nowdate(),
			"type_frais_importation": "Autre",
			"dossier_importation": dossier.name,
			"user_remark": "Frais de manutention, reçu n° 14",
			"justificatif": self.receipt(),
			"accounts": rows or self.rows(),
		}
		values.update(fields)
		return frappe.get_doc(values)

	def test_a_cash_cost_is_a_submitted_cash_entry_linked_to_the_dossier(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt()
		name = self.cash(dossier, justificatif=receipt)
		entry = frappe.get_doc("Journal Entry", name)
		self.assertEqual(
			(entry.docstatus, entry.voucher_type, entry.dossier_importation), (1, "Cash Entry", dossier.name)
		)
		self.assertEqual(entry.type_frais_importation, "Transport local")
		self.assertEqual(entry.justificatif, receipt)
		self.assertEqual(entry.user_remark, "Manutention au port, bon n° 12")
		self.assertEqual(flt(entry.total_debit), 150)
		credit = next(a for a in entry.accounts if flt(a.credit) > 0)
		self.assertEqual(
			credit.account, frappe.get_cached_value("Company", self.company, "default_cash_account")
		)

	def test_it_sets_the_actual_amount_like_an_invoice(self):
		dossier = self.weighted_dossier()
		self.cash(dossier)
		self.cost_invoice(dossier, ("Transport local", 50))
		dossier.reload()
		row = dossier.frais[0]
		self.assertEqual(
			(row.type_frais, flt(row.montant_reel), row.methode), ("Transport local", 200, "Poids")
		)

	def test_what_is_needed_to_record_it(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "montant"):
			self.cash(dossier, amount=0)
		with self.assertRaisesRegex(frappe.ValidationError, "description"):
			self.cash(dossier, description="  ")
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			self.cash(dossier, justificatif="")

	def test_a_closed_dossier_takes_no_cash_cost(self):
		dossier = self.weighted_dossier()
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		with self.assertRaisesRegex(frappe.ValidationError, "clôtur"):
			self.cash(dossier)

	def test_a_hand_made_entry_with_a_cost_type_needs_the_rules(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "dossier"):
			self.hand_made_entry(dossier, dossier_importation=None).insert()
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			self.hand_made_entry(dossier, justificatif=None).insert()

	def test_a_hand_made_entry_crediting_a_non_cash_account_is_refused(self):
		dossier = self.weighted_dossier()
		other = self.make_account("_Test DI Not Cash", root_type="Asset")
		entry = self.hand_made_entry(dossier, rows=self.rows(credit_account=other))
		with self.assertRaisesRegex(frappe.ValidationError, "caisse ou de banque"):
			entry.insert()

	def test_a_cash_entry_on_a_tax_account_is_refused(self):
		dossier = self.weighted_dossier()
		tax = self.make_account("_Test DI Tax Account", root_type="Liability", account_type="Tax")
		entry = self.hand_made_entry(dossier, rows=self.rows(debit_account=tax))
		with self.assertRaisesRegex(frappe.ValidationError, "compte de taxe"):
			entry.insert()

	def test_a_hand_made_entry_must_be_a_cash_entry(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "Écriture de caisse"):
			self.hand_made_entry(dossier, voucher_type="Journal Entry").insert()

	def test_a_hand_made_entry_needs_a_description(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "description"):
			self.hand_made_entry(dossier, user_remark="  ").insert()

	def test_a_hand_made_entry_has_a_single_debit_line(self):
		dossier = self.weighted_dossier()
		rows = self.rows(debit=20, credit=40)
		rows.insert(1, dict(rows[0]))
		with self.assertRaisesRegex(frappe.ValidationError, "une seule ligne au débit"):
			self.hand_made_entry(dossier, rows=rows).insert()

	def test_a_hand_made_entry_needs_a_dossier_of_the_same_company(self):
		dossier = self.weighted_dossier()
		frappe.db.set_value("Dossier Importation", dossier.name, "company", "_Test DI Other Company")
		with self.assertRaisesRegex(frappe.ValidationError, "autre société"):
			self.hand_made_entry(dossier).insert()

	def test_a_hand_made_entry_on_a_closed_dossier_is_refused(self):
		dossier = self.weighted_dossier()
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		with self.assertRaisesRegex(frappe.ValidationError, "clôtur"):
			self.hand_made_entry(dossier).insert()

	def test_a_dossier_on_an_entry_needs_a_cost_type(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "type de frais"):
			self.hand_made_entry(dossier, type_frais_importation=None).insert()

	def test_a_cost_type_that_demands_an_invoice_cannot_be_paid_in_cash(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être payé en espèces"):
			self.cash(dossier, "Droits de douane")
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être payé en espèces"):
			self.hand_made_entry(dossier, type_frais_importation="Droits de douane").insert()

	def test_a_negative_debit_row_is_refused(self):
		dossier = self.weighted_dossier()
		rows = self.rows(debit=100, credit=60)
		rows.append({**rows[0], "debit_in_account_currency": -40, "debit": -40})
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			self.hand_made_entry(dossier, rows=rows).insert()

	def test_a_negative_credit_row_is_refused(self):
		dossier = self.weighted_dossier()
		rows = self.rows(debit=100, credit=140)
		rows.append({**rows[1], "credit_in_account_currency": -40, "credit": -40})
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			self.hand_made_entry(dossier, rows=rows).insert()

	def test_a_row_must_have_exactly_one_side(self):
		# ERPNext refuses a two-sided or an empty row before our hook runs on a saved entry:
		# the hook is called directly to pin our own message
		dossier = self.weighted_dossier()
		both = self.rows()
		both[1].update(debit_in_account_currency=10, debit=10)
		with self.assertRaisesRegex(frappe.ValidationError, "au débit ou au crédit"):
			costs.cash_entry_validate(self.hand_made_entry(dossier, rows=both))
		empty = self.rows()
		empty.append({**empty[1], "credit_in_account_currency": 0, "credit": 0})
		with self.assertRaisesRegex(frappe.ValidationError, "ni aucun"):
			costs.cash_entry_validate(self.hand_made_entry(dossier, rows=empty))

	def test_erpnext_refuses_a_two_sided_or_an_empty_row_first(self):
		dossier = self.weighted_dossier()
		both = self.rows()
		both[1].update(debit_in_account_currency=10, debit=10)
		with self.assertRaisesRegex(frappe.ValidationError, "credit and debit same account"):
			self.hand_made_entry(dossier, rows=both).insert()
		empty = self.rows()
		empty.append({**empty[1], "credit_in_account_currency": 0, "credit": 0})
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be zero"):
			self.hand_made_entry(dossier, rows=empty).insert()

	def test_a_receipt_must_be_an_uploaded_file(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			self.cash(dossier, justificatif="/files/recu-inexistant.pdf")
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			self.cash(dossier, justificatif="https://example.com/recu.pdf")
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			self.hand_made_entry(dossier, justificatif="/files/recu-inexistant.pdf").insert()

	def test_a_cash_entry_is_in_company_currency_only(self):
		dossier = self.weighted_dossier()
		entry = self.hand_made_entry(dossier, multi_currency=1)
		with self.assertRaisesRegex(frappe.ValidationError, "devise de la société"):
			costs.cash_entry_validate(entry)
		foreign = self.make_account("_Test DI Euro Cash", root_type="Asset", account_type="Cash")
		frappe.db.set_value("Account", foreign, "account_currency", "EUR")
		frappe.clear_document_cache("Account", foreign)
		entry = self.hand_made_entry(dossier, rows=self.rows(credit_account=foreign))
		with self.assertRaisesRegex(frappe.ValidationError, "devise de la société"):
			costs.cash_entry_validate(entry)

	def test_a_cash_entry_cannot_be_dated_in_the_future(self):
		dossier = self.weighted_dossier()
		entry = self.hand_made_entry(dossier, posting_date=frappe.utils.add_days(frappe.utils.nowdate(), 5))
		with self.assertRaisesRegex(frappe.ValidationError, "dans le futur"):
			entry.insert()

	def test_the_default_expense_account_is_the_first_enabled_valuation_account(self):
		dossier = self.weighted_dossier()
		for name in frappe.get_all(
			"Account",
			filters={"company": self.company, "account_type": "Expenses Included In Valuation"},
			pluck="name",
		):
			frappe.db.set_value("Account", name, "disabled", 1)
		disabled = self.make_account("_Test DI A Disabled", account_type="Expenses Included In Valuation")
		frappe.db.set_value("Account", disabled, "disabled", 1)
		first = self.make_account("_Test DI B Valuation", account_type="Expenses Included In Valuation")
		self.make_account("_Test DI C Valuation", account_type="Expenses Included In Valuation")
		entry = frappe.get_doc("Journal Entry", self.cash(dossier))
		debit = next(row for row in entry.accounts if flt(row.debit) > 0)
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		self.assertEqual(first, f"_Test DI B Valuation - {abbr}")
		self.assertEqual(debit.account, first)

	def reversal(self, make_reverse_journal_entry, name):
		"""What the Reverse button opens; the form fills the date."""
		reversal = make_reverse_journal_entry(name)
		reversal.posting_date = frappe.utils.nowdate()
		return reversal

	def test_a_reversal_of_a_cash_cost_is_refused(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import make_reverse_journal_entry

		dossier = self.weighted_dossier()
		name = self.cash(dossier)
		with self.assertRaisesRegex(frappe.ValidationError, "ne se contre-passe pas"):
			self.reversal(make_reverse_journal_entry, name).insert()
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		with self.assertRaisesRegex(frappe.ValidationError, "ne se contre-passe pas"):
			self.reversal(make_reverse_journal_entry, name).insert()

	def test_the_voucher_includes_cash_costs_and_counts_them_when_submitted(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		cash_entry = self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(voucher.total_taxes_and_charges), 550)
		self.assertEqual([v.vendor_invoice for v in voucher.vendor_invoices], [invoice.name])
		self.assertEqual(json.loads(voucher.entrees_especes), [cash_entry])
		self.assertEqual(flt(voucher.items[0].applicable_charges), 550)
		voucher.submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		self.assertEqual(sum(flt(r.montant_comptabilise) for r in dossier.frais), 550)
		voucher.cancel()
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")
		self.assertEqual(sum(flt(r.montant_comptabilise) for r in dossier.frais), 0)

	def test_a_voucher_can_be_made_of_cash_costs_only(self):
		dossier = self.weighted_dossier()
		self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(len(voucher.vendor_invoices), 0)
		self.assertEqual(flt(voucher.total_taxes_and_charges), 150)

	def test_a_cash_entry_already_in_a_voucher_is_not_taken_again(self):
		dossier = self.weighted_dossier()
		self.cash(dossier, "Transport local", 150)
		first = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		first.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "facture de frais"):
			costs.create_voucher(dossier.name)
		self.cash(dossier, "Autre", 20, "Frais de manutention supplémentaires, reçu n° 13")
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(second.total_taxes_and_charges), 20)

	def test_cancelling_a_cash_entry_takes_it_out_of_the_actual_amount(self):
		dossier = self.weighted_dossier()
		name = self.cash(dossier, "Transport local", 150)
		frappe.get_doc("Journal Entry", name).cancel()
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 0)

	def test_a_late_cash_cost_reopens_a_finalised_dossier_and_gets_its_own_voucher(self):
		dossier = self.weighted_dossier()
		self.cash(dossier, "Transport local", 150)
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		late = self.cash(dossier, "Autre", 20, "Frais de manutention supplémentaires, reçu n° 13")
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")  # like a late invoice
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(second.total_taxes_and_charges), 20)
		self.assertEqual(json.loads(second.entrees_especes), [late])

	def test_a_covered_cash_entry_cannot_be_cancelled_before_its_voucher(self):
		dossier = self.weighted_dossier()
		name = self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "annulez d'abord ce bon"):
			frappe.get_doc("Journal Entry", name).cancel()
		voucher.cancel()
		frappe.get_doc("Journal Entry", name).cancel()
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 0)

	def test_a_submitted_cash_entry_is_not_validated_again(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt()
		entry = frappe.get_doc("Journal Entry", self.cash(dossier, justificatif=receipt))
		# the type is switched off, the receipt is gone and the Dossier is closed afterwards
		frappe.db.set_value("Type Frais Importation", "Transport local", "autorise_especes", 0)
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		for file in frappe.get_all("File", filters={"file_url": receipt}, pluck="name"):
			frappe.delete_doc("File", file, force=True, ignore_permissions=True)
		entry = frappe.get_doc("Journal Entry", entry.name)
		entry.run_method("validate")  # what an after-submit save may trigger
		entry.pay_to_recd_from = "Porteur du port"
		entry.save()
		self.assertEqual(
			frappe.db.get_value("Journal Entry", entry.name, "pay_to_recd_from"), "Porteur du port"
		)

	def test_the_dossier_of_a_submitted_cash_entry_cannot_change(self):
		dossier = self.weighted_dossier()
		other = self.dossier()
		entry = frappe.get_doc("Journal Entry", self.cash(dossier))
		entry.dossier_importation = other.name
		with self.assertRaises(frappe.UpdateAfterSubmitError):
			entry.save()

	def test_the_cost_type_and_the_receipt_of_a_submitted_cash_entry_cannot_change(self):
		dossier = self.weighted_dossier()
		name = self.cash(dossier)
		entry = frappe.get_doc("Journal Entry", name)
		entry.type_frais_importation = "Autre"
		with self.assertRaises(frappe.UpdateAfterSubmitError):
			entry.save()
		entry = frappe.get_doc("Journal Entry", name)
		entry.justificatif = self.receipt("un autre reçu")
		with self.assertRaises(frappe.UpdateAfterSubmitError):
			entry.save()

	def test_a_draft_voucher_is_refused_at_submit_when_a_cash_entry_was_added_after(self):
		dossier = self.weighted_dossier()
		self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.cash(dossier, "Autre", 20, "Frais de manutention supplémentaires, reçu n° 13")
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			voucher.submit()

	def test_a_draft_voucher_whose_cash_list_was_edited_is_refused(self):
		dossier = self.weighted_dossier()
		first = self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.entrees_especes = "[]"
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			voucher.save()
		# a true swap: `first` is covered by a submitted voucher, so the plan of the draft is exactly [other]
		voucher.delete()
		covering = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		covering.submit()
		other = self.cash(dossier, "Transport local", 150)
		draft = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(json.loads(draft.entrees_especes), [other])
		draft.entrees_especes = json.dumps([first])
		with self.assertRaisesRegex(frappe.ValidationError, "ne peut pas être modifié"):
			draft.save()

	def test_the_api_wrapper_records_the_cash_cost_and_returns_the_entry(self):
		dossier = self.weighted_dossier()
		name = api.add_cash_cost(dossier.name, "Autre", 30, "Frais de dossier documentés", self.receipt())
		self.assertEqual(frappe.db.get_value("Journal Entry", name, "dossier_importation"), dossier.name)

	def test_a_user_without_journal_entry_rights_gets_a_permission_error(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt()
		email = "_test_di_buyer@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Test DI Buyer",
					"send_welcome_email": 0,
					"roles": [{"role": "Purchase Manager"}],
				}
			).insert(ignore_permissions=True)
		admin = frappe.session.user
		frappe.set_user(email)
		try:
			with self.assertRaises(frappe.PermissionError):
				api.add_cash_cost(dossier.name, "Autre", 30, "Frais de dossier documentés", receipt)
		finally:
			frappe.set_user(admin)

	def test_closing_is_refused_while_a_cash_entry_is_in_draft(self):
		dossier = self.weighted_dossier()
		self.cash(dossier)
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		draft = self.hand_made_entry(dossier).insert()
		with self.assertRaisesRegex(frappe.ValidationError, "brouillon"):
			api.close_dossier(dossier.name)
		draft.delete()
		api.close_dossier(dossier.name)
		self.assertEqual(frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Clôturé")

	def attachments(self, file_url):
		return [
			(f.attached_to_doctype, f.attached_to_name, f.attached_to_field)
			for f in frappe.get_all(
				"File",
				filters={"file_url": file_url},
				fields=["attached_to_doctype", "attached_to_name", "attached_to_field"],
			)
		]

	# Frappe attaches the file of an Attach field on save (frappe.core.doctype.file.utils.
	# attach_files_to_document): these tests pin that the receipt ends up attached to its entry.
	def test_the_receipt_file_is_attached_to_the_cash_entry(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt("reçu du frais en espèces")
		name = self.cash(dossier, justificatif=receipt)
		self.assertEqual(self.attachments(receipt), [("Journal Entry", name, "justificatif")])

	def test_a_hand_made_entry_gets_its_receipt_attached_on_save(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt("reçu d'une écriture faite à la main")
		entry = self.hand_made_entry(dossier, justificatif=receipt).insert()
		self.assertEqual(self.attachments(receipt), [("Journal Entry", entry.name, "justificatif")])
		entry.submit()
		self.assertEqual(self.attachments(receipt), [("Journal Entry", entry.name, "justificatif")])

	def test_a_receipt_attached_to_another_document_stays_there(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt("reçu joint au dossier")
		frappe.db.set_value(
			"File",
			{"file_url": receipt},
			{"attached_to_doctype": "Dossier Importation", "attached_to_name": dossier.name},
		)
		name = self.cash(dossier, justificatif=receipt)
		self.assertEqual(
			sorted(self.attachments(receipt), key=lambda a: a[0]),
			[("Dossier Importation", dossier.name, None), ("Journal Entry", name, "justificatif")],
		)  # Frappe gives the entry its own File record for the same file


class TestReopen(CostTestCase):
	def closed_dossier(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		api.close_dossier(dossier.name)
		dossier.reload()
		self.assertEqual(dossier.status, "Clôturé")
		return dossier

	def comments(self, dossier):
		return frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Dossier Importation",
				"reference_name": dossier.name,
				"comment_type": "Info",
			},
			pluck="content",
		)

	def status(self, dossier):
		return frappe.db.get_value("Dossier Importation", dossier.name, "status")

	def test_reopening_logs_the_reason_and_computes_the_status_again(self):
		dossier = self.closed_dossier()
		status = api.reopen_dossier(dossier.name, "  Redressement des droits de douane  ")
		self.assertEqual(status, "Coûts finalisés")
		self.assertEqual(self.status(dossier), "Coûts finalisés")
		comments = self.comments(dossier)
		self.assertEqual(len(comments), 1)
		self.assertIn("Dossier rouvert. Motif : Redressement des droits de douane", comments[0])

	def test_the_reason_is_logged_as_an_info_comment_its_author_cannot_edit(self):
		dossier = self.closed_dossier()
		api.reopen_dossier(dossier.name, "Redressement des droits de douane")
		comments = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Dossier Importation", "reference_name": dossier.name},
			fields=["comment_type", "content"],
		)
		reopened = [row for row in comments if "Dossier rouvert" in (row.content or "")]
		# an Info comment is a timeline entry: the form offers no edit of it, unlike a user comment
		self.assertEqual([row.comment_type for row in reopened], ["Info"])

	def test_a_late_cost_is_accepted_after_reopening(self):
		dossier = self.closed_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "clôturé"):
			self.cost_invoice(dossier, ("Droits de douane", 120))
		api.reopen_dossier(dossier.name, "Redressement des droits de douane")
		late = self.cost_invoice(dossier, ("Droits de douane", 120))
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")  # a late invoice reopens the costs
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual([row.vendor_invoice for row in voucher.vendor_invoices], [late.name])

	def test_the_dossier_is_costed_again_and_can_be_closed_again(self):
		dossier = self.closed_dossier()
		before = flt(dossier.prix[0].cout_unitaire)
		api.reopen_dossier(dossier.name, "Redressement")
		self.cost_invoice(dossier, ("Droits de douane", 120))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		self.assertGreater(flt(dossier.prix[0].cout_unitaire), before)
		api.close_dossier(dossier.name)
		self.assertEqual(self.status(dossier), "Clôturé")

	def test_a_reason_is_required(self):
		dossier = self.closed_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "motif"):
			api.reopen_dossier(dossier.name, "   ")
		self.assertEqual(self.status(dossier), "Clôturé")

	def test_only_a_closed_dossier_can_be_reopened(self):
		dossier = self.received_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "n'est pas clôturé"):
			api.reopen_dossier(dossier.name, "Essai")

	def test_other_roles_cannot_reopen(self):
		dossier = self.closed_dossier()
		with as_user(make_user("_test_di_purchase_manager@example.com", "Purchase Manager", case=self)):
			with self.assertRaises(frappe.PermissionError):
				api.reopen_dossier(dossier.name, "Redressement")
		self.assertEqual(self.status(dossier), "Clôturé")

	def test_an_import_manager_can_reopen(self):
		dossier = self.closed_dossier()
		with as_user(make_user("_test_di_import@example.com", "Responsable Import", case=self)):
			self.assertEqual(api.reopen_dossier(dossier.name, "Redressement"), "Coûts finalisés")
		self.assertEqual(self.status(dossier), "Coûts finalisés")
		(comment,) = self.comments(dossier)
		self.assertIn("Dossier rouvert. Motif : Redressement", comment)

	def test_an_import_manager_limited_to_another_company_cannot_reopen_and_does_not_lock(self):
		dossier = self.closed_dossier()
		other = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "_Test DI Other Reopen",
				"abbr": "TDP",
				"default_currency": self.company_currency,
				"country": frappe.db.get_value("Company", self.company, "country"),
			}
		).insert(ignore_permissions=True)
		user = make_user("_test_di_import_other@example.com", "Responsable Import", case=self)
		permission = frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": other.name}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", permission.name, force=True)
		frappe.clear_cache(user=user)
		real_get_doc = frappe.get_doc
		locked = []

		def spy(*args, **kwargs):
			if kwargs.get("for_update"):
				locked.append(args)
			return real_get_doc(*args, **kwargs)

		with as_user(user), patch.object(frappe, "get_doc", spy), self.assertRaises(frappe.PermissionError):
			api.reopen_dossier(dossier.name, "Redressement")
		self.assertEqual(locked, [])
		self.assertEqual(self.status(dossier), "Clôturé")

	def test_the_reason_is_capped_at_500_characters(self):
		dossier = self.closed_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "500"):
			api.reopen_dossier(dossier.name, "x" * 501)
		self.assertEqual(self.status(dossier), "Clôturé")
		self.assertEqual(api.reopen_dossier(dossier.name, "x" * 500), "Coûts finalisés")

	def test_reopen_recomputes_the_status_from_the_documents(self):
		# simulates a voucher cancelled outside the app (a closed Dossier refuses it through the app)
		dossier = self.closed_dossier()
		voucher = frappe.get_all(
			"Landed Cost Voucher",
			filters={"dossier_importation": dossier.name, "docstatus": 1},
			pluck="name",
		)[0]
		# a closed Dossier refuses the cancel through the form: the guard is lifted for this one cancel
		with patch.object(costs, "_check_dossier_open"):
			frappe.get_doc("Landed Cost Voucher", voucher).cancel()
		self.assertEqual(self.status(dossier), "Clôturé")
		self.assertEqual(api.reopen_dossier(dossier.name, "Voucher annulé"), "Réceptionné")
		self.assertEqual(self.status(dossier), "Réceptionné")

	def test_a_plain_save_or_set_value_does_not_reopen(self):
		dossier = self.closed_dossier()
		doc = frappe.get_doc("Dossier Importation", dossier.name)
		doc.status = "Coûts finalisés"
		with self.assertRaisesRegex(frappe.ValidationError, "clôturé"):
			doc.save()
		with self.assertRaises(frappe.ValidationError):
			frappe.client.set_value("Dossier Importation", dossier.name, "status", "Coûts finalisés")
		self.assertEqual(self.status(dossier), "Clôturé")

	def test_the_reason_is_escaped_in_the_comment(self):
		dossier = self.closed_dossier()
		api.reopen_dossier(dossier.name, "<b>Redressement</b>")
		comments = self.comments(dossier)
		self.assertEqual(len(comments), 1)
		self.assertIn("&lt;b&gt;Redressement&lt;/b&gt;", comments[0])
		self.assertNotIn("<b>", comments[0])
