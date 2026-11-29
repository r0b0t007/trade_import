"""Coût de revient par article: the landed cost per stock unit per item and Dossier, over time (CHW-106)."""

import frappe
from frappe import _

from trade_import.dossier import rules

ROW_LIMIT = 5000


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.company:
		frappe.throw(_("Choisissez une société."))
	data, truncated = get_rows(filters)
	message = (
		_("Résultat tronqué à {0} lignes : affinez les filtres.").format(ROW_LIMIT) if truncated else None
	)
	return get_columns(), data, message, get_chart(filters, data)


def get_columns() -> list[dict]:
	return [
		{"fieldname": "date_reception", "label": _("Dernière réception"), "fieldtype": "Date", "width": 110},
		{
			"fieldname": "dossier",
			"label": _("Dossier"),
			"fieldtype": "Link",
			"options": "Dossier Importation",
			"width": 140,
		},
		{"fieldname": "status", "label": _("Statut"), "fieldtype": "Data", "width": 120},
		{
			"fieldname": "item_code",
			"label": _("Article"),
			"fieldtype": "Link",
			"options": "Item",
			"width": 140,
		},
		{"fieldname": "item_name", "label": _("Désignation"), "fieldtype": "Data", "width": 160},
		{
			"fieldname": "stock_uom",
			"label": _("Unité de stock"),
			"fieldtype": "Link",
			"options": "UOM",
			"width": 90,
		},
		{"fieldname": "stock_qty", "label": _("Quantité"), "fieldtype": "Float", "width": 90},
		{
			"fieldname": "valeur_marchandises",
			"label": _("Valeur des marchandises"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 130,
		},
		{
			"fieldname": "frais",
			"label": _("Frais"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 110,
		},
		{
			"fieldname": "cout_unitaire",
			"label": _("Coût de revient unitaire"),
			"fieldtype": "Currency",
			"options": "currency",
			"precision": 6,
			"width": 140,
		},
		{"fieldname": "source_cout", "label": _("Source"), "fieldtype": "Data", "width": 80},
		{
			"fieldname": "prix_suggere",
			"label": _("Prix suggéré (HT)"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{"fieldname": "remarque", "label": _("Remarque"), "fieldtype": "Data", "width": 200},
		{
			"fieldname": "currency",
			"label": _("Devise"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]


def get_data(filters) -> list[frappe._dict]:
	return get_rows(filters)[0]


def get_rows(filters) -> tuple[list[frappe._dict], bool]:
	"""The rows of the company, newest first, and whether the cap cut them.

	The company is filtered in the query, before the cap, and the cap drops the oldest rows; the
	estimates not received yet (no reception date) come after the dated rows.
	"""
	conditions = [
		["Dossier Importation Prix", "parentfield", "=", "prix"],
		["Dossier Importation", "company", "=", filters.company],
	]
	if filters.item_code:
		conditions.append(["Dossier Importation Prix", "item_code", "=", filters.item_code])
	if filters.reel_seulement:
		conditions.append(["Dossier Importation Prix", "source_cout", "=", rules.SOURCE_ACTUAL])
	if filters.from_date:
		conditions.append(["Dossier Importation Prix", "date_reception", ">=", filters.from_date])
	if filters.to_date:
		conditions.append(["Dossier Importation Prix", "date_reception", "<=", filters.to_date])
	# parent_doctype: the child rows are permission-checked through their parent Dossier
	rows = frappe.get_list(
		"Dossier Importation Prix",
		parent_doctype="Dossier Importation",
		filters=conditions,
		fields=[
			"parent as dossier",
			"date_reception",
			"item_code",
			"item_name",
			"stock_uom",
			"stock_qty",
			"valeur_marchandises",
			"frais",
			"cout_unitaire",
			"source_cout",
			"prix_suggere",
			"remarque",
		],
		# a descending date puts the rows without one last
		order_by="date_reception desc, parent desc, idx asc",
		limit=ROW_LIMIT + 1,
	)
	truncated = len(rows) > ROW_LIMIT
	rows = rows[:ROW_LIMIT]
	statuses = dict(
		frappe.get_all(
			"Dossier Importation",
			filters={"name": ("in", list({row.dossier for row in rows}))},
			fields=["name", "status"],
			as_list=True,
		)
	)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	for row in rows:
		row.status = statuses.get(row.dossier)
		row.currency = currency
	return rows, truncated


def get_chart(filters, data) -> dict | None:
	"""One item over time: its unit cost per Dossier, oldest first, the estimates not received yet last."""
	if not filters.item_code or not data:
		return None
	rows = [row for row in reversed(data) if row.date_reception] + [
		row for row in data if not row.date_reception
	]
	return {
		"data": {
			"labels": [row.dossier for row in rows],
			"datasets": [
				{"name": _("Coût de revient unitaire"), "values": [row.cout_unitaire for row in rows]}
			],
		},
		"type": "line",
	}
