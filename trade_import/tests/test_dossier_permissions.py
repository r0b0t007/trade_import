from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from trade_import.dossier import access, costs
from trade_import.tests.test_dossier_costs import CostTestCase
from trade_import.tests.utils import as_user, make_user

IMPORT = "_test_di_import@example.com"
PURCHASE_MANAGER = "_test_di_purchase_manager@example.com"
PURCHASE_USER = "_test_di_purchase_user@example.com"
ACCOUNTS = "_test_di_accounts@example.com"
STOCK_PURCHASE = "_test_di_stock_purchase@example.com"


class TestImportRole(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("test_dossier_permissions")

	def tearDown(self):
		frappe.db.rollback(save_point="test_dossier_permissions")
		super().tearDown()

	def test_the_role_ships_with_desk_access(self):
		self.assertEqual(frappe.db.get_value("Role", access.ROLE_IMPORT_MANAGER, "desk_access"), 1)

	def test_dossier_rights_by_role(self):
		cases = (
			(IMPORT, "Responsable Import", {"read": True, "write": True, "create": True, "delete": False}),
			(
				PURCHASE_MANAGER,
				"Purchase Manager",
				{"read": True, "write": True, "create": True, "delete": False},
			),
			(
				PURCHASE_USER,
				"Purchase User",
				{"read": True, "write": False, "create": False, "delete": False},
			),
			(ACCOUNTS, "Accounts User", {"read": True, "write": False, "create": False, "delete": False}),
		)
		for email, role, rights in cases:
			user = make_user(email, role, case=self)
			for ptype, allowed in rights.items():
				with self.subTest(role=role, ptype=ptype):
					self.assertEqual(
						bool(frappe.has_permission("Dossier Importation", ptype, user=user)), allowed
					)

	def test_accounts_users_and_import_managers_can_pick_a_cost_type(self):
		for email, role in ((ACCOUNTS, "Accounts User"), (IMPORT, "Responsable Import")):
			user = make_user(email, role, case=self)
			with self.subTest(role=role):
				self.assertTrue(frappe.has_permission("Type Frais Importation", "read", user=user))
				self.assertFalse(frappe.has_permission("Type Frais Importation", "write", user=user))

	def test_the_role_adds_no_right_on_an_erpnext_doctype(self):
		self.assertEqual(frappe.get_all("Custom DocPerm", filters={"role": access.ROLE_IMPORT_MANAGER}), [])


class TestFinaliseAccess(CostTestCase):
	def finalisable(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		return dossier

	def test_an_import_manager_creates_the_draft_voucher_without_voucher_rights(self):
		dossier = self.finalisable()
		user = make_user(IMPORT, "Responsable Import", case=self)
		with as_user(user):
			name = costs.create_voucher(dossier.name)
		voucher = frappe.get_doc("Landed Cost Voucher", name)
		self.assertEqual(
			(voucher.docstatus, voucher.owner, voucher.dossier_importation), (0, user, dossier.name)
		)
		# submitting stays with ERPNext's own rights: a stock manager checks and posts it
		self.assertFalse(frappe.has_permission("Landed Cost Voucher", "submit", user=user))
		with as_user(user), self.assertRaises(frappe.PermissionError):
			frappe.get_doc("Landed Cost Voucher", name).submit()

	def test_a_purchase_manager_without_voucher_rights_cannot_finalise(self):
		dossier = self.finalisable()
		with (
			as_user(make_user(PURCHASE_MANAGER, "Purchase Manager", case=self)),
			self.assertRaises(frappe.PermissionError),
		):
			costs.create_voucher(dossier.name)

	def test_a_reader_cannot_finalise(self):
		dossier = self.finalisable()
		with (
			as_user(make_user(PURCHASE_USER, "Purchase User", case=self)),
			self.assertRaises(frappe.PermissionError),
		):
			costs.create_voucher(dossier.name)

	def test_a_user_with_voucher_rights_but_without_the_role_finalises(self):
		dossier = self.finalisable()
		user = make_user(STOCK_PURCHASE, "Purchase Manager", "Stock Manager", case=self)
		self.assertFalse(access.ROLE_IMPORT_MANAGER in frappe.get_roles(user))
		self.assertTrue(frappe.has_permission("Landed Cost Voucher", "create", user=user))
		with as_user(user):
			name = costs.create_voucher(dossier.name)
		self.assertEqual(
			frappe.db.get_value("Landed Cost Voucher", name, "dossier_importation"), dossier.name
		)

	def test_an_import_manager_limited_to_another_company_cannot_finalise(self):
		dossier = self.finalisable()
		other = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "_Test DI Other",
				"abbr": "TDO",
				"default_currency": self.company_currency,
				"country": frappe.db.get_value("Company", self.company, "country"),
			}
		).insert(ignore_permissions=True)
		user = make_user(IMPORT, "Responsable Import", case=self)
		permission = frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": other.name}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", permission.name, force=True)
		self.addCleanup(frappe.clear_cache, user=user)
		frappe.clear_cache(user=user)
		with as_user(user), self.assertRaises(frappe.PermissionError):
			costs.create_voucher(dossier.name)

	def test_a_user_without_access_does_not_lock_the_dossier(self):
		dossier = self.finalisable()
		user = make_user(PURCHASE_USER, "Purchase User", case=self)
		real_get_doc = frappe.get_doc
		locked = []

		def spy(*args, **kwargs):
			if kwargs.get("for_update"):
				locked.append(args)
			return real_get_doc(*args, **kwargs)

		with as_user(user), patch.object(frappe, "get_doc", spy), self.assertRaises(frappe.PermissionError):
			costs.create_voucher(dossier.name)
		self.assertEqual(locked, [])
