"""Helpers shared by the test modules. No test class here, so any module can import it."""

from contextlib import contextmanager

import frappe
from frappe.utils import getdate, nowdate


def site_stock_uom() -> str:
	"""ERPNext's default unit « Nos », or the name a tenant gave it: Stock Settings holds it."""
	return frappe.db.get_single_value("Stock Settings", "stock_uom") or "Nos"


def make_user(email: str, *roles: str, case=None) -> str:
	"""A desk user with exactly these roles. The test's rollback removes it; its cached roles are cleared.

	Pass the test case as `case` to clear the user's cache again at cleanup.
	"""
	if case is not None:
		case.addCleanup(frappe.clear_cache, user=email)
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Test DI",
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		).insert(ignore_permissions=True)
	frappe.clear_cache(user=email)
	return email


@contextmanager
def as_user(email: str):
	"""Run the block as `email`, then return to the user the test started with."""
	previous = frappe.session.user
	frappe.set_user(email)
	try:
		yield
	finally:
		frappe.set_user(previous)


def clear_request_cache() -> None:
	"""Drop what `@request_cache` functions kept. A test run is one long request, so their results
	would otherwise outlive the data a test changes."""
	if (cache := getattr(frappe.local, "request_cache", None)) is not None:
		cache.clear()


def _ensure_test_master_data() -> tuple[str, str, str, str, str, str]:
	"""Create isolated test Company, Currency, Price List, Warehouse, Item, and Customer if absent."""
	company = "_Test SC Company"
	abbr = "TSC"
	today = getdate(nowdate())
	year = str(today.year)

	if not frappe.db.exists("Party Type", "Customer"):
		frappe.get_doc(
			{
				"doctype": "Party Type",
				"party_type": "Customer",
				"account_type": "Receivable",
			}
		).insert(ignore_permissions=True)

	# A fresh site (CI) has no Party Types; ERPNext checks a party account against this type.
	if not frappe.db.exists("Party Type", "Supplier"):
		frappe.get_doc(
			{
				"doctype": "Party Type",
				"party_type": "Supplier",
				"account_type": "Payable",
			}
		).insert(ignore_permissions=True)

	if not frappe.db.exists("Warehouse Type", "Transit"):
		frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(ignore_permissions=True)

	if not frappe.db.exists("Stock Entry Type", "Material Receipt"):
		frappe.get_doc(
			{
				"doctype": "Stock Entry Type",
				"name": "Material Receipt",
				"purpose": "Material Receipt",
			}
		).insert(ignore_permissions=True)

	if not frappe.db.exists(
		"Fiscal Year", {"year_start_date": ("<=", today), "year_end_date": (">=", today)}
	):
		frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": f"_Test SC FY {year}",
				"year_start_date": f"{year}-01-01",
				"year_end_date": f"{year}-12-31",
			}
		).insert(ignore_permissions=True)

	if not frappe.db.exists("Company", company):
		country = frappe.db.get_value("Country", {"name": "Morocco"}, "name") or frappe.db.get_value(
			"Country", {}, "name"
		)
		currency = frappe.db.get_value("Currency", {"name": "MAD"}, "name") or frappe.db.get_value(
			"Currency", {"enabled": 1}, "name"
		)
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": company,
				"abbr": abbr,
				"default_currency": currency,
				"country": country,
				"enable_perpetual_inventory": 0,
			}
		).insert(ignore_permissions=True)
	else:
		currency = frappe.db.get_value("Company", company, "default_currency")

	price_list = "_Test SC Selling"
	if not frappe.db.exists("Price List", price_list):
		frappe.get_doc(
			{
				"doctype": "Price List",
				"price_list_name": price_list,
				"enabled": 1,
				"selling": 1,
				"buying": 0,
				"currency": currency,
			}
		).insert(ignore_permissions=True)

	warehouse = frappe.db.get_value("Warehouse", {"company": company, "is_group": 0}, "name")
	if not warehouse:
		parent = frappe.db.get_value("Warehouse", {"company": company, "is_group": 1}, "name")
		wh = frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": "_Test SC Store",
				"company": company,
				"parent_warehouse": parent,
			}
		).insert(ignore_permissions=True)
		warehouse = wh.name

	item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
	if not item_group:
		ig = frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": "_Test SC Item Group",
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
		item_group = ig.name

	uom = site_stock_uom()
	if not frappe.db.exists("UOM", uom):
		uom = frappe.db.get_value("UOM", {"enabled": 1}, "name")
	if not uom:
		u = frappe.get_doc({"doctype": "UOM", "uom_name": "Nos", "enabled": 1}).insert(
			ignore_permissions=True
		)
		uom = u.name

	item_code = "_Test SC Item"
	if not frappe.db.exists("Item", item_code):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": "_Test SC Item",
				"item_group": item_group,
				"stock_uom": uom,
				"is_stock_item": 1,
			}
		).insert(ignore_permissions=True)

	cg = frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
	if not cg:
		cg_doc = frappe.get_doc(
			{
				"doctype": "Customer Group",
				"customer_group_name": "_Test SC Customer Group",
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
		cg = cg_doc.name

	territory = frappe.db.get_value("Territory", {"is_group": 0}, "name")
	if not territory:
		t_doc = frappe.get_doc(
			{
				"doctype": "Territory",
				"territory_name": "_Test SC Territory",
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
		territory = t_doc.name

	customer = "_Test SC Customer"
	if not frappe.db.exists("Customer", customer):
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": customer,
				"customer_type": "Company",
				"customer_group": cg,
				"territory": territory,
			}
		).insert(ignore_permissions=True)

	return company, currency, price_list, warehouse, item_code, customer
