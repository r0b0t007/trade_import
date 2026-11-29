"""Dossier Importation: import costs (CHW-106). Cost lines, cost invoices, the landed cost voucher."""

import json

import frappe
from frappe import _
from frappe.query_builder.custom import ConstantColumn
from frappe.utils import flt

from trade_import.dossier import access, rules, split


def keep_cost_amounts(doc) -> None:
	"""On a user save, the actual and posted amounts of the cost lines are the saved ones.

	A user may add a cost line, change its method, estimate and split, and remove a line with no
	actual or posted amount. A line with one keeps its place and its cost type. A new line starts
	at zero: `refresh_costs` sets its amounts from the cost invoices and cash entries. The gap is
	recomputed from these amounts in `prepare_costs`.
	"""
	before = None if doc.is_new() else doc.get_doc_before_save()
	saved = {row.type_frais: row for row in before.frais} if before else {}
	kept = {row.type_frais for row in doc.get("frais") or []}
	for type_frais, row in saved.items():
		if type_frais not in kept and (flt(row.montant_reel) or flt(row.montant_comptabilise)):
			frappe.throw(
				_(
					"Le frais {0} a un montant réel ou comptabilisé : sa ligne ne peut pas être retirée ni changer de type."
				).format(frappe.bold(type_frais)),
				title=_("Ligne de frais verrouillée"),
			)
	for row in doc.get("frais") or []:
		old = saved.get(row.type_frais)
		row.montant_reel = flt(old.montant_reel) if old else 0
		row.montant_comptabilise = flt(old.montant_comptabilise) if old else 0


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


def _invoice_lines(dossier: str, ignore_document: str | None = None) -> list[frappe._dict]:
	"""Submitted cost invoice lines of the Dossier, in company currency."""
	invoice = frappe.qb.DocType("Purchase Invoice")
	line = frappe.qb.DocType("Purchase Invoice Item")
	query = (
		frappe.qb.from_(line)
		.join(invoice)
		.on(line.parent == invoice.name)
		.select(
			line.type_frais_importation.as_("type_frais"),
			line.parent.as_("document"),
			ConstantColumn("invoice").as_("kind"),
			line.expense_account,
			line.base_net_amount,
			invoice.claimed_landed_cost_amount.as_("claimed"),
			invoice.is_return,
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
	if ignore_document:
		query = query.where(invoice.name != ignore_document)
	entries = query.run(as_dict=True)
	covered = _covered_names(dossier, "avoirs_frais")
	precision = frappe.get_precision("Dossier Importation Frais", "montant_reel")
	totals: dict[str, float] = {}
	for entry in entries:
		totals[entry.document] = totals.get(entry.document, 0) + flt(entry.base_net_amount)
	for entry in entries:
		entry.invoice_total = flt(totals[entry.document], precision)
		if entry.is_return:
			# ERPNext's claim is not made for returns: a credit note is posted when a submitted
			# voucher of the Dossier lists it in `avoirs_frais`
			entry.posted = entry.document in covered
		else:
			# posted: the invoice's cost lines total above zero and its claimed amount covers them
			# (a total of zero or below is refused at save, see `_check_invoice_total`)
			entry.posted = entry.invoice_total > 0 and flt(entry.claimed, precision) >= entry.invoice_total
	return entries


def _cash_lines(dossier: str, ignore_document: str | None = None) -> list[frappe._dict]:
	"""Submitted cash entries of the Dossier, one per Journal Entry, in company currency.

	A cash entry is posted when a submitted voucher of the Dossier lists it in `entrees_especes`.
	"""
	entry = frappe.qb.DocType("Journal Entry")
	row = frappe.qb.DocType("Journal Entry Account")
	query = (
		frappe.qb.from_(row)
		.join(entry)
		.on(row.parent == entry.name)
		.select(
			entry.type_frais_importation.as_("type_frais"),
			entry.name.as_("document"),
			ConstantColumn("cash").as_("kind"),
			row.account.as_("expense_account"),
			row.debit.as_("base_net_amount"),
		)
		.where(
			(entry.docstatus == 1)
			& (entry.dossier_importation == dossier)
			& (entry.type_frais_importation.isnotnull())
			& (entry.type_frais_importation != "")
			& (row.debit > 0)
		)
		.orderby(entry.posting_date)
		.orderby(entry.creation)
	)
	if ignore_document:
		query = query.where(entry.name != ignore_document)
	entries = query.run(as_dict=True)
	covered = _covered_names(dossier, "entrees_especes")
	for item in entries:
		item.is_return = 0
		item.claimed = 0
		item.posted = item.document in covered
	return entries


def _cost_lines(dossier: str, ignore_document: str | None = None) -> list[frappe._dict]:
	"""Submitted cost invoice lines and cash entries of the Dossier, oldest first within each kind."""
	return _invoice_lines(dossier, ignore_document) + _cash_lines(dossier, ignore_document)


def _parse_names(raw, voucher: str | None = None, label: str = "") -> list[str]:
	"""The document names of a voucher list field (`avoirs_frais`, `entrees_especes`); invalid text is a French error."""
	if not raw:
		return []
	try:
		names = json.loads(raw)
	except ValueError:
		names = None
	if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
		frappe.throw(
			_("Le champ « {0} » du bon {1} n'est pas une liste valide.").format(
				label, frappe.bold(voucher or "")
			),
			title=_("Liste invalide"),
		)
	return names


def _covered_vouchers(dossier: str, fieldname: str) -> dict[str, str]:
	"""Document -> the submitted voucher of the Dossier that lists it in `fieldname`."""
	labels = {"avoirs_frais": _("Avoirs de frais"), "entrees_especes": _("Frais en espèces")}
	covered: dict[str, str] = {}
	for voucher in frappe.get_all(
		"Landed Cost Voucher",
		filters={"dossier_importation": dossier, "docstatus": 1},
		fields=["name", fieldname],
		order_by="creation",
	):
		for name in _parse_names(voucher.get(fieldname), voucher.name, labels[fieldname]):
			covered.setdefault(name, voucher.name)
	return covered


def _covered_names(dossier: str, fieldname: str) -> set[str]:
	"""Documents listed in `fieldname` by the submitted vouchers of the Dossier."""
	return set(_covered_vouchers(dossier, fieldname))


def _has_submitted_voucher(dossier: str) -> bool:
	return bool(frappe.db.exists("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 1}))


def refresh_costs(dossier: str, ignore_document: str | None = None) -> None:
	"""Actual and posted amounts of the cost lines, from the submitted cost invoices and cash entries.

	A cost type with an invoice but no line on the Dossier gets a line with the type's default
	method. `couts_finalises` is set when a voucher is submitted and no cost invoice or cash entry is
	left unclaimed. The save sets `from_linked_document`, which skips the user guards on the item lines.
	The Dossier row is locked first, as in `create_voucher` and `voucher_validate`.
	"""
	doc = frappe.get_doc("Dossier Importation", dossier, for_update=True)
	cost_lines = _cost_lines(dossier, ignore_document)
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
	"""A cost line needs an open Dossier of the same company; a stock invoice cannot carry one."""
	returned_lines = _returned_cost_lines(doc)
	if not returned_lines and not any(row.get("type_frais_importation") for row in doc.get("items") or []):
		return
	returned_dossier = None
	if doc.get("is_return") and doc.get("return_against"):
		returned_dossier = frappe.db.get_value("Purchase Invoice", doc.return_against, "dossier_importation")
		if not doc.get("dossier_importation"):
			# the field is no_copy: a credit note takes the Dossier of the invoice it returns
			doc.dossier_importation = returned_dossier
	if not doc.get("dossier_importation"):
		frappe.throw(
			_("Une ligne de frais d'importation demande un dossier d'importation sur la facture."),
			title=_("Dossier manquant"),
		)
	if doc.get("is_return") and doc.get("return_against") and doc.dossier_importation != returned_dossier:
		frappe.throw(
			_("Cet avoir doit porter le dossier de la facture qu'il retourne ({0}).").format(
				frappe.bold(returned_dossier or _("aucun dossier"))
			),
			title=_("Dossier de l'avoir"),
		)
	if doc.get("update_stock"):
		frappe.throw(
			_("Une facture qui met à jour le stock ne peut pas porter de ligne de frais d'importation."),
			title=_("Facture de stock"),
		)
	dossier = frappe.db.get_value("Dossier Importation", doc.dossier_importation, ["company"], as_dict=True)
	if dossier is None:
		frappe.throw(
			_("Le dossier d'importation {0} n'existe pas.").format(frappe.bold(doc.dossier_importation)),
			title=_("Dossier introuvable"),
		)
	if dossier.company != doc.company:
		frappe.throw(
			_("Le dossier {0} appartient à la société {1}, pas à {2}.").format(
				frappe.bold(doc.dossier_importation), frappe.bold(dossier.company), frappe.bold(doc.company)
			),
			title=_("Société différente"),
		)
	_check_dossier_open(doc.dossier_importation)
	for row in doc.get("items") or []:
		if row.get("type_frais_importation"):
			_check_cost_line(row)
	if returned_lines is not None:
		_check_returned_lines(doc, returned_lines)
	elif not doc.get("is_return"):
		_check_invoice_total(doc)


def _check_invoice_total(doc) -> None:
	"""The cost lines of an invoice that is not a credit note add up to more than zero.

	ERPNext claims a voucher amount only up to an invoice's total, so a total of zero or below could
	never be claimed; a cost taken back is a credit note on the invoice it reduces.
	"""
	precision = frappe.get_precision("Purchase Invoice Item", "base_net_amount")
	total = flt(
		sum(flt(row.base_net_amount) for row in doc.get("items") or [] if row.get("type_frais_importation")),
		precision,
	)
	if total <= 0:
		frappe.throw(
			_(
				"Le total des lignes de frais d'une facture doit être supérieur à zéro : un frais repris se fait par un avoir sur la facture qu'il réduit."
			),
			title=_("Total des frais"),
		)


def _returned_cost_lines(doc) -> dict | None:
	"""The cost lines of the invoice a credit note returns, by line name; None if `doc` is no return."""
	if not (doc.get("is_return") and doc.get("return_against")):
		return None
	lines = frappe.get_all(
		"Purchase Invoice Item",
		filters={"parent": doc.return_against, "type_frais_importation": ("is", "set")},
		fields=["name", "idx", "type_frais_importation", "expense_account"],
	)
	return {line.name: line for line in lines}


def _check_returned_lines(doc, returned_lines: dict) -> None:
	"""Each return row keeps the cost type and the expense account of the line it returns.

	The voucher books each cost on its own account, by cost type. A credit note on another type or
	account, or one that clears the type, would leave the stock and the expense accounts misstated.
	Rows are matched to their source line by `purchase_invoice_item`.
	"""
	for row in doc.get("items") or []:
		source = returned_lines.get(row.get("purchase_invoice_item"))
		if source is None:
			if row.get("type_frais_importation"):
				frappe.throw(
					_(
						"Ligne {0} : un avoir ne peut porter un type de frais que sur une ligne de frais de la facture qu'il retourne."
					).format(row.idx),
					title=_("Ligne de frais inconnue"),
				)
			continue
		if (
			row.get("type_frais_importation") != source.type_frais_importation
			or row.get("expense_account") != source.expense_account
		):
			frappe.throw(
				_(
					"Ligne {0} : l'avoir doit garder le type de frais ({1}) et le compte de charges ({2}) de la ligne {3} qu'il retourne."
				).format(
					row.idx,
					frappe.bold(source.type_frais_importation),
					frappe.bold(source.expense_account),
					source.idx,
				),
				title=_("Ligne de l'avoir"),
			)


# Expense accounts that still do not suit a cost spread over the stock value.
UNSUITABLE_EXPENSE_ACCOUNT_TYPES = (
	"Depreciation",
	"Round Off",
	"Stock Adjustment",
)


def _check_expense_account(account_name: str | None, where: str) -> None:
	"""The account of a cost is a real expense account, not tax, depreciation, round off or stock adjustment."""
	account = (
		frappe.get_cached_value("Account", account_name, ["account_type", "root_type"], as_dict=True)
		if account_name
		else None
	)
	if account and account.account_type == "Tax":
		frappe.throw(
			_(
				"{0} : le compte {1} est un compte de taxe. La TVA à l'importation récupérable ne doit pas porter de type de frais : mettez-la sur une ligne sans type de frais."
			).format(where, frappe.bold(account_name)),
			title=_("Compte de taxe"),
		)
	if account and (
		account.root_type != "Expense" or account.account_type in UNSUITABLE_EXPENSE_ACCOUNT_TYPES
	):
		frappe.throw(
			_(
				"{0} : le compte {1} ({2}, {3}) ne convient pas à un frais d'importation : choisissez un compte de charges."
			).format(
				where,
				frappe.bold(account_name),
				_(account.root_type or "-"),
				account.account_type or "-",
			),
			title=_("Compte non autorisé"),
		)


def _check_cost_line(row) -> None:
	"""A cost line is a service on an expense account, booked at once (the voucher spreads it)."""
	item = (
		frappe.get_cached_value("Item", row.item_code, ["is_stock_item", "is_fixed_asset"], as_dict=True)
		if row.get("item_code")
		else None
	)
	if item and (item.is_stock_item or item.is_fixed_asset):
		frappe.throw(
			_(
				"Ligne {0} : une ligne de frais d'importation doit porter un article de service, pas un article stocké ni une immobilisation."
			).format(row.idx),
			title=_("Article de service requis"),
		)
	_check_expense_account(row.get("expense_account"), _("Ligne {0}").format(row.idx))
	if row.get("enable_deferred_expense"):
		frappe.throw(
			_("Ligne {0} : une ligne de frais d'importation ne peut pas être une charge différée.").format(
				row.idx
			),
			title=_("Charge différée"),
		)


def invoice_before_cancel(doc, method=None) -> None:
	"""A credit note a submitted voucher covers stays: its amount is already off the stock."""
	if not doc.get("is_return") or not doc.get("dossier_importation"):
		return
	if not any(row.get("type_frais_importation") for row in doc.get("items") or []):
		return
	voucher = _covered_vouchers(doc.dossier_importation, "avoirs_frais").get(doc.name)
	if voucher:
		frappe.throw(
			_("Cet avoir est pris en compte par le bon de coût d'achat {0} : annulez d'abord ce bon.").format(
				frappe.bold(voucher)
			),
			title=_("Avoir pris en compte"),
		)


def invoice_before_update_after_submit(doc, method=None) -> None:
	"""A validated cost invoice stays on its Dossier and each cost line on its expense account.

	Its amounts are in that Dossier's vouchers, which credit each cost on its own account. ERPNext
	lets the expense account of a submitted line change and reposts the invoice: the cost would move
	to another account while the voucher's credit and the stock stay put. Invoices and credit notes
	alike.
	"""
	if not any(row.get("type_frais_importation") for row in doc.get("items") or []):
		return
	before = doc.get_doc_before_save() or frappe.get_doc("Purchase Invoice", doc.name)
	if (before.get("dossier_importation") or None) != (doc.get("dossier_importation") or None):
		frappe.throw(
			_(
				"Le dossier d'une facture de frais validée ne peut pas être changé : annulez-la et modifiez-la."
			),
			title=_("Dossier verrouillé"),
		)
	accounts = {row.name: row.expense_account for row in before.get("items") or []}
	for row in doc.get("items") or []:
		if row.get("type_frais_importation") and row.expense_account != accounts.get(row.name):
			frappe.throw(
				_(
					"Ligne {0} : le compte de charges d'une ligne de frais validée ne peut pas être changé : annulez la facture et modifiez-la."
				).format(row.idx),
				title=_("Compte verrouillé"),
			)


def invoice_on_submit(doc, method=None) -> None:
	if doc.get("dossier_importation") and any(r.get("type_frais_importation") for r in doc.items):
		refresh_costs(doc.dossier_importation)


def invoice_on_cancel(doc, method=None) -> None:
	if doc.get("dossier_importation") and any(r.get("type_frais_importation") for r in doc.items):
		refresh_costs(doc.dossier_importation, ignore_document=doc.name)


def _charge_type_row(doc, type_frais: str):
	"""The Dossier's cost line of a cost type, or a clear French error."""
	for row in doc.frais:
		if row.type_frais == type_frais:
			return row
	frappe.throw(
		_(
			"Le dossier {0} n'a pas de ligne de frais pour le type {1} : ajoutez-la dans l'onglet Coûts, enregistrez, puis finalisez à nouveau."
		).format(frappe.bold(doc.name), frappe.bold(type_frais)),
		title=_("Ligne de frais manquante"),
	)


def costed_items(codes) -> set[str]:
	"""The items that take costs: stock items only, no fixed asset (one rule for all callers)."""
	return {
		code
		for code in set(codes)
		if code
		and frappe.get_cached_value("Item", code, "is_stock_item")
		and not frappe.get_cached_value("Item", code, "is_fixed_asset")
	}


def stock_reception_lines(doc) -> list:
	"""The received lines that take costs (`costed_items`)."""
	stock_items = costed_items(row.item_code for row in doc.receptions)
	return [row for row in doc.receptions if row.item_code in stock_items]


def _stock_reception_rows(doc) -> list[dict]:
	"""The received rows that take costs: stock items only, no fixed asset."""
	rows = [
		{
			"key": row.purchase_receipt_item,
			"valeur": flt(row.base_net_amount),
			"quantite": flt(row.stock_qty),
			"poids": flt(row.poids_kg),
			"volume": flt(row.volume_m3),
		}
		for row in stock_reception_lines(doc)
	]
	if not rows:
		frappe.throw(_("Aucun article stocké reçu : rien à valoriser."))
	return rows


def _group_entries(entries: list, precision: int) -> frappe._dict:
	"""Entries rounded once, then grouped by cost type, by (type, account) and by invoice; cash entries listed."""
	grouped = frappe._dict(by_type={}, by_charge={}, by_invoice={}, credit_notes=[], cash_entries=[])
	for entry in entries:
		amount = flt(entry.base_net_amount, precision)
		grouped.by_type[entry.type_frais] = grouped.by_type.get(entry.type_frais, 0) + amount
		charge = (entry.type_frais, entry.expense_account)
		grouped.by_charge[charge] = grouped.by_charge.get(charge, 0) + amount
		if entry.kind == "cash":
			grouped.cash_entries.append(entry.document)
		elif entry.is_return:
			if entry.document not in grouped.credit_notes:
				grouped.credit_notes.append(entry.document)
		else:
			grouped.by_invoice[entry.document] = grouped.by_invoice.get(entry.document, 0) + amount
	return grouped


def _split_by_type(doc, by_type: dict[str, float], rows: list[dict], precision: int) -> dict[str, float]:
	"""Each cost type spread over the received rows by its own method."""
	per_item: dict[str, float] = {row["key"]: 0.0 for row in rows}
	for type_frais, amount in by_type.items():
		amount = flt(amount, precision)
		if not amount:
			continue
		cost_line = _charge_type_row(doc, type_frais)
		repartition = None
		if cost_line.repartition:
			repartition = {key: flt(value) for key, value in json.loads(cost_line.repartition).items()}
		try:
			shares = split.split_amount(rows, amount, cost_line.methode, precision, repartition)
		except split.SplitError as error:
			# The engine has no frappe: its message is translated here, then filled.
			reason = _(error.message).format(*(_(str(value)) for value in error.values))
			frappe.throw(
				_("Répartition impossible pour le frais {0} : {1}").format(frappe.bold(type_frais), reason),
				title=_("Répartition impossible"),
			)
		for key, share in shares.items():
			per_item[key] += share
	return {key: flt(amount, precision) for key, amount in per_item.items()}


def _voucher_plan(doc) -> frappe._dict:
	"""What the voucher of this Dossier must contain, from its cost invoices and cash entries not covered yet.

	Returns `item_charges` (receipt item -> applicable charges), `charges` ((description, expense
	account, amount) rows), `invoices` (invoice -> amount), `credit_notes` and `cash_entries` (names). Pure read: it
	never counts a draft voucher, because only submitted vouchers claim an invoice or cover a credit
	note.
	"""
	precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
	entries = _cost_lines(doc.name)
	for entry in entries:
		if entry.kind == "invoice" and not entry.posted and not entry.is_return and flt(entry.claimed) > 0:
			frappe.throw(
				_(
					"La facture {0} est déjà partiellement prise en compte par un autre bon de coût d'achat : finalisez-la à la main ou annulez ce bon."
				).format(frappe.bold(entry.document)),
				title=_("Facture partiellement prise en compte"),
			)
	unclaimed = [entry for entry in entries if not entry.posted]
	if not unclaimed:
		frappe.throw(
			_("Aucune facture de frais ou frais en espèces à comptabiliser : tout est déjà pris en compte.")
		)
	rows = _stock_reception_rows(doc)
	grouped = _group_entries(unclaimed, precision)
	items = _split_by_type(doc, grouped.by_type, rows, precision)
	charges = [
		(type_frais, account, flt(amount, precision))
		for (type_frais, account), amount in grouped.by_charge.items()
		if flt(amount, precision)
	]
	charges = _merge_negative_charges(charges, precision)
	_check_postable(items, charges, precision)
	return frappe._dict(
		item_charges=items,
		charges=charges,
		invoices={name: flt(amount, precision) for name, amount in grouped.by_invoice.items()},
		credit_notes=grouped.credit_notes,
		cash_entries=sorted(grouped.cash_entries),
	)


def _merge_negative_charges(charges: list[tuple], precision: int) -> list[tuple]:
	"""A negative total on one account becomes one charge row, which ERPNext posts correctly."""
	total = flt(sum(amount for _type, _account, amount in charges), precision)
	if total >= 0 or len(charges) < 2 or len({account for _type, account, _amount in charges}) != 1:
		return charges
	description = ", ".join(sorted({type_frais for type_frais, _account, _amount in charges}))
	return [(description, charges[0][1], total)]


def _check_postable(items: dict[str, float], charges: list[tuple], precision: int) -> None:
	"""Refuse what ERPNext would post wrongly.

	With a total above zero it books each charge row for its share of the items' charges, rows of
	either sign. With a total of zero or below it falls back to booking every item's whole charge
	against every charge row (stock_controller.get_item_account_wise_lcv_entries), which is only
	right for a single row. So: no zero total, and a negative total only with one charge row (the
	plan has merged the rows of a single account already).
	"""
	total = flt(sum(amount for _type, _account, amount in charges), precision)
	if not charges or not total:
		frappe.throw(
			_("Les frais et les avoirs à comptabiliser s'annulent exactement : comptabilisez-les à la main."),
			title=_("Rien à comptabiliser"),
		)
	if total < 0:
		if len(charges) > 1:
			frappe.throw(
				_(
					"Le bon serait négatif avec plusieurs comptes de charges, ce que le stock ne comptabilise pas correctement : comptabilisez ces avoirs avec une nouvelle facture de frais ou un frais en espèces, ou à la main."
				),
				title=_("Bon négatif impossible"),
			)
		if any(flt(amount, precision) > 0 for amount in items.values()):
			frappe.throw(
				_(
					"Le bon serait négatif mais un article recevrait une part positive, que le stock refuse : comptabilisez ces frais et ces avoirs à la main."
				),
				title=_("Part positive impossible"),
			)
	elif any(flt(amount, precision) < 0 for amount in items.values()):
		frappe.throw(
			_(
				"Un avoir de frais donnerait une part négative à un article alors que le bon est positif : comptabilisez-le à la main."
			),
			title=_("Avoir impossible"),
		)
	# an item cannot give back more landed cost than it has been charged
	already = dict(
		frappe.get_all(
			"Purchase Receipt Item",
			filters={"name": ("in", list(items))},
			fields=["name", "landed_cost_voucher_amount"],
			as_list=True,
		)
	)
	if any(flt(already.get(key)) + amount < 0 for key, amount in items.items()):
		frappe.throw(
			_(
				"Les avoirs de frais dépassent les frais à comptabiliser : le bon serait négatif. Comptabilisez-les avec une nouvelle facture de frais ou un frais en espèces, ou à la main."
			),
			title=_("Avoir trop élevé"),
		)


def _check_dossier_open(dossier: str) -> None:
	"""A closed Dossier accepts no voucher change."""
	if frappe.db.get_value("Dossier Importation", dossier, "status") == rules.STATUS_CLOSED:
		frappe.throw(
			_("Le dossier {0} est clôturé.").format(frappe.bold(dossier)), title=_("Dossier clôturé")
		)


def create_voucher(dossier: str) -> str:
	"""A draft Landed Cost Voucher for the cost invoices not claimed yet, split on the received items.

	The Dossier row is locked for the transaction (as in `voucher_validate`): two vouchers made or
	submitted at the same moment cannot both take the same cost.

	The user needs write on the Dossier (checked before the lock) and `access.require_finalise`;
	the draft is written by the server, and submitting it needs the user's own Landed Cost Voucher
	rights.
	"""
	# Rights first, before the row lock. A user without write on Dossier Importation is refused
	# before any name is looked up, so learns nothing. A user with write but limited by a User
	# Permission can still tell a missing name (not found) from one out of reach (not permitted).
	frappe.has_permission("Dossier Importation", "write", throw=True)
	frappe.has_permission("Dossier Importation", "write", dossier, throw=True)
	doc = frappe.get_doc("Dossier Importation", dossier, for_update=True)
	access.require_finalise()
	_check_dossier_open(doc.name)
	if frappe.db.exists("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 0}):
		frappe.throw(_("Un brouillon de bon de coût d'achat existe déjà pour ce dossier."))
	if (
		not doc.articles
		or not doc.receptions
		or any(flt(row.received_qty, 6) < flt(row.qty, 6) for row in doc.articles)
	):
		frappe.throw(_("Toutes les lignes doivent être reçues avant de finaliser les coûts."))
	plan = _voucher_plan(doc)

	currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	voucher = frappe.new_doc("Landed Cost Voucher")
	voucher.company = doc.company
	voucher.posting_date = frappe.utils.nowdate()
	voucher.dossier_importation = doc.name
	voucher.distribute_charges_based_on = "Distribute Manually"
	voucher.avoirs_frais = json.dumps(sorted(plan.credit_notes)) if plan.credit_notes else ""
	voucher.entrees_especes = json.dumps(plan.cash_entries) if plan.cash_entries else ""
	cost_centers = dict(
		frappe.get_all(
			"Purchase Receipt Item",
			filters={"name": ("in", list(plan.item_charges))},
			fields=["name", "cost_center"],
			as_list=True,
		)
	)
	rows = [row for row in doc.receptions if row.purchase_receipt_item in plan.item_charges]
	rate_precision = frappe.get_precision("Landed Cost Item", "rate")
	for receipt in sorted({row.purchase_receipt for row in rows}):
		voucher.append(
			"purchase_receipts",
			{"receipt_document_type": "Purchase Receipt", "receipt_document": receipt},
		)
	for row in rows:
		voucher.append(
			"items",
			{
				"item_code": row.item_code,
				"qty": row.qty,
				"rate": flt(flt(row.base_net_amount) / flt(row.qty), rate_precision) if flt(row.qty) else 0,
				"amount": row.base_net_amount,
				"receipt_document_type": "Purchase Receipt",
				"receipt_document": row.purchase_receipt,
				"purchase_receipt_item": row.purchase_receipt_item,
				"cost_center": cost_centers.get(row.purchase_receipt_item),
				"applicable_charges": plan.item_charges[row.purchase_receipt_item],
			},
		)
	for type_frais, account, amount in plan.charges:
		voucher.append(
			"taxes",
			{
				"description": type_frais,
				"expense_account": account,
				"account_currency": currency,
				"exchange_rate": 1,
				"amount": amount,
				"base_amount": amount,
			},
		)
	for invoice, amount in plan.invoices.items():
		voucher.append("vendor_invoices", {"vendor_invoice": invoice, "amount": amount})
	# access.require_finalise() is the gate: ERPNext gives Landed Cost Voucher to Stock Manager only
	voucher.insert(ignore_permissions=True)
	return voucher.name


def voucher_validate(doc, method=None) -> None:
	"""A voucher made by a Dossier is the plan of that Dossier, nothing else, at save and at submit.

	The Dossier row is locked first, so two vouchers submitted at the same moment cannot both cover
	the same invoice, cash entry or credit note: the second one sees the first and no longer matches
	the plan. Every charge row is in company currency (exchange rate 1, base amount = amount), as
	`create_voucher` makes it.
	"""
	if not doc.get("dossier_importation") or doc.docstatus > 1:
		return
	dossier = frappe.get_doc("Dossier Importation", doc.dossier_importation, for_update=True)
	_check_dossier_open(dossier.name)
	plan = _voucher_plan(dossier)
	precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
	tax_precision = frappe.get_precision("Landed Cost Taxes and Charges", "base_amount")
	in_company_currency = all(
		flt(row.exchange_rate) in (0, 1)
		and flt(row.base_amount, tax_precision) == flt(row.amount, tax_precision)
		for row in doc.taxes
	)
	items: dict[str, float] = {}
	for row in doc.items:
		items[row.purchase_receipt_item] = flt(
			items.get(row.purchase_receipt_item, 0) + flt(row.applicable_charges), precision
		)
	charges = sorted((row.description, row.expense_account, flt(row.amount, precision)) for row in doc.taxes)
	invoices: dict[str, float] = {}
	for row in doc.vendor_invoices:
		invoices[row.vendor_invoice] = flt(invoices.get(row.vendor_invoice, 0) + flt(row.amount), precision)
	credit_notes = sorted(_parse_names(doc.get("avoirs_frais"), doc.name, _("Avoirs de frais")))
	cash_entries = sorted(_parse_names(doc.get("entrees_especes"), doc.name, _("Frais en espèces")))
	if (
		not in_company_currency
		or items != plan.item_charges
		or charges != sorted(plan.charges)
		or invoices != plan.invoices
		or credit_notes != sorted(plan.credit_notes)
		or cash_entries != plan.cash_entries
	):
		frappe.throw(
			_(
				"Ce bon a été créé par le dossier {0} et ne peut pas être modifié : supprimez-le et cliquez à nouveau sur Finaliser les coûts."
			).format(frappe.bold(doc.dossier_importation)),
			title=_("Bon non modifiable"),
		)


def voucher_before_cancel(doc, method=None) -> None:
	"""Vouchers of a Dossier are cancelled newest first: each one values the stock on top of the last."""
	if not doc.get("dossier_importation"):
		return
	_check_dossier_open(doc.dossier_importation)
	later = frappe.db.get_value(
		"Landed Cost Voucher",
		{
			"dossier_importation": doc.dossier_importation,
			"docstatus": 1,
			"creation": (">", doc.creation),
			"name": ("!=", doc.name),
		},
		"name",
		order_by="creation",
	)
	if later:
		frappe.throw(
			_("Annulez d'abord le bon {0}, plus récent, du même dossier.").format(frappe.bold(later)),
			title=_("Ordre d'annulation"),
		)


def _dossiers_of_voucher(doc) -> list[str]:
	"""The Dossiers whose figures a voucher changes: its own, or those of the receipt rows it lists.

	A voucher made outside the Dossier flow (no `dossier_importation`) on a receipt row of a Dossier
	changes that row's valuation too. One query by primary keys finds them; a voucher on no Dossier
	receipt finds none.
	"""
	if doc.get("dossier_importation"):
		return [doc.dossier_importation]
	rows = list(
		{row.purchase_receipt_item for row in doc.get("items") or [] if row.get("purchase_receipt_item")}
	)
	if not rows:
		return []
	item = frappe.qb.DocType("Purchase Receipt Item")
	receipt = frappe.qb.DocType("Purchase Receipt")
	return sorted(
		set(
			frappe.qb.from_(item)
			.join(receipt)
			.on(item.parent == receipt.name)
			.select(receipt.dossier_importation)
			.distinct()
			.where(
				item.name.isin(rows)
				& receipt.dossier_importation.isnotnull()
				& (receipt.dossier_importation != "")
			)
			.run(pluck=True)
		)
	)


def _refresh_after_voucher(doc) -> None:
	"""Any submitted or cancelled voucher refreshes the Dossiers whose rows it values.

	The charges of a voucher made outside the Dossier are in the rows' valuation (the actual cost),
	but such a voucher is not one of the Dossier's: a row is covered only by the Dossier's own
	vouchers (`pricing._received_rows`).
	"""
	for dossier in _dossiers_of_voucher(doc):
		refresh_costs(dossier)


def voucher_on_submit(doc, method=None) -> None:
	_refresh_after_voucher(doc)


def voucher_on_cancel(doc, method=None) -> None:
	_refresh_after_voucher(doc)


def _default_cash_expense_account(company: str) -> str | None:
	"""The first enabled leaf "Expenses Included In Valuation" account by name, else the company's default."""
	return frappe.db.get_value(
		"Account",
		{
			"company": company,
			"account_type": "Expenses Included In Valuation",
			"is_group": 0,
			"disabled": 0,
		},
		"name",
		order_by="name asc",
	) or frappe.get_cached_value("Company", company, "default_expense_account")


def _check_receipt(justificatif: str | None) -> None:
	"""The receipt is the file_url of an uploaded File, never an outside link."""
	if not justificatif:
		frappe.throw(_("Joignez un justificatif : un reçu ou un bon de caisse signé."))
	if justificatif.lower().startswith(("http://", "https://")) or not frappe.db.exists(
		"File", {"file_url": justificatif, "is_folder": 0}
	):
		frappe.throw(
			_(
				"Le justificatif {0} n'est pas un fichier téléversé : joignez un reçu ou un bon de caisse signé."
			).format(frappe.bold(justificatif)),
			title=_("Justificatif introuvable"),
		)


def _check_cash_type(type_frais: str) -> None:
	if not frappe.db.get_value("Type Frais Importation", type_frais, "autorise_especes"):
		frappe.throw(
			_("Le type de frais {0} ne peut pas être payé en espèces : il demande une facture.").format(
				frappe.bold(type_frais)
			),
			title=_("Type de frais non autorisé en espèces"),
		)


def create_cash_cost(
	dossier: str,
	type_frais: str,
	amount: float,
	description: str,
	justificatif: str,
	posting_date: str | None = None,
	expense_account: str | None = None,
) -> str:
	"""Record a real cost paid in cash, with no invoice, as a submitted Cash Entry of the Dossier.

	The Journal Entry is made with the user's own permissions: none is bypassed here.
	"""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	_check_dossier_open(doc.name)
	amount = flt(amount, frappe.get_precision("Journal Entry Account", "debit_in_account_currency"))
	if amount <= 0:
		frappe.throw(_("Le montant du frais doit être supérieur à zéro."))
	if not (description or "").strip():
		frappe.throw(_("Une description est nécessaire : qui a été payé, et pour quoi."))
	_check_receipt(justificatif)
	_check_cash_type(type_frais)
	cash = frappe.get_cached_value("Company", doc.company, "default_cash_account")
	expense = expense_account or _default_cash_expense_account(doc.company)
	if not cash or not expense:
		frappe.throw(_("La société doit avoir un compte de caisse et un compte de charges par défaut."))
	_check_expense_account(expense, _("Frais en espèces"))
	cost_center = frappe.get_cached_value("Company", doc.company, "cost_center")
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Cash Entry",
			"company": doc.company,
			"posting_date": posting_date or frappe.utils.nowdate(),
			"user_remark": description.strip(),
			"dossier_importation": dossier,
			"type_frais_importation": type_frais,
			"justificatif": justificatif,
			"accounts": [
				{"account": expense, "debit_in_account_currency": amount, "cost_center": cost_center},
				{"account": cash, "credit_in_account_currency": amount, "cost_center": cost_center},
			],
		}
	)
	entry.insert()
	entry.submit()
	return entry.name


def cash_entry_validate(doc, method=None) -> None:
	"""A Journal Entry with a cost type is a cash cost of a Dossier: it must follow the rules.

	Checked when it is saved or submitted. An entry already submitted is not checked again (its
	Dossier may be closed, its cost type switched off or its receipt deleted since); its cost
	fields stay locked by `allow_on_submit = 0`.
	"""
	if doc.docstatus == 1 and doc.get("_action") != "submit":
		return
	reversed_entry = doc.get("reversal_of")
	if reversed_entry and frappe.db.get_value("Journal Entry", reversed_entry, "type_frais_importation"):
		# ERPNext's reverse button copies no custom field: the cost would stay in the stock
		frappe.throw(
			_(
				"Un frais en espèces ne se contre-passe pas : annulez-le (après avoir annulé le bon de coût d'achat qui le couvre, s'il y en a un)."
			),
			title=_("Contre-passation impossible"),
		)
	if not doc.get("type_frais_importation"):
		if doc.get("dossier_importation"):
			frappe.throw(
				_("Une écriture liée à un dossier d'importation doit porter un type de frais."),
				title=_("Type de frais manquant"),
			)
		return
	if doc.voucher_type != "Cash Entry":
		frappe.throw(
			_("Un frais en espèces est une écriture de type Écriture de caisse."),
			title=_("Type d'écriture"),
		)
	if not doc.get("dossier_importation"):
		frappe.throw(_("Un frais en espèces demande un dossier d'importation."), title=_("Dossier manquant"))
	company = frappe.db.get_value("Dossier Importation", doc.dossier_importation, "company")
	if company is None:
		frappe.throw(
			_("Le dossier d'importation {0} n'existe pas.").format(frappe.bold(doc.dossier_importation)),
			title=_("Dossier introuvable"),
		)
	if company != doc.company:
		frappe.throw(_("Le dossier appartient à une autre société."), title=_("Société différente"))
	_check_dossier_open(doc.dossier_importation)
	_check_cash_type(doc.type_frais_importation)
	_check_receipt(doc.get("justificatif"))
	if not (doc.get("user_remark") or "").strip():
		frappe.throw(_("Une description est nécessaire : qui a été payé, et pour quoi."))
	_check_cash_currency_and_date(doc)
	_check_cash_rows(doc)


def _check_cash_currency_and_date(doc) -> None:
	currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	wrong_currency = doc.get("multi_currency") or any(
		(account_currency := frappe.get_cached_value("Account", row.account, "account_currency"))
		and account_currency != currency
		for row in doc.accounts
	)
	if wrong_currency:
		frappe.throw(
			_("Un frais en espèces est en devise de la société ({0}) uniquement.").format(currency),
			title=_("Devise non autorisée"),
		)
	if frappe.utils.getdate(doc.posting_date) > frappe.utils.getdate():
		frappe.throw(
			_("La date d'un frais en espèces ne peut pas être dans le futur."), title=_("Date invalide")
		)


def _check_cash_rows(doc) -> None:
	"""One expense debit, cash or bank credits, no negative amount (ERPNext flips those to the other side)."""
	for row in doc.accounts:
		amounts = [
			flt(row.get(field))
			for field in ("debit", "credit", "debit_in_account_currency", "credit_in_account_currency")
		]
		if any(amount < 0 for amount in amounts):
			frappe.throw(
				_("Ligne {0} : un frais en espèces n'accepte pas de montant négatif.").format(row.idx),
				title=_("Montant négatif"),
			)
		if (flt(row.debit) > 0) == (flt(row.credit) > 0):
			frappe.throw(
				_("Ligne {0} : une ligne a un montant au débit ou au crédit, pas les deux ni aucun.").format(
					row.idx
				),
				title=_("Ligne invalide"),
			)
	debits = [row for row in doc.accounts if flt(row.debit) > 0]
	if len(debits) != 1:
		frappe.throw(_("Un frais en espèces a une seule ligne au débit : le compte de charge."))
	_check_expense_account(debits[0].account, _("Ligne {0}").format(debits[0].idx))
	for row in doc.accounts:
		if flt(row.credit) > 0 and frappe.get_cached_value("Account", row.account, "account_type") not in (
			"Cash",
			"Bank",
		):
			frappe.throw(
				_("Ligne {0} : le compte {1} n'est pas un compte de caisse ou de banque.").format(
					row.idx, frappe.bold(row.account)
				),
				title=_("Compte de caisse requis"),
			)


def cash_entry_before_cancel(doc, method=None) -> None:
	"""A cash entry a submitted voucher covers stays: its amount is already in the stock value."""
	if not (doc.get("dossier_importation") and doc.get("type_frais_importation")):
		return
	voucher = _covered_vouchers(doc.dossier_importation, "entrees_especes").get(doc.name)
	if voucher:
		frappe.throw(
			_(
				"Ce frais en espèces est pris en compte par le bon de coût d'achat {0} : annulez d'abord ce bon."
			).format(frappe.bold(voucher)),
			title=_("Frais pris en compte"),
		)


def cash_entry_on_submit(doc, method=None) -> None:
	if doc.get("dossier_importation") and doc.get("type_frais_importation"):
		refresh_costs(doc.dossier_importation)


def cash_entry_on_cancel(doc, method=None) -> None:
	if doc.get("dossier_importation") and doc.get("type_frais_importation"):
		refresh_costs(doc.dossier_importation, ignore_document=doc.name)
