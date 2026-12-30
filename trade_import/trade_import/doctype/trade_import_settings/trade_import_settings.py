import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt


class TradeImportSettings(Document):
	"""Single settings DocType controlling white-label Trade Import options."""

	def validate(self):
		"""Drop duplicate currency rows; refuse a disabled currency, a negative markup, a default list that cannot take prices, and unusable sales control settings."""
		currencies = []
		for row in self.supplier_currencies:
			if not row.currency or row.currency in currencies:
				continue
			if not frappe.db.get_value("Currency", row.currency, "enabled"):
				frappe.throw(_("La devise {0} est désactivée.").format(row.currency))
			currencies.append(row.currency)
		self.set("supplier_currencies", [{"currency": currency} for currency in currencies])
		if flt(self.get("taux_marge_defaut")) < 0:
			frappe.throw(_("Le taux de marge par défaut ne peut pas être négatif."))
		if self.get("liste_prix_vente_defaut"):
			from trade_import.dossier.pricing import price_list_problem

			# the currency is checked against each Dossier's company, when the default is applied
			problem = price_list_problem(self.liste_prix_vente_defaut, None)
			if problem:
				frappe.throw(problem)
		self._validate_sales_controls()

	def _validate_sales_controls(self):
		"""Refuse a role every user has (an approval or a limit given to everyone means nothing) and
		a reference list that is not an enabled selling list."""
		from frappe.permissions import AUTOMATIC_ROLES

		for fieldname in (
			"role_vente_sous_prix_liste",
			"role_commercial_limite",
			"role_prix_standard",
			"role_modifier_tva_ventes",
		):
			role = self.get(fieldname)
			if role and role in AUTOMATIC_ROLES:
				frappe.throw(
					_(
						"{0} : le rôle {1} est attribué automatiquement à tous les utilisateurs, choisissez-en un autre."
					).format(_(self.meta.get_label(fieldname)), _(role))
				)
		if reference := self.get("liste_prix_reference"):
			selling, enabled = frappe.db.get_value("Price List", reference, ["selling", "enabled"]) or (0, 0)
			if not (selling and enabled):
				frappe.throw(
					_("La liste de prix de référence {0} doit être une liste de vente active.").format(
						reference
					)
				)

	def on_update(self):
		"""Create the payable accounts of any newly listed currency, for every existing company.

		Uses the rows of this document, not the cached settings, which are still stale here.
		During a migration or fixture import errors are logged and the warnings are skipped.
		"""
		from trade_import.client_prices import keep_auto_insert_off
		from trade_import.foreign_payables import (
			_is_unattended,
			ensure_payable_accounts,
			warn_missing_unrealized_exchange_account,
		)

		keep_auto_insert_off(self)
		currencies = [row.currency for row in self.supplier_currencies if row.currency]
		unattended = _is_unattended()
		ensure_payable_accounts(currencies=currencies, strict=not unattended)
		if not unattended:
			warn_missing_unrealized_exchange_account(currencies)
			self._handle_stock_comptable_toggle()

	def _handle_stock_comptable_toggle(self):
		"""Seed the ledger when it is switched on for the first time, and warn when it is switched off.

		Without an opening balance every bin starts at 0, so the first invoice of existing stock
		would be refused (or push the bin negative). A ledger that already has entries is never
		reseeded here; the button on the form does it on request.
		"""
		from trade_import.stock_comptable import enqueue_seeding, ledger_has_entries

		before = self.get_doc_before_save()
		was_on = bool(cint(before.enable_stock_comptable)) if before else False
		is_on = bool(cint(self.enable_stock_comptable))

		if is_on and not was_on:
			if ledger_has_entries():
				frappe.msgprint(
					_(
						"Le stock comptable avait déjà des mouvements. Les mouvements faits pendant la "
						"désactivation ne sont pas rejoués ; utilisez « Initialiser depuis le stock réel » "
						"pour créer les soldes manquants."
					),
					indicator="orange",
				)
			else:
				enqueue_seeding()
				frappe.msgprint(
					_(
						"Initialisation du stock comptable depuis le stock réel lancée en arrière-plan. "
						"Un message vous prévient à la fin."
					),
					indicator="green",
					alert=True,
				)
		elif was_on and not is_on:
			frappe.msgprint(
				_(
					"Les mouvements de stock faits pendant que le stock comptable est désactivé ne seront "
					"pas rejoués à sa réactivation."
				),
				indicator="orange",
			)
