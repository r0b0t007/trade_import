"""Client prices (Item Price with a customer): end date, length, below-standard approval, standard
prices kept to their role, buying prices hidden, and the standard price shown beside the price on
the sales rows (CHW-387)."""

import json
from unittest.mock import patch

import frappe
from frappe.model.meta import Meta
from frappe.utils import add_days, add_months, flt, nowdate

from trade_import import client_prices, sales_controls
from trade_import.dossier import access
from trade_import.tests.test_sales_controls import (
	APPROVER_ROLE,
	LIMITED_ROLE,
	LIST_RATE,
	SELLING_ROLES,
	SalesControlsTestCase,
	_role,
)
from trade_import.tests.utils import as_user, make_user

STANDARD_ROLE = "_Test CP Prix Standard"
PRICE_ROLES = ("Sales Master Manager",)  # ERPNext's selling role with full rights on Item Price
PRICER = "_test_cp_pricer@example.com"
STANDARD_PRICER = "_test_cp_standard_pricer@example.com"
SELLER = "_test_cp_seller@example.com"
READER = "_test_cp_reader@example.com"
APPROVING_PRICER = "_test_cp_approving_pricer@example.com"
LIMITED_PRICER = "_test_cp_limited_pricer@example.com"
CLIENT_RATE = 80
OTHER_CUSTOMER = "_Test CP Autre Client"


class ClientPricesTestCase(SalesControlsTestCase):
	def setUp(self):
		super().setUp()
		_role(STANDARD_ROLE)
		self.pricer = make_user(PRICER, *PRICE_ROLES, case=self)
		self.standard_pricer = make_user(STANDARD_PRICER, STANDARD_ROLE, *PRICE_ROLES, case=self)
		self.seller = make_user(SELLER, *SELLING_ROLES, case=self)
		self.approving_pricer = make_user(APPROVING_PRICER, APPROVER_ROLE, *PRICE_ROLES, case=self)

	def settings(self, **values):
		base = {
			"prix_client_date_fin_obligatoire": 0,
			"duree_max_prix_client": 0,
			"role_prix_standard": None,
			"masquer_paiements_fournisseurs": 0,
		}
		return super().settings(**{**base, **values})

	def price(self, customer=None, rate=CLIENT_RATE, user=None, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": self.item_code,
				"price_list": self.price_list,
				"uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
				"price_list_rate": rate,
				"customer": customer,
				**fields,
			}
		)
		if user:
			with as_user(user):
				return doc.insert()
		return doc.insert(ignore_permissions=True)

	def client_price(self, **fields):
		return self.price(self.customer, valid_upto=add_days(nowdate(), 30), **fields)


class TestItemPriceRules(ClientPricesTestCase):
	def test_a_client_price_needs_an_end_date_when_set(self):
		with self.settings(prix_client_date_fin_obligatoire=1):
			with self.assertRaisesRegex(frappe.ValidationError, "date de fin"):
				self.price(self.customer)
			self.assertTrue(self.client_price().name)
		with self.settings():
			self.assertTrue(self.price(self.customer, valid_from=add_days(nowdate(), 60)).name)

	def test_the_end_date_cannot_come_before_the_start(self):
		with self.settings(prix_client_date_fin_obligatoire=1), self.assertRaises(frappe.ValidationError):
			self.price(self.customer, valid_from=nowdate(), valid_upto=add_days(nowdate(), -1))

	def test_only_the_role_manages_standard_prices(self):
		with self.settings(role_prix_standard=STANDARD_ROLE):
			# the list's standard price comes from setUp; another one at another start date
			with self.assertRaisesRegex(frappe.PermissionError, STANDARD_ROLE):
				self.price(user=self.pricer, rate=120, valid_from=add_days(nowdate(), 10))
			standard = self.price(user=self.standard_pricer, rate=120, valid_from=add_days(nowdate(), 10))
			# a client price is fine without the role
			self.assertTrue(self.price(self.customer, user=self.pricer).name)
			# changing a standard price, or turning it into a client price, needs the role
			with as_user(self.pricer):
				for change in ({"price_list_rate": 130}, {"customer": self.customer}):
					with self.subTest(change=change):
						doc = frappe.get_doc("Item Price", standard.name)
						doc.update(change)
						with self.assertRaises(frappe.PermissionError):
							doc.save()
				with self.assertRaises(frappe.PermissionError):
					frappe.delete_doc("Item Price", standard.name)
			with as_user(self.standard_pricer):
				frappe.delete_doc("Item Price", standard.name)

	def test_standard_prices_are_free_while_the_role_is_empty(self):
		with self.settings():
			self.assertTrue(self.price(user=self.pricer, rate=120, valid_from=add_days(nowdate(), 10)).name)

	def buying_list(self):
		buying_list = "_Test CP Achat"
		if not frappe.db.exists("Price List", buying_list):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": buying_list,
					"currency": self.currency,
					"buying": 1,
					"selling": 0,
				}
			).insert(ignore_permissions=True)
		return buying_list

	def test_buying_prices_are_not_concerned(self):
		with self.settings(role_prix_standard=STANDARD_ROLE, prix_client_date_fin_obligatoire=1):
			self.assertTrue(self.price(user=self.pricer, price_list=self.buying_list()).name)

	def test_buying_prices_are_hidden_from_users_who_cannot_read_suppliers(self):
		buying = self.price(price_list=self.buying_list())
		self.assertFalse(frappe.has_permission("Supplier", "read", user=self.pricer))
		with self.settings(masquer_paiements_fournisseurs=1), as_user(self.pricer):
			names = frappe.get_list("Item Price", filters={"item_code": self.item_code}, pluck="name")
			self.assertNotIn(buying.name, names)
			self.assertTrue(names)  # the selling price stays visible
			self.assertFalse(frappe.has_permission("Item Price", "read", doc=buying))
			with self.assertRaisesRegex(frappe.PermissionError, "achat"):
				frappe.get_doc(
					{
						"doctype": "Item Price",
						"item_code": self.item_code,
						"price_list": self.buying_list(),
						"price_list_rate": 10,
						"valid_from": add_days(nowdate(), 5),
					}
				).insert()
		with self.settings(), as_user(self.pricer):
			self.assertIn(buying.name, frappe.get_list("Item Price", pluck="name"))

	def test_below_the_standard_price_only_the_approver_sets_a_client_price(self):
		end = add_days(nowdate(), 30)
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			with self.assertRaisesRegex(frappe.PermissionError, APPROVER_ROLE):
				self.price(self.customer, user=self.pricer, valid_upto=end)
			# at or above the standard price anyone allowed on prices sets it
			at_list = self.price(self.customer, rate=LIST_RATE, user=self.pricer, valid_upto=end)
			with as_user(self.pricer):
				at_list.price_list_rate = LIST_RATE - 1  # lowering it under is refused
				with self.assertRaises(frappe.PermissionError):
					at_list.save()
			frappe.delete_doc("Item Price", at_list.name, force=True)
			below = self.price(self.customer, user=self.approving_pricer, valid_upto=end)
			with as_user(self.pricer):
				below = frappe.get_doc("Item Price", below.name)
				below.note = "_Test note"  # not a term of the price: fine
				below.save()
				below.valid_upto = add_days(end, 30)  # extending it is a new approval
				with self.assertRaises(frappe.PermissionError):
					below.save()

	def test_a_planned_rise_of_the_standard_price_counts(self):
		# a promotion or the current price today, a higher standard price planned: the client price
		# is compared with the highest standard price while it is valid
		self.price(rate=LIST_RATE + 20, valid_from=add_days(nowdate(), 10))
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			with self.assertRaises(frappe.PermissionError):
				self.price(
					self.customer, rate=LIST_RATE + 10, user=self.pricer, valid_upto=add_days(nowdate(), 30)
				)
			# ended before the rise: compared with today's price only
			self.assertTrue(
				self.price(
					self.customer, rate=LIST_RATE + 10, user=self.pricer, valid_upto=add_days(nowdate(), 5)
				).name
			)

	def test_a_note_saved_from_the_form_is_not_a_new_approval(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			below = self.price(self.customer, user=self.approving_pricer, valid_upto=add_days(nowdate(), 30))
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE), as_user(self.pricer):
			# the Desk sends the document as JSON: dates as text
			doc = frappe.get_doc(json.loads(frappe.get_doc("Item Price", below.name).as_json()))
			doc.note = "_Test note"
			doc.save()

	def test_a_standard_price_cannot_be_moved_to_a_buying_list(self):
		standard = self.price(rate=120, valid_from=add_days(nowdate(), 10))
		buying_list = self.buying_list()  # as Administrator: a fresh site makes it the buying default
		with self.settings(role_prix_standard=STANDARD_ROLE), as_user(self.pricer):
			doc = frappe.get_doc("Item Price", standard.name)
			doc.price_list = buying_list
			with self.assertRaisesRegex(frappe.PermissionError, STANDARD_ROLE):
				doc.save()

	def test_a_client_price_lasts_at_most_the_set_months(self):
		with self.settings(duree_max_prix_client=12):
			with self.assertRaisesRegex(frappe.ValidationError, "12 mois"):
				self.price(self.customer, valid_upto=add_months(nowdate(), 13))
			self.assertTrue(self.price(self.customer, valid_upto=add_months(nowdate(), 12)).name)

	def test_the_dossier_price_update_needs_the_standard_role(self):
		manager = make_user("_test_cp_import_manager@example.com", "Responsable Import", case=self)
		with self.settings(role_prix_standard=STANDARD_ROLE), as_user(manager):
			with self.assertRaises(frappe.PermissionError):
				access.require_price_update()
		with self.settings(), as_user(manager):
			access.require_price_update()

	def test_limited_salespeople_see_only_their_customers_client_prices(self):
		limited = make_user(LIMITED_PRICER, LIMITED_ROLE, *PRICE_ROLES, case=self)
		client = self.client_price()
		with self.settings(limiter_commerciaux=1, role_commercial_limite=LIMITED_ROLE), as_user(limited):
			names = frappe.get_list("Item Price", filters={"item_code": self.item_code}, pluck="name")
			self.assertNotIn(client.name, names)  # no sales person: none of their customers
			self.assertTrue(names)  # the standard price stays visible
			self.assertFalse(frappe.has_permission("Item Price", "read", doc=client))


class TestAutoPricesOff(ClientPricesTestCase):
	def test_the_standard_role_keeps_stock_settings_auto_prices_off(self):
		field = client_prices.AUTO_PRICE_FIELDS[0]
		with self.settings(role_prix_standard=STANDARD_ROLE):
			stock = frappe.get_doc("Stock Settings")
			for name in client_prices.AUTO_PRICE_FIELDS:
				stock.set(name, 1)
			stock.save()
			for name in client_prices.AUTO_PRICE_FIELDS:
				self.assertEqual(frappe.db.get_single_value("Stock Settings", name), 0)
		with self.settings():
			stock = frappe.get_doc("Stock Settings")
			stock.set(field, 1)
			stock.save()
			self.assertEqual(frappe.db.get_single_value("Stock Settings", field), 1)
		# saving the settings with the role switches it off; so does the end of the setup wizard,
		# which passes its arguments
		with self.settings(role_prix_standard=STANDARD_ROLE):
			self.assertEqual(frappe.db.get_single_value("Stock Settings", field), 0)
			frappe.db.set_single_value("Stock Settings", field, 1)
			client_prices.keep_auto_insert_off({"company_name": "_Test"})
			self.assertEqual(frappe.db.get_single_value("Stock Settings", field), 0)


class TestPrixStandard(ClientPricesTestCase):
	def order(self, customer=None):
		with as_user(self.seller):
			return self.selling_doc("Sales Order", customer=customer).insert()

	def test_the_client_price_applies_and_the_standard_price_shows_beside_it(self):
		self.client_price()
		other = self.plain_customer(OTHER_CUSTOMER)
		with self.settings():
			doc = self.order()
			row = doc.items[0]
			self.assertEqual(
				(flt(row.price_list_rate), flt(row.rate), flt(row.prix_standard)),
				(CLIENT_RATE, CLIENT_RATE, LIST_RATE),
			)
			row = self.order(other).items[0]
			self.assertEqual((flt(row.rate), flt(row.prix_standard)), (LIST_RATE, LIST_RATE))

	def test_an_expired_client_price_gives_the_standard_price_back(self):
		self.price(self.customer, valid_from=add_days(nowdate(), -30), valid_upto=add_days(nowdate(), -1))
		with self.settings():
			row = self.order().items[0]
			self.assertEqual((flt(row.rate), flt(row.prix_standard)), (LIST_RATE, LIST_RATE))

	def test_every_sales_document_gets_the_standard_price(self):
		self.client_price()
		with self.settings(), as_user(self.seller):
			for doctype in client_prices.DOCTYPES:
				with self.subTest(doctype=doctype):
					doc = self.selling_doc(doctype).insert()
					self.assertEqual(flt(doc.items[0].prix_standard), LIST_RATE)

	def test_the_form_reads_the_standard_price_with_write_access_only(self):
		self.client_price()
		doc = {
			"doctype": "Sales Order",
			"selling_price_list": self.price_list,
			"transaction_date": nowdate(),
			"currency": self.currency,
			# the form sends no UOM for a row still being filled: the stock UOM is used
			"items": [{"name": "new-row-1", "item_code": self.item_code, "qty": 1}],
		}
		with as_user(self.seller):
			self.assertEqual(client_prices.get_prix_standard(doc), {"new-row-1": LIST_RATE})
		reader = make_user(READER, "Stock User", case=self)
		with as_user(reader), self.assertRaises(frappe.PermissionError):
			client_prices.get_prix_standard(doc)
		with as_user(self.seller), self.assertRaises(frappe.ValidationError):
			client_prices.get_prix_standard({**doc, "doctype": "Purchase Order"})

	def test_the_form_gets_nothing_when_the_prices_are_hidden_from_the_user(self):
		# a tenant may hide selling prices behind a permission level the user cannot read
		self.client_price()
		doc = {
			"doctype": "Sales Order",
			"selling_price_list": self.price_list,
			"currency": self.currency,
			"items": [{"name": "new-row-1", "item_code": self.item_code, "qty": 1}],
		}
		with as_user(self.seller), patch.object(Meta, "get_permlevel_access", return_value=[]):
			self.assertEqual(client_prices.get_prix_standard(doc), {})

	def test_a_foreign_list_without_rates_shows_nothing(self):
		doc = frappe._dict(selling_price_list=self.price_list, currency="_Test CP Autre Devise")
		item = frappe._dict(item_code=self.item_code, uom=None, stock_uom=None, conversion_factor=1, qty=1)
		self.assertEqual(client_prices._standard_rate(doc, item), 0.0)
		doc.update(conversion_rate=2, plc_conversion_rate=1)
		item.uom = item.stock_uom = frappe.db.get_value("Item", self.item_code, "stock_uom")
		self.assertEqual(client_prices._standard_rate(doc, item), LIST_RATE / 2)

	def test_a_backdated_order_does_not_reuse_an_ended_client_price(self):
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			ended = self.price(
				self.customer, valid_from=add_days(nowdate(), -30), valid_upto=add_days(nowdate(), -5)
			)
			backdated = {
				"transaction_date": add_days(nowdate(), -10),
				"delivery_date": add_days(nowdate(), -10),
			}
			with as_user(self.seller):
				doc = self.selling_doc("Sales Order", **backdated).insert()
				self.assertEqual(flt(doc.items[0].rate), CLIENT_RATE)
				with self.assertRaises(sales_controls.BelowPriceListError):
					sales_controls.check_price_list_approval(doc)
			# still valid today: the client price approves the backdated order
			frappe.db.set_value("Item Price", ended.name, "valid_upto", add_days(nowdate(), 5))
			with as_user(self.seller):
				sales_controls.check_price_list_approval(frappe.get_doc("Sales Order", doc.name))

	def test_a_sale_at_the_client_price_needs_no_approval(self):
		self.client_price()
		with self.settings(role_vente_sous_prix_liste=APPROVER_ROLE):
			doc = self.order()
			with as_user(self.seller):
				frappe.get_doc("Sales Order", doc.name).submit()
			# under the client price it still does
			doc = self.order()
			doc.items[0].rate = CLIENT_RATE - 5
			with as_user(self.seller), self.assertRaises(sales_controls.BelowPriceListError):
				sales_controls.check_price_list_approval(doc)


class TestClientForm(ClientPricesTestCase):
	def test_a_new_price_opens_the_full_form(self):
		# the quick entry has no client and no dates: a client price could not get its end date
		self.assertFalse(frappe.get_meta("Item Price").quick_entry)

	def test_the_price_forms_hide_what_nobody_chooses(self):
		meta = frappe.get_meta("Item Price")
		self.assertTrue(meta.get_field("buying").hidden)
		self.assertTrue(meta.get_field("selling").hidden)
		self.assertIn("frappe.boot.sysdefaults.currency", meta.get_field("currency").depends_on)
		# a list restricted to some countries refuses clients elsewhere: it must still show them
		countries = frappe.get_meta("Price List").get_field("countries")
		self.assertFalse(countries.hidden)
		self.assertEqual(countries.depends_on, "eval:(doc.countries || []).length")

	def test_the_client_prices_are_in_the_connections(self):
		from erpnext.selling.doctype.customer.customer_dashboard import get_data

		data = client_prices.customer_dashboard(get_data())
		items = [item for group in data["transactions"] for item in group["items"]]
		self.assertEqual(items.count("Item Price"), 1)

	def test_a_new_client_price_starts_with_the_clients_list(self):
		with as_user(self.pricer):
			values = client_prices.new_client_price_defaults(self.customer)
		self.assertEqual(
			values, {"customer": self.customer, "price_list": self.price_list, "valid_from": nowdate()}
		)
		with as_user(self.seller), self.assertRaises(frappe.PermissionError):
			client_prices.new_client_price_defaults(self.customer)

	def test_the_standard_role_cannot_be_given_to_everyone(self):
		with self.assertRaises(frappe.ValidationError), self.settings(role_prix_standard="All"):
			pass
