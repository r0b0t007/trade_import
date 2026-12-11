"""Dossier Importation: who may do the import manager's actions (CHW-106).

"Responsable Import" gets these actions through the Dossier, not through rights on ERPNext's own
DocTypes: the first Custom DocPerm on a DocType replaces all of its standard permissions, which a
generic app must not freeze in a fixture. The server checks the role here, then writes the draft
voucher or the Item Price itself. A user who already had ERPNext's rights for the action keeps it.
"""

import frappe
from frappe import _

ROLE_IMPORT_MANAGER = "Responsable Import"
IMPORT_MANAGER_ROLES = (ROLE_IMPORT_MANAGER, "System Manager")


def is_import_manager() -> bool:
	return bool(set(IMPORT_MANAGER_ROLES) & set(frappe.get_roles()))


def require_import_manager(message: str) -> None:
	"""Raise a PermissionError with `message` unless the user is an import manager."""
	if not is_import_manager():
		frappe.throw(message, frappe.PermissionError, title=_("Action non autorisée"))


def require_finalise() -> None:
	"""Finalising costs: an import manager, or a user who may create a Landed Cost Voucher."""
	if is_import_manager() or frappe.has_permission("Landed Cost Voucher", "create"):
		return
	frappe.throw(
		_(
			"Seul un responsable des importations, ou un utilisateur qui peut créer un bon de coût d'achat, peut finaliser les coûts."
		),
		frappe.PermissionError,
		title=_("Action non autorisée"),
	)


def require_price_update() -> None:
	"""Updating prices: an import manager, or a user who may create and change Item Price; either
	way a user who may manage standard prices (`role_prix_standard`, client_prices), since the
	Dossier writes the list's standard prices."""
	from trade_import.client_prices import may_manage_standard_prices

	if not may_manage_standard_prices():
		frappe.throw(
			_("Seul le rôle {0} met à jour les prix standard de la liste de prix.").format(
				_(frappe.get_cached_doc("Trade Import Settings").role_prix_standard)
			),
			frappe.PermissionError,
			title=_("Action non autorisée"),
		)
	if is_import_manager() or (
		frappe.has_permission("Item Price", "create") and frappe.has_permission("Item Price", "write")
	):
		return
	frappe.throw(
		_(
			"Seul un responsable des importations, ou un utilisateur qui gère les prix des articles, peut mettre à jour la liste de prix."
		),
		frappe.PermissionError,
		title=_("Action non autorisée"),
	)
