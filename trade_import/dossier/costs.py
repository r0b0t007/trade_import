"""Dossier Importation: import costs (CHW-106). Cost lines, cost invoices, the landed cost voucher."""

import frappe
from frappe import _
from frappe.utils import flt

from trade_import.dossier import rules


def prepare_costs(doc) -> None:
	"""Defaults, checks, gaps and totals of the cost lines. Runs on every save."""
	seen = set()
	for row in doc.get("frais") or []:
		if row.type_frais in seen:
			frappe.throw(
				_("Ligne {0} : le type de frais {1} ne peut figurer qu'une seule fois par dossier.").format(
					row.idx, frappe.bold(row.type_frais)
				)
			)
		seen.add(row.type_frais)
		if flt(row.montant_estime) < 0:
			frappe.throw(_("Ligne {0} : le montant estimé ne peut pas être négatif.").format(row.idx))
		if not row.methode:
			row.methode = frappe.db.get_value("Type Frais Importation", row.type_frais, "methode_par_defaut")
		if row.methode not in rules.METHODS:
			frappe.throw(_("Ligne {0} : méthode de répartition inconnue.").format(row.idx))
		row.ecart = flt(flt(row.montant_reel) - flt(row.montant_estime), row.precision("ecart"))
	frais = doc.get("frais") or []
	doc.total_frais_estime = flt(
		sum(flt(r.montant_estime) for r in frais), doc.precision("total_frais_estime")
	)
	doc.total_frais_reel = flt(sum(flt(r.montant_reel) for r in frais), doc.precision("total_frais_reel"))
	goods = flt(doc.total_valeur_mad)
	# Before any invoice the estimate gives the expected share; once costs are invoiced, the actual.
	base = doc.total_frais_reel if flt(doc.total_frais_reel) else doc.total_frais_estime
	doc.pourcentage_frais = flt(base / goods * 100, 2) if goods else 0
