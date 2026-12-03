"""Helpers shared by the test modules. No test class here, so any module can import it."""

from contextlib import contextmanager

import frappe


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
