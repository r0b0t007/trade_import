import importlib.util
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return as make_delivery_note_return
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, getdate, nowdate

from trade_import.stock_comptable import get_stock_comptable_qty
from trade_import.tests.utils import _ensure_test_master_data
from trade_import.trade_import.report.stock_vs_stock_comptable.stock_vs_stock_comptable import (
	execute as run_stock_comparison_report,
)


def _get_real_stock_qty(item_code: str, warehouse: str) -> float:
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))


def _allow_invoice_cancellation(test) -> None:
	"""These tests cancel invoices. Where morocco_localization numbers invoices at validation, an
	invoice with a legal number cannot be cancelled: turn that off for this test only (mocked, so
	nothing reaches the site's settings or cache)."""
	if "morocco_localization" not in frappe.get_installed_apps():
		return
	if importlib.util.find_spec("morocco_localization.invoice_numbering") is None:
		return
	patcher = patch("morocco_localization.invoice_numbering.is_enabled", return_value=False)
	patcher.start()
	test.addCleanup(patcher.stop)


class TestStockComptable(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		_allow_invoice_cancellation(self)
		(
			self.company,
			self.currency,
			self.price_list,
			self.warehouse,
			self.item_code,
			self.customer,
		) = _ensure_test_master_data()

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def _receive_stock(self, qty: float, rate: float = 50.0):
		se = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"company": self.company,
				"posting_date": nowdate(),
				"items": [
					{
						"item_code": self.item_code,
						"t_warehouse": self.warehouse,
						"qty": qty,
						"basic_rate": rate,
					}
				],
			}
		).insert()
		se.submit()
		return se

	def _make_sales_order(self, qty: float, rate: float = 100.0):
		so = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"company": self.company,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"customer": self.customer,
				"transaction_date": nowdate(),
				"delivery_date": nowdate(),
				"items": [
					{
						"item_code": self.item_code,
						"warehouse": self.warehouse,
						"qty": qty,
						"rate": rate,
					}
				],
			}
		).insert()
		so.submit()
		return so

	def test_disabled_by_default_does_not_post(self):
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 0, "require_delivery_note_before_invoice": 0},
		):
			self._receive_stock(10)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 0.0)
			self.assertEqual(
				frappe.db.count("Stock Comptable Entry", {"item_code": self.item_code}),
				0,
			)

	def test_bl_moves_stock_only_and_invoice_moves_stock_comptable(self):
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
		):
			self._receive_stock(10)
			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 10.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 10.0)

			so = self._make_sales_order(4)
			dn = make_delivery_note(so.name)
			dn.insert()
			dn.submit()

			# Delivery Note reduces physical stock only; Stock Comptable stays at 10.
			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 6.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 10.0)

			# Report shows the 4-unit difference (delivered, not yet invoiced).
			_, rows, *_ = run_stock_comparison_report(
				{"company": self.company, "item_code": self.item_code, "only_differences": 1}
			)
			self.assertEqual(len(rows), 1)
			self.assertEqual(rows[0].difference, 4.0)

			# Converting BL to Sales Invoice deducts Stock Comptable only.
			si = make_sales_invoice(dn.name)
			si.insert()
			si.submit()

			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 6.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 6.0)

			_, diff_rows, *_ = run_stock_comparison_report(
				{"company": self.company, "item_code": self.item_code, "only_differences": 1}
			)
			self.assertEqual(diff_rows, [])

			# Cancelling the Sales Invoice restores Stock Comptable to 10 and keeps Stock at 6.
			si.cancel()
			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 6.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 10.0)

			# Cancelling the Delivery Note afterwards succeeds and restores Stock to 10.
			dn.reload()
			dn.cancel()
			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 10.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 10.0)

	def test_grouped_bls_into_single_invoice(self):
		with (
			self.change_settings(
				"Trade Import Settings",
				{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
			),
			self.change_settings("Selling Settings", {"allow_multiple_items": 1}),
		):
			self._receive_stock(12)
			so = self._make_sales_order(10)

			dn1 = make_delivery_note(so.name)
			dn1.items[0].qty = 4
			dn1.insert()
			dn1.submit()

			dn2 = make_delivery_note(so.name)
			dn2.items[0].qty = 6
			dn2.insert()
			dn2.submit()

			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 2.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 12.0)

			si = make_sales_invoice(dn1.name)
			si_from_dn2 = make_sales_invoice(dn2.name)
			for row in si_from_dn2.items:
				si.append("items", row.as_dict())
			si.insert()
			si.submit()

			self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 2.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 2.0)

	def test_requires_delivery_note_before_invoice(self):
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
		):
			self._receive_stock(5)

			direct_si = frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"company": self.company,
					"currency": self.currency,
					"selling_price_list": self.price_list,
					"customer": self.customer,
					"posting_date": nowdate(),
					"items": [
						{
							"item_code": self.item_code,
							"warehouse": self.warehouse,
							"qty": 2,
							"rate": 100,
						}
					],
				}
			)
			self.assertRaises(frappe.ValidationError, direct_si.insert)

			direct_with_stock = frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"company": self.company,
					"currency": self.currency,
					"selling_price_list": self.price_list,
					"customer": self.customer,
					"posting_date": nowdate(),
					"update_stock": 1,
					"items": [
						{
							"item_code": self.item_code,
							"warehouse": self.warehouse,
							"qty": 2,
							"rate": 100,
						}
					],
				}
			)
			self.assertRaises(frappe.ValidationError, direct_with_stock.insert)

	def test_credit_notes_never_update_stock_except_to_undo_their_invoice(self):
		def invoice(**values):
			return frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"company": self.company,
					"currency": self.currency,
					"selling_price_list": self.price_list,
					"customer": self.customer,
					"posting_date": nowdate(),
					"items": [
						{"item_code": self.item_code, "warehouse": self.warehouse, "qty": 3, "rate": 100}
					],
					**values,
				}
			)

		on = {"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1}
		# an invoice that moved the stock itself, before the rule
		with self.change_settings("Trade Import Settings", {**on, "require_delivery_note_before_invoice": 0}):
			self._receive_stock(10)
			legacy = invoice(update_stock=1).insert()
			legacy.submit()
		self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 7.0)
		with self.change_settings("Trade Import Settings", on):
			# a credit note made by hand cannot move goods: they come back through a delivery note return
			standalone = invoice(is_return=1, update_stock=1)
			standalone.items[0].qty = -1
			with self.assertRaises(frappe.ValidationError) as caught:
				standalone.insert()
			self.assertIn("retour", str(caught.exception))
			# its return brings the goods back the same way, not as a mere discount
			price_only = make_sales_return(legacy.name)
			price_only.update_stock = 0
			self._refused(price_only, text="Mettre à jour le stock")
			credit_note = make_sales_return(legacy.name)
			self.assertTrue(credit_note.update_stock)
			credit_note.insert()
			credit_note.submit()
		self.assertEqual(_get_real_stock_qty(self.item_code, self.warehouse), 10.0)

	def _returns_warehouse(self):
		name = frappe.db.get_value(
			"Warehouse", {"warehouse_name": "_Test SC Retours", "company": self.company}
		)
		return name or (
			frappe.get_doc(
				{"doctype": "Warehouse", "warehouse_name": "_Test SC Retours", "company": self.company}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _refused(self, doc, action="insert", text="retour"):
		with self.assertRaises(frappe.ValidationError) as caught:
			getattr(doc, action)()
		self.assertIn(text, str(caught.exception))

	def test_a_credit_note_is_made_from_the_invoice_once_the_goods_are_back(self):
		"""The goods come back through a BL return, then the credit note is made from the invoice: it
		names the invoice, and the Stock Comptable goes up where the goods came back. Before the
		return, beyond it, or made from the BL return, it is refused; the return is not cancelled
		before its credit note."""
		returns = self._returns_warehouse()
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
		):
			self._receive_stock(10)
			so = self._make_sales_order(5)
			dn = make_delivery_note(so.name)
			dn.insert()
			dn.submit()
			si = make_sales_invoice(dn.name)
			si.insert()
			si.submit()

			def credit_note(qty):
				doc = make_sales_return(si.name)
				doc.items[0].qty = -qty
				return doc

			# nothing came back yet
			self._refused(credit_note(2))

			dn_return = make_delivery_note_return(dn.name)
			dn_return.items[0].qty = -2
			dn_return.items[0].warehouse = returns
			dn_return.insert()
			dn_return.submit()
			self.assertEqual(_get_real_stock_qty(self.item_code, returns), 2.0)

			# made from the BL return, it would name no invoice
			self._refused(make_sales_invoice(dn_return.name))
			# more than came back
			self._refused(credit_note(3))

			done = credit_note(2).insert()
			done.submit()
			self.assertEqual(done.return_against, si.name)
			self.assertEqual(done.items[0].warehouse, returns)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), 5.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, returns), 2.0)
			# those two units have their credit note already
			self._refused(credit_note(1))
			# a line left at 0 beside a real one would be credited at its full price
			with self.change_settings("Selling Settings", {"allow_multiple_items": 1}):
				zero = credit_note(1)
				zero.append("items", {**zero.items[0].as_dict(), "name": None, "idx": None, "qty": 0})
				self._refused(zero, text="à 0")

			# the return goes only after its credit note
			self._refused(frappe.get_doc("Delivery Note", dn_return.name), "cancel", "Annulez d'abord")
			frappe.get_doc("Sales Invoice", done.name).cancel()
			frappe.get_doc("Delivery Note", dn_return.name).cancel()
			self.assertEqual(_get_real_stock_qty(self.item_code, returns), 0.0)
			self.assertEqual(get_stock_comptable_qty(self.item_code, returns), 0.0)

	def test_a_credit_note_made_from_the_return_before_the_rule_counts(self):
		"""Before the rule, a credit note could be made from the BL return: its units are credited
		already, so no second credit note from the invoice can raise the Stock Comptable again."""
		on = {"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1}
		with self.change_settings("Trade Import Settings", {**on, "require_delivery_note_before_invoice": 0}):
			self._receive_stock(10)
			so = self._make_sales_order(5)
			dn = make_delivery_note(so.name)
			dn.insert()
			dn.submit()
			si = make_sales_invoice(dn.name)
			si.insert()
			si.submit()
			dn_return = make_delivery_note_return(dn.name)
			dn_return.items[0].qty = -2
			dn_return.insert()
			dn_return.submit()
			from_return = make_sales_invoice(dn_return.name)
			from_return.insert()
			from_return.submit()
		with self.change_settings("Trade Import Settings", on):
			again = make_sales_return(si.name)
			again.items[0].qty = -2
			self._refused(again)
			# nor can the return be cancelled while that credit note stands
			self._refused(frappe.get_doc("Delivery Note", dn_return.name), "cancel", "Annulez d'abord")

	def test_goods_returned_before_invoicing_are_not_credited(self):
		"""Returned the day of delivery, they were never invoiced: ERPNext invoices only the rest,
		so no credit note can raise the Stock Comptable for them."""
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
		):
			self._receive_stock(10)
			so = self._make_sales_order(5)
			dn = make_delivery_note(so.name)
			dn.insert()
			dn.submit()
			dn_return = make_delivery_note_return(dn.name)
			dn_return.items[0].qty = -2
			dn_return.insert()
			dn_return.submit()
			si = make_sales_invoice(dn.name)
			self.assertEqual(si.items[0].qty, 3)
			si.insert()
			si.submit()
			credit_note = make_sales_return(si.name)
			credit_note.items[0].qty = -2
			self._refused(credit_note)

	def test_negative_stock_comptable_blocked_when_disallowed(self):
		with self.change_settings(
			"Trade Import Settings",
			{
				"enable_stock_comptable": 1,
				"require_delivery_note_before_invoice": 0,
				"allow_negative_stock_comptable": 0,
			},
		):
			si = frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"company": self.company,
					"currency": self.currency,
					"selling_price_list": self.price_list,
					"customer": self.customer,
					"posting_date": nowdate(),
					"items": [
						{
							"item_code": self.item_code,
							"warehouse": self.warehouse,
							"qty": 3,
							"rate": 100,
						}
					],
				}
			).insert()
			self.assertRaises(frappe.ValidationError, si.submit)
