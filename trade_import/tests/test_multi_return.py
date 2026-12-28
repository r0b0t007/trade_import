from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return as make_credit_note
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice, make_sales_return
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from trade_import import multi_return
from trade_import.stock_comptable import get_stock_comptable_qty
from trade_import.tests.test_stock_comptable import _allow_invoice_cancellation
from trade_import.tests.utils import _ensure_test_master_data, as_user, make_user

SECOND_ITEM = "_Test MR Item 2"
OTHER_CUSTOMER = "_Test MR Autre Client"
CARTON = "_Test MR Carton"
OTHER_WAREHOUSE = "_Test MR Retours"


class TestMultiReturn(IntegrationTestCase):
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
		self.second_item = self._second_item()
		self._receive_stock({self.item_code: 100, self.second_item: 100})

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_messages()
		super().tearDown()

	# --- data ----------------------------------------------------------------------------------

	def _second_item(self) -> str:
		if not frappe.db.exists("Item", SECOND_ITEM):
			source = frappe.db.get_value("Item", self.item_code, ["item_group", "stock_uom"], as_dict=True)
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": SECOND_ITEM,
					"item_name": SECOND_ITEM,
					"item_group": source.item_group,
					"stock_uom": source.stock_uom,
					"is_stock_item": 1,
				}
			).insert(ignore_permissions=True)
		return SECOND_ITEM

	def _carton(self) -> str:
		"""A carton of 12 of the second item."""
		if not frappe.db.exists("UOM", CARTON):
			frappe.get_doc({"doctype": "UOM", "uom_name": CARTON}).insert(ignore_permissions=True)
		item = frappe.get_doc("Item", self.second_item)
		if not any(row.uom == CARTON for row in item.uoms):
			item.append("uoms", {"uom": CARTON, "conversion_factor": 12})
			item.save(ignore_permissions=True)
		return CARTON

	def _other_warehouse(self) -> str:
		name = frappe.db.get_value("Warehouse", {"warehouse_name": OTHER_WAREHOUSE, "company": self.company})
		if name:
			return name
		parent = frappe.db.get_value("Warehouse", self.warehouse, "parent_warehouse")
		return (
			frappe.get_doc(
				{
					"doctype": "Warehouse",
					"warehouse_name": OTHER_WAREHOUSE,
					"company": self.company,
					"parent_warehouse": parent,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _other_customer(self) -> str:
		if not frappe.db.exists("Customer", OTHER_CUSTOMER):
			source = frappe.db.get_value(
				"Customer", self.customer, ["customer_group", "territory"], as_dict=True
			)
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": OTHER_CUSTOMER,
					"customer_type": "Company",
					"customer_group": source.customer_group,
					"territory": source.territory,
				}
			).insert(ignore_permissions=True)
		return OTHER_CUSTOMER

	def _income_account(self) -> str:
		return frappe.db.get_value(
			"Account", {"company": self.company, "is_group": 0, "root_type": "Income"}, "name"
		)

	def _receive_stock(self, quantities: dict):
		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"company": self.company,
				"posting_date": nowdate(),
				"items": [
					{"item_code": item, "t_warehouse": self.warehouse, "qty": qty, "basic_rate": 50}
					for item, qty in quantities.items()
				],
			}
		).insert()
		entry.submit()

	def _deliver(self, lines: dict, customer: str | None = None, items: list | None = None, **header):
		note = frappe.get_doc(
			{
				"doctype": "Delivery Note",
				"company": self.company,
				"customer": customer or self.customer,
				"currency": self.currency,
				"selling_price_list": self.price_list,
				"posting_date": nowdate(),
				"items": items
				or [
					{"item_code": item, "qty": qty, "rate": 100, "warehouse": self.warehouse}
					for item, qty in lines.items()
				],
				**header,
			}
		).insert()
		note.submit()
		return note

	def _line(self, note, item_code: str) -> str:
		return next(row.name for row in note.items if row.item_code == item_code)

	def _lines(self, customer: str | None = None) -> dict:
		result = multi_return.get_returnable_lines(customer or self.customer, self.company)
		return {line["dn_detail"]: frappe._dict(line) for line in result["lines"]}

	def _return(self, *lines, customer: str | None = None, submit=1):
		return multi_return.make_returns(
			customer or self.customer,
			[{"dn_detail": dn_detail, "qty": qty} for dn_detail, qty in lines],
			company=self.company,
			submit=submit,
		)

	# --- the returns ---------------------------------------------------------------------------

	def test_some_products_of_each_delivery_note_come_back_in_one_go(self):
		first = self._deliver({self.item_code: 5, self.second_item: 3})
		second = self._deliver({self.item_code: 4, self.second_item: 6})

		lines = self._lines()
		for note in (first, second):
			for row in note.items:
				self.assertEqual(lines[row.name].returnable, flt(row.qty))
		self.assertNotIn("rate", next(iter(lines.values())))

		result = self._return(
			(self._line(first, self.item_code), 2),
			(self._line(second, self.second_item), 1),
		)

		self.assertTrue(result.submitted)
		self.assertEqual(len(result.returns), 2)
		returns = {
			frappe.db.get_value("Delivery Note", name, "return_against"): name for name in result.returns
		}
		self.assertEqual(set(returns), {first.name, second.name})
		for note, item, qty in ((first, self.item_code, 2), (second, self.second_item, 1)):
			doc = frappe.get_doc("Delivery Note", returns[note.name])
			self.assertEqual(doc.docstatus, 1)
			self.assertEqual(doc.is_return, 1)
			self.assertEqual(doc.customer, self.customer)
			self.assertEqual([(row.item_code, flt(row.qty)) for row in doc.items], [(item, -qty)])
			self.assertEqual(doc.items[0].dn_detail, self._line(note, item))

		# what is left to return follows
		lines = self._lines()
		self.assertEqual(lines[self._line(first, self.item_code)].returnable, 3)
		self.assertEqual(lines[self._line(second, self.second_item)].returnable, 5)
		self.assertEqual(lines[self._line(first, self.second_item)].returnable, 3)

	def test_drafts_by_default_and_a_draft_holds_its_goods(self):
		note = self._deliver({self.item_code: 5})
		line = self._line(note, self.item_code)

		result = self._return((line, 2), submit=0)
		self.assertFalse(result.submitted)
		self.assertEqual(frappe.db.get_value("Delivery Note", result.returns[0], "docstatus"), 0)

		# the draft's 2 are not offered again
		self.assertEqual(self._lines()[line].returnable, 3)
		with self.assertRaisesRegex(frappe.ValidationError, "brouillon"):
			self._return((line, 4), submit=0)

	def test_more_than_can_come_back_is_refused_and_nothing_is_made(self):
		first = self._deliver({self.item_code: 5})
		second = self._deliver({self.item_code: 2})
		before = frappe.db.count("Delivery Note", {"is_return": 1})

		with self.assertRaisesRegex(frappe.ValidationError, "seulement peut encore revenir"):
			self._return((self._line(first, self.item_code), 1), (self._line(second, self.item_code), 3))
		self.assertEqual(frappe.db.count("Delivery Note", {"is_return": 1}), before)

		# a line given twice counts once with both quantities
		with self.assertRaisesRegex(frappe.ValidationError, "seulement peut encore revenir"):
			self._return((self._line(second, self.item_code), 1), (self._line(second, self.item_code), 2))

	def test_unreadable_no_quantity_and_negative_quantities_are_refused(self):
		note = self._deliver({self.item_code: 5})
		line = self._line(note, self.item_code)
		with self.assertRaisesRegex(frappe.ValidationError, "au moins une ligne"):
			self._return((line, 0))
		with self.assertRaisesRegex(frappe.ValidationError, "négative"):
			self._return((line, -1))
		for lines in ([line], [{"dn_detail": [line], "qty": 1}], '{"dn_detail": "x"}'):
			with self.assertRaisesRegex(frappe.ValidationError, "illisibles"):
				multi_return.make_returns(self.customer, lines, company=self.company)
		# neither a list nor text: Frappe refuses it before the method runs
		with self.assertRaises(frappe.FrappeTypeError):
			multi_return.make_returns(self.customer, {"dn_detail": line}, company=self.company)

	def test_a_line_of_another_client_is_refused(self):
		other = self._deliver({self.item_code: 5}, customer=self._other_customer())
		self.assertNotIn(self._line(other, self.item_code), self._lines())
		with self.assertRaisesRegex(frappe.ValidationError, "ce client"):
			self._return((self._line(other, self.item_code), 1))

	def test_a_fully_returned_line_is_no_longer_listed(self):
		note = self._deliver({self.item_code: 2, self.second_item: 1})
		self._return((self._line(note, self.item_code), 2))
		lines = self._lines()
		self.assertNotIn(self._line(note, self.item_code), lines)
		self.assertIn(self._line(note, self.second_item), lines)

	def test_batch_serial_and_bundle_articles_are_left_to_their_delivery_note(self):
		note = self._deliver({self.item_code: 2, self.second_item: 1})
		with patch.object(multi_return, "_excluded_items", return_value={self.item_code}):
			self.assertNotIn(self._line(note, self.item_code), self._lines())
			with self.assertRaisesRegex(frappe.ValidationError, "lot ou numéro de série"):
				self._return((self._line(note, self.item_code), 1))

	def test_lines_are_grouped_by_delivery_note_newest_first(self):
		older = self._deliver({self.item_code: 1, self.second_item: 1})
		newer = self._deliver({self.item_code: 1, self.second_item: 1})
		result = multi_return.get_returnable_lines(self.customer, self.company)
		mine = [
			line["dn_detail"] for line in result["lines"] if line["delivery_note"] in (older.name, newer.name)
		]
		self.assertEqual(mine, [row.name for row in newer.items] + [row.name for row in older.items])

	def test_quantities_are_in_the_unit_of_the_line(self):
		carton = self._carton()
		note = self._deliver(
			{},
			items=[
				{
					"item_code": self.second_item,
					"qty": 2,
					"uom": carton,
					"conversion_factor": 12,
					"rate": 1200,
					"warehouse": self.warehouse,
				}
			],
		)
		line = self._line(note, self.second_item)
		self.assertEqual(self._lines()[line].uom, carton)

		# 6 units come back from the delivery note itself, in the stock unit
		by_hand = make_sales_return(note.name)
		by_hand.items[0].uom = frappe.db.get_value("Item", self.second_item, "stock_uom")
		by_hand.items[0].conversion_factor = 1
		# the unit price: newer ERPNext checks the return's rate per stock unit
		by_hand.items[0].rate = 100
		by_hand.items[0].qty = -6
		by_hand.insert()
		by_hand.submit()
		self.assertEqual(self._lines()[line].returnable, 1.5)

		result = self._return((line, 1))
		doc = frappe.get_doc("Delivery Note", result.returns[0])
		self.assertEqual((flt(doc.items[0].qty), flt(doc.items[0].stock_qty)), (-1, -12))
		self.assertEqual(self._lines()[line].returnable, 0.5)

	def test_a_line_goes_back_where_its_earlier_returns_went(self):
		returns = self._other_warehouse()
		note = self._deliver({self.item_code: 5})
		earlier = make_sales_return(note.name)
		earlier.items[0].qty = -1
		earlier.items[0].warehouse = returns
		earlier.insert()
		earlier.submit()

		result = self._return((self._line(note, self.item_code), 2))
		self.assertEqual(frappe.get_doc("Delivery Note", result.returns[0]).items[0].warehouse, returns)

	def test_a_line_whose_returns_are_already_in_two_warehouses_is_refused(self):
		# without the delivery note rule, nothing stops two returns into two warehouses
		note = self._deliver({self.item_code: 5})
		for warehouse in (self.warehouse, self._other_warehouse()):
			earlier = make_sales_return(note.name)
			earlier.items[0].qty = -1
			earlier.items[0].warehouse = warehouse
			earlier.insert()
			earlier.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "Annulez-les"):
			self._return((self._line(note, self.item_code), 1))

	def test_the_period_has_an_end(self):
		note = self._deliver({self.item_code: 5})
		yesterday = add_days(nowdate(), -1)
		result = multi_return.get_returnable_lines(self.customer, self.company, to_date=yesterday)
		self.assertNotIn(self._line(note, self.item_code), [line["dn_detail"] for line in result["lines"]])
		self.assertFalse(result["more"])
		self.assertEqual(result["max_notes"], multi_return.MAX_NOTES)

	def test_a_draft_return_sets_the_warehouse_of_the_next_ones(self):
		returns = self._other_warehouse()
		note = self._deliver({self.item_code: 5})
		line = self._line(note, self.item_code)
		draft = frappe.get_doc("Delivery Note", self._return((line, 1), submit=0).returns[0])
		draft.items[0].warehouse = returns
		draft.save()

		result = self._return((line, 2), submit=0)
		self.assertEqual(frappe.get_doc("Delivery Note", result.returns[0]).items[0].warehouse, returns)

	def test_a_return_into_another_warehouse_than_the_earlier_ones_is_refused(self):
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
		):
			self._receive_stock({self.item_code: 10})
			returns = self._other_warehouse()
			note = self._deliver({self.item_code: 5})
			self._return((self._line(note, self.item_code), 1))

			elsewhere = make_sales_return(note.name)
			elsewhere.items[0].qty = -1
			elsewhere.items[0].warehouse = returns
			elsewhere.insert()
			with self.assertRaisesRegex(frappe.ValidationError, "même entrepôt"):
				elsewhere.submit()

	# --- charges and discounts -----------------------------------------------------------------

	def test_fixed_charges_are_kept_at_zero_with_the_tax_computed_on_them(self):
		account = self._income_account()
		note = self._deliver(
			{self.item_code: 4, self.second_item: 6},
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": account,
					"description": "TVA",
					"rate": 20,
				},
				{
					"charge_type": "Actual",
					"account_head": account,
					"description": "Transport",
					"tax_amount": 50,
				},
				{
					"charge_type": "On Previous Row Amount",
					"account_head": account,
					"description": "TVA transport",
					"rate": 20,
					"row_id": "2",
				},
			],
		)
		self.assertEqual(flt(note.grand_total), 1260)

		result = self._return((self._line(note, self.item_code), 2))
		doc = frappe.get_doc("Delivery Note", result.returns[0])
		amounts = {tax.description: flt(tax.tax_amount) for tax in doc.taxes}
		self.assertEqual(amounts["TVA"], -40)
		self.assertEqual(amounts["Transport"], 0)
		self.assertEqual(amounts["TVA transport"], 0)
		self.assertEqual(flt(doc.grand_total), -240)

	def test_a_fixed_discount_follows_the_goods_and_is_never_given_back_twice(self):
		note = self._deliver({self.item_code: 3}, apply_discount_on="Net Total", discount_amount=100)
		line = self._line(note, self.item_code)

		first = frappe.get_doc("Delivery Note", self._return((line, 1)).returns[0])
		self.assertEqual(flt(first.discount_amount), -33.33)
		# the return that brings back the last of the goods takes what is left
		last = frappe.get_doc("Delivery Note", self._return((line, 2)).returns[0])
		self.assertEqual(flt(last.discount_amount), -66.67)

	def test_no_discount_is_given_back_once_an_earlier_return_took_all_of_it(self):
		note = self._deliver({self.item_code: 3}, apply_discount_on="Net Total", discount_amount=100)
		# ERPNext's own return carries the whole discount
		earlier = make_sales_return(note.name)
		earlier.items[0].qty = -1
		earlier.insert()
		earlier.submit()
		self.assertEqual(flt(earlier.discount_amount), -100)

		doc = frappe.get_doc("Delivery Note", self._return((self._line(note, self.item_code), 1)).returns[0])
		self.assertEqual(flt(doc.discount_amount), 0)

	def test_a_discount_percentage_is_applied_again(self):
		note = self._deliver(
			{self.item_code: 4}, apply_discount_on="Net Total", additional_discount_percentage=10
		)
		doc = frappe.get_doc("Delivery Note", self._return((self._line(note, self.item_code), 2)).returns[0])
		self.assertEqual(flt(doc.discount_amount), -20)
		self.assertEqual(flt(doc.net_total), -180)

	# --- permissions ---------------------------------------------------------------------------

	def test_a_user_who_cannot_make_delivery_notes_is_refused(self):
		note = self._deliver({self.item_code: 5})
		user = make_user("_test_mr_no_dn@example.com", "Purchase User", case=self)
		with as_user(user), self.assertRaises(frappe.PermissionError):
			multi_return.get_returnable_lines(self.customer, self.company)
		with as_user(user), self.assertRaises(frappe.PermissionError):
			self._return((self._line(note, self.item_code), 1), submit=0)

	def test_validating_at_once_needs_the_right_and_no_workflow(self):
		note = self._deliver({self.item_code: 5})
		line = self._line(note, self.item_code)
		with (
			patch.object(multi_return.frappe, "has_permission", side_effect=self._no_submit),
			self.assertRaises(frappe.PermissionError),
		):
			self._return((line, 1))
		with (
			patch.object(multi_return, "get_workflow_name", return_value="_Test MR Circuit"),
			self.assertRaisesRegex(frappe.ValidationError, "circuit de validation"),
		):
			self._return((line, 1))

	@staticmethod
	def _no_submit(doctype, ptype="read", *args, throw=False, **kwargs):
		if doctype == "Delivery Note" and ptype == "submit":
			if throw:
				raise frappe.PermissionError
			return False
		return True

	# --- with the credit note ------------------------------------------------------------------

	def test_the_credit_note_from_the_invoice_finds_the_goods_that_came_back(self):
		with self.change_settings(
			"Trade Import Settings",
			{"enable_stock_comptable": 1, "require_delivery_note_before_invoice": 1},
		):
			# the Stock Comptable counts the receipts made while it is on
			self._receive_stock({self.item_code: 10})
			first = self._deliver({self.item_code: 5})
			second = self._deliver({self.item_code: 3})
			invoices = []
			for note in (first, second):
				invoice = make_sales_invoice(note.name)
				invoice.insert()
				invoice.submit()
				invoices.append(invoice)
			before = get_stock_comptable_qty(self.item_code, self.warehouse)

			self._return((self._line(first, self.item_code), 2), (self._line(second, self.item_code), 1))

			for invoice, qty in zip(invoices, (2, 1), strict=True):
				credit = make_credit_note(invoice.name)
				credit.items[0].qty = -qty
				credit.insert()
				credit.submit()
				self.assertEqual(credit.return_against, invoice.name)
			self.assertEqual(get_stock_comptable_qty(self.item_code, self.warehouse), before + 3)
