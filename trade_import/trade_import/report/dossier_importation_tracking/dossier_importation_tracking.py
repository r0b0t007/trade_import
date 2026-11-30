"""Suivi des dossiers d'importation: one row per Dossier, read-only (CHW-106)."""

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, flt, getdate

from trade_import.dossier import rules

DATE_FIELDS = (
	"date_depart_prevue",
	"date_depart_reelle",
	"date_arrivee_prevue",
	"date_arrivee_reelle",
	"date_dedouanement_prevue",
	"date_dedouanement_reelle",
	"date_reception_prevue",
	"date_reception_reelle",
)

ROW_LIMIT = 5000


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.company:
		frappe.throw(_("Choisissez une société."))
	rows = get_data(filters)
	message = None
	if len(rows) > ROW_LIMIT:
		rows = rows[:ROW_LIMIT]
		message = _("Résultat tronqué à {0} lignes : affinez les filtres.").format(ROW_LIMIT)
	return get_columns(), rows, message


def gap_percent(estimate: float, actual: float) -> float | None:
	"""(actual - estimate) / estimate in %, once both are known."""
	if not flt(estimate) or not flt(actual):
		return None
	return flt((flt(actual) - flt(estimate)) / flt(estimate) * 100, 2)


def transit_days(departed, arrived, today, status) -> int | None:
	"""Days from the actual departure to the actual arrival; to today only while in transit."""
	if not departed:
		return None
	if not arrived:
		if status not in (rules.STATUS_IN_TRANSIT, rules.STATUS_IN_CUSTOMS):
			return None
		arrived = today
	days = date_diff(arrived, departed)
	return days if days >= 0 else None


def get_columns() -> list[dict]:
	date_labels = {
		"date_depart_prevue": _("Départ prévu"),
		"date_depart_reelle": _("Départ réel"),
		"date_arrivee_prevue": _("Arrivée prévue"),
		"date_arrivee_reelle": _("Arrivée réelle"),
		"date_dedouanement_prevue": _("Dédouanement prévu"),
		"date_dedouanement_reelle": _("Dédouanement réel"),
		"date_reception_prevue": _("Réception prévue"),
		"date_reception_reelle": _("Réception réelle"),
	}
	columns = [
		{
			"fieldname": "name",
			"label": _("Dossier"),
			"fieldtype": "Link",
			"options": "Dossier Importation",
			"width": 140,
		},
		{"fieldname": "status", "label": _("Statut"), "fieldtype": "Data", "width": 120},
		{"fieldname": "transport_mode", "label": _("Mode de transport"), "fieldtype": "Data", "width": 110},
		{"fieldname": "port_arrivee", "label": _("Port d'arrivée"), "fieldtype": "Data", "width": 120},
	]
	columns += [
		{"fieldname": field, "label": date_labels[field], "fieldtype": "Date", "width": 105}
		for field in DATE_FIELDS
	]
	columns += [
		{
			"fieldname": "total_valeur_mad",
			"label": _("Valeur des marchandises"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 140,
		},
		{
			"fieldname": "total_frais_estime",
			"label": _("Frais estimés"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"fieldname": "total_frais_reel",
			"label": _("Frais réels"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{"fieldname": "ecart_pct", "label": _("Écart (%)"), "fieldtype": "Percent", "width": 90},
		{"fieldname": "jours_transit", "label": _("Jours de transit"), "fieldtype": "Int", "width": 100},
		{
			"fieldname": "currency",
			"label": _("Devise"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]
	return columns


def get_data(filters) -> list[frappe._dict]:
	conditions = [["company", "=", filters.company]]
	if filters.status:
		conditions.append(["status", "=", filters.status])
	if filters.port_arrivee:
		conditions.append(["port_arrivee", "like", f"%{filters.port_arrivee}%"])
	if filters.from_date:
		conditions.append(["creation", ">=", filters.from_date])
	if filters.to_date:
		conditions.append(["creation", "<", add_days(filters.to_date, 1)])
	if filters.supplier:
		names = frappe.get_all(
			"Dossier Importation Article",
			filters={
				"supplier": filters.supplier,
				"parenttype": "Dossier Importation",
				"parent": (
					"in",
					frappe.get_all("Dossier Importation", filters={"company": filters.company}, pluck="name"),
				),
			},
			pluck="parent",
			distinct=True,
		)
		if not names:
			return []
		conditions.append(["name", "in", names])
	fields = [
		"name",
		"status",
		"transport_mode",
		"port_arrivee",
		"total_valeur_mad",
		"total_frais_estime",
		"total_frais_reel",
		*DATE_FIELDS,
	]
	# get_list: the user's own read rights on the Dossier apply (User Permissions included)
	rows = frappe.get_list(
		"Dossier Importation",
		filters=conditions,
		fields=fields,
		order_by="creation desc",
		limit=ROW_LIMIT + 1,
	)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	today = getdate()
	for row in rows:
		row.currency = currency
		row.ecart_pct = gap_percent(row.total_frais_estime, row.total_frais_reel)
		row.jours_transit = transit_days(row.date_depart_reelle, row.date_arrivee_reelle, today, row.status)
	return rows
