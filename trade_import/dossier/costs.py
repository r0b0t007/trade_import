"""Dossier Importation: import costs (CHW-106). Cost lines, cost invoices, the landed cost voucher."""

import json

import frappe
from frappe import _
from frappe.utils import flt

from trade_import.dossier import rules, split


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


def _cost_lines(dossier: str, ignore_invoice: str | None = None) -> list[frappe._dict]:
	"""Submitted cost invoice lines of the Dossier, in company currency."""
	invoice = frappe.qb.DocType("Purchase Invoice")
	line = frappe.qb.DocType("Purchase Invoice Item")
	query = (
		frappe.qb.from_(line)
		.join(invoice)
		.on(line.parent == invoice.name)
		.select(
			line.type_frais_importation.as_("type_frais"),
			line.parent.as_("invoice"),
			line.expense_account,
			line.base_net_amount,
			invoice.claimed_landed_cost_amount.as_("claimed"),
		)
		.where(
			(invoice.docstatus == 1)
			& (invoice.dossier_importation == dossier)
			& (line.type_frais_importation.isnotnull())
			& (line.type_frais_importation != "")
		)
		.orderby(invoice.posting_date)
		.orderby(invoice.creation)
	)
	if ignore_invoice:
		query = query.where(invoice.name != ignore_invoice)
	entries = query.run(as_dict=True)
	precision = frappe.get_precision("Dossier Importation Frais", "montant_reel")
	totals: dict[str, float] = {}
	for entry in entries:
		totals[entry.invoice] = totals.get(entry.invoice, 0) + flt(entry.base_net_amount)
	for entry in entries:
		entry.invoice_total = flt(totals[entry.invoice], precision)
		# posted: the invoice's claimed amount covers all its cost lines
		entry.posted = flt(entry.claimed, precision) >= entry.invoice_total
	return entries


def _has_submitted_voucher(dossier: str) -> bool:
	return bool(frappe.db.exists("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 1}))


def refresh_costs(dossier: str, ignore_invoice: str | None = None) -> None:
	"""Actual and posted amounts of the cost lines, from the submitted cost invoices.

	A cost type with an invoice but no line on the Dossier gets a line with the type's default
	method. `couts_finalises` is set when a voucher is submitted and no cost invoice is left
	unclaimed. The save sets `from_linked_document`, which skips the user guards on the item lines.
	"""
	doc = frappe.get_doc("Dossier Importation", dossier)
	cost_lines = _cost_lines(dossier, ignore_invoice)
	actual: dict[str, float] = {}
	posted: dict[str, float] = {}
	for entry in cost_lines:
		actual[entry.type_frais] = actual.get(entry.type_frais, 0) + flt(entry.base_net_amount)
		if entry.posted:
			posted[entry.type_frais] = posted.get(entry.type_frais, 0) + flt(entry.base_net_amount)
	rows = {row.type_frais: row for row in doc.frais}
	for type_frais in actual:
		if type_frais not in rows:
			rows[type_frais] = doc.append("frais", {"type_frais": type_frais})
	for type_frais, row in rows.items():
		row.montant_reel = flt(actual.get(type_frais, 0), row.precision("montant_reel"))
		row.montant_comptabilise = flt(posted.get(type_frais, 0), row.precision("montant_comptabilise"))
	unclaimed = any(not entry.posted for entry in cost_lines)
	doc.couts_finalises = 1 if _has_submitted_voucher(dossier) and not unclaimed else 0
	doc.flags.from_linked_document = True
	doc.save(ignore_permissions=True)


def invoice_validate(doc, method=None) -> None:
	"""A cost line needs a Dossier of the same company, and a stock invoice cannot carry one."""
	if not any(row.get("type_frais_importation") for row in doc.get("items") or []):
		return
	if not doc.get("dossier_importation"):
		frappe.throw(
			_("Une ligne de frais d'importation demande un dossier d'importation sur la facture."),
			title=_("Dossier manquant"),
		)
	if doc.get("update_stock"):
		frappe.throw(
			_("Une facture qui met à jour le stock ne peut pas porter de ligne de frais d'importation."),
			title=_("Facture de stock"),
		)
	company = frappe.db.get_value("Dossier Importation", doc.dossier_importation, "company")
	if company is None:
		frappe.throw(
			_("Le dossier d'importation {0} n'existe pas.").format(frappe.bold(doc.dossier_importation)),
			title=_("Dossier introuvable"),
		)
	if company != doc.company:
		frappe.throw(
			_("Le dossier {0} appartient à la société {1}, pas à {2}.").format(
				frappe.bold(doc.dossier_importation), frappe.bold(company), frappe.bold(doc.company)
			),
			title=_("Société différente"),
		)


def invoice_on_submit(doc, method=None) -> None:
	if doc.get("dossier_importation") and any(r.get("type_frais_importation") for r in doc.items):
		refresh_costs(doc.dossier_importation)


def invoice_on_cancel(doc, method=None) -> None:
	if doc.get("dossier_importation") and any(r.get("type_frais_importation") for r in doc.items):
		refresh_costs(doc.dossier_importation, ignore_invoice=doc.name)


def create_voucher(dossier: str) -> str:
	"""A draft Landed Cost Voucher for the cost invoices not claimed yet, split on the received items."""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	if frappe.db.exists("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 0}):
		frappe.throw(_("Un brouillon de bon de coût d'achat existe déjà pour ce dossier."))
	if (
		not doc.articles
		or not doc.receptions
		or any(flt(row.received_qty, 6) < flt(row.qty, 6) for row in doc.articles)
	):
		frappe.throw(_("Toutes les lignes doivent être reçues avant de finaliser les coûts."))
	entries = _cost_lines(dossier)
	for entry in entries:
		if not entry.posted and flt(entry.claimed) > 0:
			frappe.throw(
				_(
					"La facture {0} est déjà partiellement prise en compte par un autre bon de coût d'achat : finalisez-la à la main ou annulez ce bon."
				).format(frappe.bold(entry.invoice)),
				title=_("Facture partiellement prise en compte"),
			)
	unclaimed = [entry for entry in entries if not entry.posted]
	if not unclaimed:
		frappe.throw(_("Aucune facture de frais à comptabiliser : toutes sont déjà prises en compte."))

	precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
	currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	# Round each entry once, so the three groupings below add up to the same total to the centime.
	for entry in unclaimed:
		entry.amount = flt(entry.base_net_amount, precision)
	reception_rows = [
		{
			"key": row.purchase_receipt_item,
			"valeur": flt(row.base_net_amount),
			"quantite": flt(row.stock_qty),
			"poids": flt(row.poids_kg),
			"volume": flt(row.volume_m3),
		}
		for row in doc.receptions
	]
	methods = {row.type_frais: row for row in doc.frais}
	per_item: dict[str, float] = {row["key"]: 0.0 for row in reception_rows}
	by_type: dict[str, float] = {}
	by_charge: dict[tuple, float] = {}
	by_invoice: dict[str, float] = {}
	for entry in unclaimed:
		by_type[entry.type_frais] = by_type.get(entry.type_frais, 0) + entry.amount
		charge = (entry.type_frais, entry.expense_account)
		by_charge[charge] = by_charge.get(charge, 0) + entry.amount
		by_invoice[entry.invoice] = by_invoice.get(entry.invoice, 0) + entry.amount
	for type_frais, amount in by_type.items():
		cost_line = methods[type_frais]
		repartition = None
		if cost_line.repartition:
			repartition = {key: flt(value) for key, value in json.loads(cost_line.repartition).items()}
		try:
			shares = split.split_amount(
				reception_rows, flt(amount, precision), cost_line.methode, precision, repartition
			)
		except split.SplitError as error:
			frappe.throw(
				_("Répartition impossible pour le frais {0} : {1}").format(
					frappe.bold(type_frais), str(error)
				),
				title=_("Répartition impossible"),
			)
		for key, share in shares.items():
			per_item[key] += share

	voucher = frappe.new_doc("Landed Cost Voucher")
	voucher.company = doc.company
	voucher.posting_date = frappe.utils.nowdate()
	voucher.dossier_importation = doc.name
	voucher.distribute_charges_based_on = "Distribute Manually"
	cost_centers = dict(
		frappe.get_all(
			"Purchase Receipt Item",
			filters={"name": ("in", list(per_item))},
			fields=["name", "cost_center"],
			as_list=True,
		)
	)
	for receipt in sorted({row.purchase_receipt for row in doc.receptions}):
		voucher.append(
			"purchase_receipts",
			{"receipt_document_type": "Purchase Receipt", "receipt_document": receipt},
		)
	for row in doc.receptions:
		voucher.append(
			"items",
			{
				"item_code": row.item_code,
				"qty": row.qty,
				"rate": flt(row.base_net_amount) / flt(row.qty) if flt(row.qty) else 0,
				"amount": row.base_net_amount,
				"receipt_document_type": "Purchase Receipt",
				"receipt_document": row.purchase_receipt,
				"purchase_receipt_item": row.purchase_receipt_item,
				"cost_center": cost_centers.get(row.purchase_receipt_item),
				"applicable_charges": flt(per_item[row.purchase_receipt_item], precision),
			},
		)
	for (type_frais, account), amount in by_charge.items():
		voucher.append(
			"taxes",
			{
				"description": type_frais,
				"expense_account": account,
				"account_currency": currency,
				"exchange_rate": 1,
				"amount": flt(amount, precision),
				"base_amount": flt(amount, precision),
			},
		)
	for invoice, amount in by_invoice.items():
		voucher.append("vendor_invoices", {"vendor_invoice": invoice, "amount": flt(amount, precision)})
	voucher.insert()
	return voucher.name


def _refresh_after_voucher(doc) -> None:
	if doc.get("dossier_importation"):
		refresh_costs(doc.dossier_importation)


def voucher_on_submit(doc, method=None) -> None:
	_refresh_after_voucher(doc)


def voucher_on_cancel(doc, method=None) -> None:
	_refresh_after_voucher(doc)
