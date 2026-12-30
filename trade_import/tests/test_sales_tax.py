"""TVA des ventes: the company's default sales tax template on quotes, orders, delivery notes and
invoices, changed only by the role set in Trade Import Settings (CHW-395)."""

import frappe
from frappe.utils import flt

from trade_import import sales_tax
from trade_import.tests.test_sales_controls import LIST_RATE, SELLING_ROLES, SalesControlsTestCase, _role
from trade_import.tests.utils import as_user, make_user

TAX_ROLE = "_Test TVA Modifier"
SELLER = "_test_tva_seller@example.com"
TAX_EDITOR = "_test_tva_editor@example.com"
DOCTYPES = ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice")
TEMPLATE = "Sales Taxes and Charges Template"


class TestSalesTax(SalesControlsTestCase):
	def setUp(self):
		super().setUp()
		_role(TAX_ROLE)
		self.seller = make_user(SELLER, *SELLING_ROLES, case=self)
		self.editor = make_user(TAX_EDITOR, TAX_ROLE, *SELLING_ROLES, case=self)
		self.account = self.tax_account()
		self.charge_account = self.tax_account("_Test Transport Facture", "Income", "Chargeable")
		self.standard = self.template("_Test TVA 20", 20, is_default=1)
		self.reduced = self.template("_Test TVA 10", 10)

	def tax_account(self, name="_Test TVA Ventes", root_type="Liability", account_type="Tax"):
		existing = frappe.db.get_value("Account", {"company": self.company, "account_name": name})
		if existing:
			return existing
		parent = frappe.db.get_value(
			"Account", {"company": self.company, "is_group": 1, "root_type": root_type}, "name"
		)
		return (
			frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": name,
					"company": self.company,
					"parent_account": parent,
					"account_type": account_type,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def template(self, title, rate, **fields):
		return (
			frappe.get_doc(
				{
					"doctype": TEMPLATE,
					"title": title,
					"company": self.company,
					"taxes": [
						{
							"charge_type": "On Net Total",
							"account_head": self.account,
							"rate": rate,
							"description": f"TVA {rate} %",
						}
					],
					**fields,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def make_stock(self):
		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"company": self.company,
				"items": [
					{"item_code": self.item_code, "t_warehouse": self.warehouse, "qty": 5, "basic_rate": 50}
				],
			}
		).insert(ignore_permissions=True)
		entry.submit()

	def settings(self, **values):
		return super().settings(**{"tva_ventes_par_defaut": 0, "role_modifier_tva_ventes": None, **values})

	def item_tax_template(self, title, rates):
		return (
			frappe.get_doc(
				{
					"doctype": "Item Tax Template",
					"title": title,
					"company": self.company,
					"taxes": [{"tax_type": account, "tax_rate": rate} for account, rate in rates.items()],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def tax_row(self, rate=None, amount=None, account=None):
		if amount is not None:
			return {
				"charge_type": "Actual",
				"account_head": account or self.account,
				"tax_amount": amount,
				"description": "TVA",
			}
		return {
			"charge_type": "On Net Total",
			"account_head": account or self.account,
			"rate": rate,
			"description": "TVA",
		}

	def insert(self, doctype, user, template=None, rate=None, charge=None):
		doc = self.selling_doc(doctype, LIST_RATE)
		if template:
			doc.taxes_and_charges = template
			doc.set("taxes", [])
			doc.append(
				"taxes",
				{
					"charge_type": "On Net Total",
					"account_head": self.account,
					"rate": rate,
					"description": "TVA",
				},
			)
		if charge:
			doc.append(
				"taxes",
				{
					"charge_type": "Actual",
					"account_head": self.charge_account,
					"tax_amount": charge,
					"description": "Transport",
				},
			)
		with as_user(user):
			return doc.insert()

	def assertTax(self, doc, template, rate):
		self.assertEqual(doc.taxes_and_charges, template)
		self.assertEqual([flt(row.rate) for row in doc.taxes], [rate])
		self.assertEqual(flt(doc.total_taxes_and_charges), flt(LIST_RATE * rate / 100))

	def test_off_by_default(self):
		with self.settings():
			doc = self.insert("Sales Order", self.seller)
			self.assertEqual(doc.taxes, [])
			doc = self.insert("Sales Order", self.seller, self.reduced, 10, charge=50)
			self.assertEqual(doc.taxes_and_charges, self.reduced)

	def test_a_document_without_taxes_gets_the_default(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			for doctype in DOCTYPES:
				for user in (self.seller, self.editor):
					with self.subTest(doctype=doctype, user=user):
						self.assertTax(self.insert(doctype, user), self.standard, 20)

	def test_without_the_role_another_tva_is_refused(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			for doctype in DOCTYPES:
				with (
					self.subTest(doctype=doctype),
					self.assertRaisesRegex(frappe.ValidationError, "doit être celle"),
				):
					self.insert(doctype, self.seller, self.reduced, 10)

	def test_the_role_changes_it_and_others_keep_the_change(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			doc = self.insert("Sales Order", self.editor, self.reduced, 10)
			self.assertTax(doc, self.reduced, 10)
			with as_user(self.seller):
				# another change of the draft keeps the role's TVA
				doc = frappe.get_doc("Sales Order", doc.name)
				doc.po_no = "_Test TVA"
				doc.save()
				self.assertTax(doc, self.reduced, 10)
				# a change of the rows is refused
				doc.taxes[0].rate = 14
				with self.assertRaisesRegex(frappe.ValidationError, "doit être celle"):
					doc.save()

	def test_nobody_changes_it_while_the_role_is_empty(self):
		with self.settings(tva_ventes_par_defaut=1):
			with self.assertRaisesRegex(frappe.ValidationError, "Personne"):
				self.insert("Sales Order", self.editor, self.reduced, 10)
			self.assertFalse(sales_tax.may_change_tax(self.editor))
			self.assertTrue(sales_tax.may_change_tax("Administrator"))

	def test_submitting_a_draft_keeps_its_rows(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			doc = self.insert("Sales Order", self.editor, self.reduced, 10)
			with as_user(self.seller):
				doc = frappe.get_doc("Sales Order", doc.name)
				doc.submit()
			self.assertTax(doc, self.reduced, 10)

	def test_submitting_with_other_rows_is_refused(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			doc = self.insert("Sales Order", self.seller)
			with as_user(self.seller):
				doc = frappe.get_doc("Sales Order", doc.name)
				doc.taxes[0].rate = 0
				with self.assertRaisesRegex(frappe.ValidationError, "doit être celle"):
					doc.submit()

	def test_fixed_charges_are_refused_for_everyone(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			for user in (self.seller, self.editor):
				with self.subTest(user=user), self.assertRaisesRegex(frappe.ValidationError, "frais fixes"):
					self.insert("Sales Order", user, charge=50)

	def test_a_return_keeps_the_charges_of_its_invoice(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		with self.settings():
			invoice = self.insert("Sales Invoice", self.editor, self.standard, 20, charge=50)
			invoice.submit()
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE), as_user(self.seller):
			credit_note = make_return_doc("Sales Invoice", invoice.name).insert()
		rows = [(row.charge_type, flt(row.rate), flt(row.tax_amount)) for row in credit_note.taxes]
		self.assertEqual(rows, [("On Net Total", 20, -20), ("Actual", 0, -50)])

	def test_a_fixed_amount_on_a_tax_account_is_tva(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			doc = self.selling_doc("Sales Order", LIST_RATE)
			doc.append("taxes", self.tax_row(20))
			doc.append("taxes", self.tax_row(amount=-5))
			with as_user(self.seller), self.assertRaisesRegex(frappe.ValidationError, "doit être celle"):
				doc.insert()

	def test_a_return_keeps_the_taxes_of_its_invoice(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			invoice = self.insert("Sales Invoice", self.editor, self.reduced, 10)
			invoice.submit()
			with as_user(self.seller):
				credit_note = make_return_doc("Sales Invoice", invoice.name)
				credit_note.insert()
			self.assertEqual(credit_note.taxes_and_charges, self.reduced)
			self.assertEqual([flt(row.rate) for row in credit_note.taxes], [10])

	def test_a_return_is_held_to_the_tva_of_its_invoice(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			invoice = self.insert("Sales Invoice", self.editor, self.reduced, 10)
			invoice.submit()
			with as_user(self.seller):
				# removed: the invoice's TVA comes back
				credit_note = make_return_doc("Sales Invoice", invoice.name)
				credit_note.set("taxes", [])
				credit_note.insert()
				self.assertEqual([flt(row.rate) for row in credit_note.taxes], [10])
				# changed: refused
				credit_note = make_return_doc("Sales Invoice", invoice.name)
				credit_note.taxes[0].rate = 20
				with self.assertRaisesRegex(frappe.ValidationError, "doit être celle"):
					credit_note.insert()

	def test_a_credit_note_negates_a_fixed_tva_amount(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		# on its own account: two rows on one account share the item's rate (ERPNext's item tax map)
		adjustment = self.tax_account("_Test TVA Ajustement")
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			invoice = self.selling_doc("Sales Invoice", LIST_RATE)
			invoice.append("taxes", self.tax_row(20))
			invoice.append("taxes", self.tax_row(amount=5, account=adjustment))
			with as_user(self.editor):
				invoice.insert()
			invoice.submit()
			with as_user(self.seller):
				credit_note = make_return_doc("Sales Invoice", invoice.name)
				credit_note.set("taxes", [])
				credit_note.insert()
				self.assertEqual([flt(row.tax_amount) for row in credit_note.taxes], [-20, -5])
				# the amount of a fixed TVA row is part of it
				credit_note = make_return_doc("Sales Invoice", invoice.name)
				credit_note.taxes[1].tax_amount = -1
				with self.assertRaisesRegex(frappe.ValidationError, "doit être celle"):
					credit_note.insert()

	def test_a_return_against_a_disabled_template_keeps_its_rows(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			invoice = self.insert("Sales Invoice", self.editor, self.reduced, 10)
			invoice.submit()
			frappe.db.set_value(TEMPLATE, self.reduced, "disabled", 1)
			with as_user(self.seller):
				credit_note = make_return_doc("Sales Invoice", invoice.name).insert()
			self.assertIsNone(credit_note.taxes_and_charges)
			self.assertEqual([flt(row.rate) for row in credit_note.taxes], [10])

	def test_a_delivery_note_return_keeps_the_tva_of_its_delivery_note(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			self.make_stock()
			note = self.insert("Delivery Note", self.editor, self.reduced, 10)
			note.submit()
			with as_user(self.seller):
				returned = make_return_doc("Delivery Note", note.name)
				returned.set("taxes", [])
				returned.insert()
			self.assertEqual([flt(row.rate) for row in returned.taxes], [10])

	def test_documents_made_from_others_follow_their_tva(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			self.make_stock()
			order = self.insert("Sales Order", self.editor, self.reduced, 10)
			order.submit()
			with as_user(self.seller):
				note = make_delivery_note(order.name).insert()
			self.assertTax(note, self.reduced, 10)
			note.submit()
			with as_user(self.seller):
				invoice = make_sales_invoice(note.name).insert()
			self.assertTax(invoice, self.reduced, 10)

	def test_an_amended_document_keeps_its_tva(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			order = self.insert("Sales Order", self.editor, self.reduced, 10)
			order.submit()
			order.cancel()
			amended = frappe.copy_doc(order)
			amended.update({"amended_from": order.name, "docstatus": 0})
			with as_user(self.seller):
				amended.insert()
			self.assertTax(amended, self.reduced, 10)

	def test_item_tax_template_rows_are_kept(self):
		reduced_account = self.tax_account("_Test TVA Ventes 10")
		item_template = self.item_tax_template("_Test TVA Article 10", {self.account: 0, reduced_account: 10})
		item = frappe.get_doc("Item", self.item_code)
		item.append("taxes", {"item_tax_template": item_template})
		item.save(ignore_permissions=True)
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			# made by code or an import: no tax row at all
			doc = self.insert("Sales Order", self.seller)
			self.assertEqual(doc.items[0].item_tax_template, item_template)
			self.assertEqual([row.account_head for row in doc.taxes], [self.account, reduced_account])
			self.assertEqual(flt(doc.total_taxes_and_charges), flt(LIST_RATE * 10 / 100))
			# made on the form: the default rows and ERPNext's item tax row
			doc = self.selling_doc("Sales Order", LIST_RATE, taxes_and_charges=self.standard)
			doc.append("taxes", self.tax_row(20))
			doc.append("taxes", {**self.tax_row(0, account=reduced_account), "set_by_item_tax_template": 1})
			with as_user(self.seller):
				doc.insert()
			self.assertEqual(flt(doc.total_taxes_and_charges), flt(LIST_RATE * 10 / 100))

	def test_an_item_tax_template_not_set_on_the_item_is_refused(self):
		exempt = self.item_tax_template("_Test TVA Article 0", {self.account: 0})
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			doc = self.selling_doc("Sales Order", LIST_RATE)
			doc.items[0].item_tax_template = exempt
			with (
				as_user(self.seller),
				self.assertRaisesRegex(frappe.ValidationError, "modèle de taxe d'article"),
			):
				doc.insert()
			doc = self.selling_doc("Sales Order", LIST_RATE)
			doc.items[0].item_tax_template = exempt
			with as_user(self.editor):
				doc.insert()
			self.assertEqual(flt(doc.total_taxes_and_charges), 0)

	def test_documents_whose_taxes_are_settled_are_left_alone(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			# the Opening Invoice Creation Tool: the amount includes the tax
			doc = self.selling_doc("Sales Invoice", LIST_RATE)
			doc.flags.dont_auto_add_taxes = True
			with as_user(self.seller):
				doc.insert()
			self.assertEqual(doc.taxes, [])
			# an opening invoice: only the role
			doc = self.selling_doc("Sales Invoice", LIST_RATE, is_opening="Yes")
			with as_user(self.editor):
				doc.insert()
			self.assertEqual(doc.taxes, [])
			doc = self.selling_doc("Sales Invoice", LIST_RATE, is_opening="Yes")
			with as_user(self.seller), self.assertRaisesRegex(frappe.ValidationError, "ouverture"):
				doc.insert()

	def test_a_company_without_a_default_template_is_told(self):
		frappe.db.set_value(TEMPLATE, self.standard, "is_default", 0)
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			with self.assertRaisesRegex(frappe.ValidationError, "par défaut"):
				self.insert("Sales Order", self.seller)

	def test_a_default_template_with_fixed_charges_is_told(self):
		template = frappe.get_doc(TEMPLATE, self.standard)
		template.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": self.charge_account,
				"tax_amount": 10,
				"description": "Port",
			},
		)
		template.save(ignore_permissions=True)
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			with self.assertRaisesRegex(frappe.ValidationError, "contient des frais fixes"):
				self.insert("Sales Order", self.seller)

	def test_the_form_is_locked_for_who_may_not_change_it(self):
		with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes=TAX_ROLE):
			for user, locked in ((self.seller, True), (self.editor, False)):
				with self.subTest(user=user), as_user(user):
					bootinfo = frappe._dict()
					sales_tax.extend_bootinfo(bootinfo)
					self.assertEqual(bootinfo.trade_import_tva_ventes, {"verrouillee": locked})
		with self.settings(), as_user(self.seller):
			bootinfo = frappe._dict()
			sales_tax.extend_bootinfo(bootinfo)
			self.assertEqual(bootinfo.trade_import_tva_ventes, {"verrouillee": False})

	def test_a_role_everyone_has_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			with self.settings(tva_ventes_par_defaut=1, role_modifier_tva_ventes="All"):
				pass
