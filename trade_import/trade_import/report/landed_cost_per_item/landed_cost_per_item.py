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
	"""The rows of the company and whether the cap cut them."""
	conditions = {"parentfield": "prix"}
	if filters.item_code:
		conditions["item_code"] = filters.item_code
	if filters.reel_seulement:
		conditions["source_cout"] = rules.SOURCE_ACTUAL
	if filters.from_date and filters.to_date:
		conditions["date_reception"] = ("between", [filters.from_date, filters.to_date])
	elif filters.from_date:
		conditions["date_reception"] = (">=", filters.from_date)
	elif filters.to_date:
		conditions["date_reception"] = ("<=", filters.to_date)
	fields = [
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
	]

	def read(extra: dict, limit: int) -> list:
		# parent_doctype: the child rows are permission-checked through their parent Dossier
		return frappe.get_list(
			"Dossier Importation Prix",
			parent_doctype="Dossier Importation",
			filters={**conditions, **extra},
			fields=fields,
			order_by="date_reception asc, parent asc, idx asc",
			limit=limit,
		)

	# dated rows first, the estimates (no reception date) after them
	rows = read({"date_reception": conditions.get("date_reception", ("is", "set"))}, ROW_LIMIT + 1)
	if "date_reception" not in conditions and len(rows) <= ROW_LIMIT:
		rows += read({"date_reception": ("is", "not set")}, ROW_LIMIT + 1 - len(rows))
	truncated = len(rows) > ROW_LIMIT
	rows = rows[:ROW_LIMIT]
	parents = {
		parent.name: parent
		for parent in frappe.get_all(
			"Dossier Importation",
			filters={"name": ("in", list({row.dossier for row in rows}))},
			fields=["name", "status", "company"],
		)
	}
	rows = [row for row in rows if parents.get(row.dossier, {}).get("company") == filters.company]
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	for row in rows:
		row.status = parents[row.dossier].status
		row.currency = currency
	return rows, truncated


def get_chart(filters, data) -> dict | None:
	"""One item over time: its unit cost per Dossier, oldest first."""
	if not filters.item_code or not data:
		return None
	return {
		"data": {
			"labels": [row.dossier for row in data],
			"datasets": [
				{"name": _("Coût de revient unitaire"), "values": [row.cout_unitaire for row in data]}
			],
		},
		"type": "line",
	}
