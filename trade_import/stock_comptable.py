import frappe
from erpnext.stock.utils import get_combine_datetime
from frappe import _
from frappe.query_builder import Order
from frappe.utils import cint, flt, nowdate, nowtime

SETTINGS_DOCTYPE = "Trade Import Settings"
ENTRY_DOCTYPE = "Stock Comptable Entry"
BIN_DOCTYPE = "Stock Comptable Bin"
# A named tuple, not `except A, B:`: ruff's formatter drops the parentheses for Python 3.14, and
# the pre-commit syntax hook runs on an older Python that cannot parse that form.
_BIN_INSERT_RACE_ERRORS = (frappe.DuplicateEntryError, frappe.exceptions.UniqueValidationError)


def _get_settings():
	return frappe.get_cached_doc(SETTINGS_DOCTYPE)


def is_stock_comptable_enabled() -> bool:
	"""Return True when the parallel Stock Comptable ledger is enabled."""
	return bool(cint(frappe.db.get_single_value(SETTINGS_DOCTYPE, "enable_stock_comptable")))


def is_delivery_note_required() -> bool:
	"""Return True when a submitted Delivery Note (BL) is mandatory before invoicing."""
	return bool(cint(frappe.db.get_single_value(SETTINGS_DOCTYPE, "require_delivery_note_before_invoice")))


def get_stock_comptable_qty(item_code: str, warehouse: str) -> float:
	"""Return the current Stock Comptable balance for one item and warehouse."""
	qty = frappe.db.get_value(
		BIN_DOCTYPE,
		{"item_code": item_code, "warehouse": warehouse},
		"actual_qty",
	)
	return flt(qty, _qty_precision())


def ledger_has_entries() -> bool:
	"""Return True when the Stock Comptable ledger already holds at least one entry (cheap check)."""
	return bool(frappe.get_all(ENTRY_DOCTYPE, pluck="name", limit=1))


def _qty_precision() -> int:
	return (
		cint(frappe.get_precision(ENTRY_DOCTYPE, "actual_qty"))
		or cint(frappe.db.get_default("float_precision"))
		or 3
	)


def _is_stock_item(item_code: str | None) -> bool:
	if not item_code:
		return False
	return bool(cint(frappe.get_cached_value("Item", item_code, "is_stock_item")))


def _allow_ignore_linked_entries(doc) -> None:
	ignored = tuple(doc.get("ignore_linked_doctypes") or ())
	if ENTRY_DOCTYPE not in ignored:
		doc.ignore_linked_doctypes = (*ignored, ENTRY_DOCTYPE)


def _get_or_create_bin(
	item_code: str, warehouse: str, company: str, stock_uom: str | None
) -> tuple[str, float]:
	"""Lock and return (bin_name, current_qty) for (item_code, warehouse).

	The Bin has a unique key on (item_code, warehouse). A row is locked only once it exists:
	a locking read on a missing row takes a gap lock, and two postings creating the first bin of
	a pair could then deadlock. When two postings do insert at the same moment, the loser is
	rejected by the key and reads the winner's bin.
	"""
	precision = _qty_precision()
	filters = {"item_code": item_code, "warehouse": warehouse}

	def read(lock: bool):
		return frappe.db.get_value(
			BIN_DOCTYPE, filters, ["name", "actual_qty"], as_dict=True, for_update=lock
		)

	existing = read(False) and read(True)
	if existing:
		return existing.name, flt(existing.actual_qty, precision)

	bin_doc = frappe.get_doc(
		{
			"doctype": BIN_DOCTYPE,
			"item_code": item_code,
			"warehouse": warehouse,
			"company": company,
			"stock_uom": stock_uom or frappe.get_cached_value("Item", item_code, "stock_uom"),
			"actual_qty": 0.0,
		}
	)
	try:
		bin_doc.insert(ignore_permissions=True)
	except _BIN_INSERT_RACE_ERRORS:
		# DuplicateEntryError is a name clash; UniqueValidationError is the (item, warehouse) key.
		# Frappe queued a "must be unique" popup before raising: the loser recovers, so drop it.
		frappe.clear_messages()
		existing = read(True)
		if not existing:
			raise
		return existing.name, flt(existing.actual_qty, precision)
	return bin_doc.name, 0.0


def _group_by_pair(rows: list) -> dict:
	"""Group rows by (item_code, warehouse), keeping each pair's rows in their original order."""
	groups: dict[tuple[str, str], list] = {}
	for row in rows:
		groups.setdefault((row["item_code"], row["warehouse"]), []).append(row)
	return groups


def _post_movements(movements: list[dict], voucher) -> None:
	"""Apply signed Stock Comptable movements atomically for a submitted voucher.

	Bins are locked in sorted (item, warehouse) order, so two vouchers that touch the same
	bins in a different row order cannot deadlock. The negative check looks at the net movement
	of each pair, so a voucher that consumes and produces the same item in one warehouse is not
	refused for its intermediate balance.
	"""
	if not movements:
		return

	precision = _qty_precision()
	allow_negative = bool(cint(_get_settings().allow_negative_stock_comptable))
	posting_date = voucher.get("posting_date") or nowdate()
	posting_time = voucher.get("posting_time") or nowtime()
	posting_datetime = get_combine_datetime(posting_date, posting_time)

	moves = []
	for move in movements:
		qty = flt(move["actual_qty"], precision)
		if qty:
			moves.append({**move, "actual_qty": qty})
	groups = _group_by_pair(moves)

	prev_flag = frappe.flags.in_stock_comptable_posting
	frappe.flags.in_stock_comptable_posting = True
	try:
		for item_code, warehouse in sorted(groups):
			pair_moves = groups[(item_code, warehouse)]
			stock_uom = pair_moves[0].get("stock_uom") or frappe.get_cached_value(
				"Item", item_code, "stock_uom"
			)
			bin_name, current_qty = _get_or_create_bin(item_code, warehouse, voucher.company, stock_uom)

			net = flt(sum(move["actual_qty"] for move in pair_moves), precision)
			if flt(current_qty + net, precision) < 0 and not allow_negative:
				frappe.throw(
					_(
						"Stock comptable insuffisant pour l'article {0} dans l'entrepôt {1} : "
						"disponible {2}, mouvement {3}."
					).format(item_code, warehouse, current_qty, net)
				)

			running_qty = current_qty
			for move in pair_moves:
				running_qty = flt(running_qty + move["actual_qty"], precision)
				frappe.get_doc(
					{
						"doctype": ENTRY_DOCTYPE,
						"item_code": item_code,
						"warehouse": warehouse,
						"company": voucher.company,
						"stock_uom": move.get("stock_uom") or stock_uom,
						"posting_date": posting_date,
						"posting_time": posting_time,
						"posting_datetime": posting_datetime,
						"voucher_type": voucher.doctype,
						"voucher_no": voucher.name,
						"voucher_detail_no": move.get("voucher_detail_no"),
						"delivery_note": move.get("delivery_note"),
						"actual_qty": move["actual_qty"],
						"qty_after_transaction": running_qty,
						"is_cancelled": 0,
					}
				).insert(ignore_permissions=True)

			frappe.db.set_value(BIN_DOCTYPE, bin_name, "actual_qty", running_qty, update_modified=True)
	finally:
		frappe.flags.in_stock_comptable_posting = prev_flag


def _reverse_voucher_entries(voucher) -> None:
	"""Mark voucher entries cancelled and reverse their Stock Comptable Bin impact.

	Same rules as posting: sorted lock order, and the negative check on the net reversal of
	each (item, warehouse) pair.
	"""
	_allow_ignore_linked_entries(voucher)
	entries = frappe.get_all(
		ENTRY_DOCTYPE,
		filters={
			"voucher_type": voucher.doctype,
			"voucher_no": voucher.name,
			"is_cancelled": 0,
		},
		fields=["name", "item_code", "warehouse", "actual_qty", "stock_uom"],
		order_by="creation asc",
	)
	if not entries:
		return

	precision = _qty_precision()
	allow_negative = bool(cint(_get_settings().allow_negative_stock_comptable))
	groups = _group_by_pair(entries)

	prev_flag = frappe.flags.in_stock_comptable_posting
	frappe.flags.in_stock_comptable_posting = True
	try:
		for item_code, warehouse in sorted(groups):
			pair_entries = groups[(item_code, warehouse)]
			bin_name, current_qty = _get_or_create_bin(
				item_code, warehouse, voucher.company, pair_entries[0].stock_uom
			)
			net = flt(sum(flt(entry.actual_qty, precision) for entry in pair_entries), precision)
			reversed_qty = flt(current_qty - net, precision)
			if reversed_qty < 0 and not allow_negative:
				frappe.throw(
					_(
						"Impossible d'annuler {0} : le stock comptable de {1} dans {2} deviendrait négatif ({3})."
					).format(voucher.name, item_code, warehouse, reversed_qty)
				)

			frappe.db.set_value(BIN_DOCTYPE, bin_name, "actual_qty", reversed_qty, update_modified=True)
			for entry in pair_entries:
				frappe.db.set_value(ENTRY_DOCTYPE, entry.name, "is_cancelled", 1, update_modified=True)
	finally:
		frappe.flags.in_stock_comptable_posting = prev_flag


def validate_sales_invoice(doc, method=None) -> None:
	"""Enforce BL (Delivery Note) before Sales Invoice when configured (D-05).

	On submit, also refuse a stock row that has no warehouse: the Stock Comptable could not be
	reduced and would drift from the real stock without a trace. Drafts can still be saved
	while the user is filling the rows in.
	"""
	if is_stock_comptable_enabled() and not cint(doc.is_debit_note) and doc.get("_action") == "submit":
		_sales_invoice_movements(doc)

	if not is_delivery_note_required():
		return
	if cint(doc.is_debit_note):
		return
	# Goods leave through a delivery note and come back through its return: an invoice or a credit
	# note that updated the stock as well would move them twice. A credit note for an invoice that
	# moved the stock itself (made before the rule, or a POS invoice) brings it back the same way,
	# as ERPNext requires.
	if cint(doc.update_stock) and not _returns_stock_of_its_invoice(doc):
		frappe.throw(
			_(
				"La mise à jour du stock sur une facture ou un avoir est interdite lorsque le bon de "
				"livraison est obligatoire : les marchandises sortent par un bon de livraison et "
				"reviennent par son retour. Décochez « Mettre à jour le stock »."
			)
		)
	if cint(doc.is_return):
		_validate_credit_note_from_returned_goods(doc)
		return

	for row in doc.get("items") or []:
		if not _is_stock_item(row.item_code):
			continue
		if not row.delivery_note:
			frappe.throw(
				_(
					"Ligne {0} : un bon de livraison validé est obligatoire pour facturer l'article {1}."
				).format(row.idx, row.item_code)
			)
		dn_status = frappe.db.get_value("Delivery Note", row.delivery_note, "docstatus")
		if cint(dn_status) != 1:
			frappe.throw(
				_("Ligne {0} : le bon de livraison {1} doit être validé.").format(row.idx, row.delivery_note)
			)


def _validate_credit_note_from_returned_goods(doc) -> None:
	"""Goods come back through a delivery note return, then the credit note is made from the
	invoice (« Return / Credit Note »): it names the invoice it corrects (printed on the avoir), and
	ERPNext holds its quantities and prices to what was invoiced. A stock article is credited only
	for the quantity of its delivery note line that a submitted return brought back, so the Stock
	Comptable never goes up for goods the real stock did not get back. A credit note made by hand
	or from the delivery note return names no invoice: refused. A discount, or goods the client
	keeps, is credited on a non-stock article.

	A credit note for an invoice that moved the stock itself brings the goods back the same way
	(« Update stock » ticked), there being no delivery note to return."""
	stock_rows = [row for row in doc.get("items") or [] if _is_stock_item(row.item_code)]
	if not stock_rows:
		return
	# ERPNext credits a line at quantity 0 at its full price (a price-only adjustment): on a stock
	# article it would hand back goods that never came back, out of sight of the Stock Comptable.
	for row in stock_rows:
		if not flt(row.qty):
			frappe.throw(
				_(
					"Ligne {0} : l'article {1} est à 0. Sur un avoir, une ligne à 0 est créditée au "
					"prix plein : supprimez-la. Une remise se fait sur un article hors stock."
				).format(row.idx, row.item_code),
				title=_("Ligne à 0 sur un avoir"),
			)
	if _returns_stock_of_its_invoice(doc):
		if not cint(doc.update_stock):
			frappe.throw(
				_(
					"La facture {0} a mis à jour le stock elle-même : son avoir remet la marchandise "
					"en stock de la même façon. Cochez « Mettre à jour le stock », ou créditez une "
					"remise sur un article hors stock."
				).format(doc.return_against),
				title=_("Retour de marchandise requis"),
			)
		return
	if not doc.get("return_against"):
		frappe.throw(
			_(
				"Un avoir pour un article en stock se fait depuis la facture (Retour / Note de crédit), "
				"une fois la marchandise revenue par un bon de livraison de retour : il cite ainsi la "
				"facture d'origine. Une remise, ou une marchandise que le client garde, se fait par un "
				"avoir sur un article hors stock."
			),
			title=_("Retour de marchandise requis"),
		)

	precision = _qty_precision()
	asked: dict[str, float] = {}
	for row in stock_rows:
		if not row.get("dn_detail"):
			frappe.throw(
				_("Ligne {0} : l'article {1} n'a pas de ligne de bon de livraison à retourner.").format(
					row.idx, row.item_code
				),
				title=_("Retour de marchandise requis"),
			)
		if doc.get("_action") == "submit":
			# two credit notes submitted at once wait for each other on the delivery note line
			frappe.db.get_value("Delivery Note Item", row.dn_detail, "name", for_update=True)
		asked[row.dn_detail] = asked.get(row.dn_detail, 0) + abs(flt(row.stock_qty or row.qty))
		creditable, credited = _credit_balance(row.dn_detail, exclude_credit_note=doc.name)
		available = creditable - credited
		if flt(asked[row.dn_detail], precision) > flt(available, precision):
			frappe.throw(
				_(
					"Ligne {0} : {1} {2} à créditer, mais {3} seulement est revenu par un bon de "
					"livraison de retour après avoir été facturé, et n'a pas encore d'avoir. Faites "
					"d'abord le retour de la marchandise depuis le bon de livraison {4}."
				).format(
					row.idx,
					_qty_text(asked[row.dn_detail], precision),
					row.item_code,
					_qty_text(max(available, 0), precision),
					row.get("delivery_note") or "",
				),
				title=_("Retour de marchandise requis"),
			)
		# the goods are back where the return put them: the Stock Comptable follows
		warehouses = _return_warehouses(row.dn_detail)
		if len(warehouses) > 1:
			frappe.throw(
				_(
					"Ligne {0} : les retours de l'article {1} sont arrivés dans plusieurs entrepôts "
					"({2}) ; un avoir ne remet la marchandise que dans un seul."
				).format(row.idx, row.item_code, ", ".join(warehouses)),
				title=_("Retour de marchandise requis"),
			)
		if warehouses:
			row.warehouse = warehouses[0]


def _qty_text(qty: float, precision: int) -> str:
	"""A quantity for a message: « 2 », « 2.5 », never « 2.0 »."""
	return f"{flt(qty, precision):g}"


def _credit_balance(
	dn_detail: str, exclude_credit_note: str | None = None, exclude_return: str | None = None
) -> tuple[float, float]:
	"""(creditable, credited) stock quantities of a delivery note line. Returns use up first what
	was delivered and not invoiced, as ERPNext invoices only the rest: only returned units that had
	been invoiced can be credited. Credited: on other submitted credit notes, made from the
	invoice or, before this rule, from one of the line's delivery note returns."""
	delivered = abs(flt(frappe.db.get_value("Delivery Note Item", dn_detail, "stock_qty")))
	returned = _line_qty("Delivery Note", dn_detail, is_return=1, exclude=exclude_return)
	invoiced = _line_qty("Sales Invoice", dn_detail, is_return=0)
	credited = _line_qty(
		"Sales Invoice", [dn_detail, *_return_rows(dn_detail)], is_return=1, exclude=exclude_credit_note
	)
	return max(0.0, returned - max(0.0, delivered - invoiced)), credited


def _return_rows(dn_detail: str) -> list[str]:
	"""The rows of delivery note returns, in any state, that bring a delivery note line back."""
	child, parent = frappe.qb.DocType("Delivery Note Item"), frappe.qb.DocType("Delivery Note")
	return (
		frappe.qb.from_(child)
		.join(parent)
		.on(parent.name == child.parent)
		.select(child.name)
		.where(child.dn_detail == dn_detail)
		.where(parent.is_return == 1)
	).run(pluck=True)


def _line_qty(doctype: str, dn_detail: str | list[str], is_return: int, exclude: str | None = None) -> float:
	"""Stock quantity of the submitted `doctype` rows (returns or not) pointing at delivery note lines."""
	child, parent = frappe.qb.DocType(f"{doctype} Item"), frappe.qb.DocType(doctype)
	query = (
		frappe.qb.from_(child)
		.join(parent)
		.on(parent.name == child.parent)
		.select(child.stock_qty)
		.where(child.dn_detail.isin([dn_detail] if isinstance(dn_detail, str) else dn_detail))
		.where(parent.is_return == is_return)
		.where(parent.docstatus == 1)
	)
	if exclude:
		query = query.where(parent.name != exclude)
	return sum(abs(flt(qty)) for qty in query.run(pluck=True))


def _return_warehouses(dn_detail: str) -> list[str]:
	child, parent = frappe.qb.DocType("Delivery Note Item"), frappe.qb.DocType("Delivery Note")
	rows = (
		frappe.qb.from_(child)
		.join(parent)
		.on(parent.name == child.parent)
		.select(child.warehouse)
		.where(child.dn_detail == dn_detail)
		.where(parent.is_return == 1)
		.where(parent.docstatus == 1)
	).run(pluck=True)
	return sorted({warehouse for warehouse in rows if warehouse})


def before_cancel_delivery_note(doc, method=None) -> None:
	"""A delivery note return whose goods a credit note put back in the Stock Comptable is not
	cancelled first: the real stock would drop again while the Stock Comptable stayed up."""
	if not cint(doc.is_return) or not is_delivery_note_required():
		return
	precision = _qty_precision()
	for row in doc.get("items") or []:
		if not row.get("dn_detail"):
			continue
		creditable, credited = _credit_balance(row.dn_detail, exclude_return=doc.name)
		if flt(credited, precision) > flt(creditable, precision):
			frappe.throw(
				_(
					"Ligne {0} : un avoir a déjà remis l'article {1} de ce retour dans le stock "
					"comptable. Annulez d'abord l'avoir."
				).format(row.idx, row.item_code),
				title=_("Avoir à annuler d'abord"),
			)


def before_submit_delivery_note(doc, method=None) -> None:
	"""The returns of one delivery note line all land in one warehouse: its credit note puts the
	goods back in the Stock Comptable of a single warehouse (_validate_credit_note_from_returned_goods)
	and would otherwise be refused for the whole line.

	The delivery note lines are locked first, and the earlier returns read with a locking read:
	two returns of a line validated at the same moment wait for each other, and the second sees
	the first."""
	if not cint(doc.is_return) or not is_delivery_note_required():
		return
	rows = [row for row in doc.get("items") or [] if row.get("dn_detail") and _is_stock_item(row.item_code)]
	if not rows:
		return
	dn_details = sorted({row.dn_detail for row in rows})
	child, parent = frappe.qb.DocType("Delivery Note Item"), frappe.qb.DocType("Delivery Note")
	(frappe.qb.from_(child).select(child.name).where(child.name.isin(dn_details)).for_update()).run()
	earlier: dict[str, set] = {}
	for dn_detail, warehouse in (
		frappe.qb.from_(child)
		.join(parent)
		.on(parent.name == child.parent)
		.select(child.dn_detail, child.warehouse)
		.where(child.dn_detail.isin(dn_details))
		.where(parent.is_return == 1)
		.where(parent.docstatus == 1)
		.where(parent.name != doc.name)
		.for_update()
	).run():
		if warehouse:
			earlier.setdefault(dn_detail, set()).add(warehouse)
	for row in rows:
		# the rows of this return count too, when a line comes twice
		warehouses = sorted(earlier.setdefault(row.dn_detail, set()))
		earlier[row.dn_detail].add(row.warehouse)
		if warehouses and row.warehouse not in warehouses:
			frappe.throw(
				_(
					"Ligne {0} : les retours précédents de l'article {1} sont arrivés dans {2}. "
					"Retournez-le dans le même entrepôt : son avoir ne remet la marchandise que dans un seul."
				).format(row.idx, row.item_code, ", ".join(warehouses)),
				title=_("Entrepôt de retour"),
			)


def _returns_stock_of_its_invoice(doc) -> bool:
	return bool(
		cint(doc.is_return)
		and doc.get("return_against")
		and cint(frappe.db.get_value("Sales Invoice", doc.return_against, "update_stock"))
	)


def extend_bootinfo(bootinfo) -> None:
	"""The switch the sales invoice form follows (public/js/sales_invoice.js). Run on every page
	load, not only when the session's boot is cached, so a change of setting reaches the form at the
	next page load."""
	bootinfo.trade_import_invoice_stock = {"delivery_note_required": is_delivery_note_required()}


def _no_warehouse_error(row, item_code: str) -> None:
	frappe.throw(
		_(
			"Ligne {0} : aucun entrepôt pour l'article {1}. Le stock comptable ne peut pas être "
			"mis à jour ; renseignez l'entrepôt de la ligne."
		).format(row.idx, item_code)
	)


def _sales_invoice_movements(doc) -> list[dict]:
	"""Return the Stock Comptable movements of a Sales Invoice. Raise if a stock row has no warehouse.

	A row delivered by the supplier (drop shipping) never leaves one of our warehouses, so it
	moves no stock and needs no warehouse.
	"""
	precision = _qty_precision()
	movements = []

	for row in doc.get("items") or []:
		if cint(row.get("delivered_by_supplier")) or not _is_stock_item(row.item_code):
			continue
		warehouse = row.warehouse
		if not warehouse and row.dn_detail:
			warehouse = frappe.db.get_value("Delivery Note Item", row.dn_detail, "warehouse")
		qty = -flt(row.stock_qty or row.qty, precision)
		if not qty:
			continue
		if not warehouse:
			_no_warehouse_error(row, row.item_code)
		movements.append(
			{
				"item_code": row.item_code,
				"warehouse": warehouse,
				"stock_uom": row.stock_uom,
				"voucher_detail_no": row.name,
				"delivery_note": row.delivery_note,
				"actual_qty": qty,
			}
		)

	for row in doc.get("packed_items") or []:
		if not _is_stock_item(row.item_code):
			continue
		qty = -flt(row.qty, precision)
		if not qty:
			continue
		if not row.warehouse:
			_no_warehouse_error(row, row.item_code)
		parent_dn = None
		if row.parent_detail_docname:
			parent_dn = next(
				(
					item.delivery_note
					for item in (doc.get("items") or [])
					if item.name == row.parent_detail_docname
				),
				None,
			)
		movements.append(
			{
				"item_code": row.item_code,
				"warehouse": row.warehouse,
				"stock_uom": row.uom,
				"voucher_detail_no": row.name,
				"delivery_note": parent_dn,
				"actual_qty": qty,
			}
		)

	return movements


def on_submit_sales_invoice(doc, method=None) -> None:
	"""Post Stock Comptable deduction (or return credit) when Sales Invoice submits."""
	if not is_stock_comptable_enabled():
		return
	if cint(doc.is_debit_note):
		return
	_post_movements(_sales_invoice_movements(doc), doc)


def on_cancel_sales_invoice(doc, method=None) -> None:
	"""Reverse Stock Comptable entries when a Sales Invoice is cancelled."""
	_reverse_voucher_entries(doc)


def on_cancel_delivery_note(doc, method=None) -> None:
	"""Allow cancelling a Delivery Note once any linked Sales Invoice is cancelled."""
	_allow_ignore_linked_entries(doc)


def _stock_ledger_entries_of(doc) -> list:
	return frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=[
			"name",
			"item_code",
			"warehouse",
			"stock_uom",
			"voucher_detail_no",
			"actual_qty",
			"qty_after_transaction",
			"posting_datetime",
			"creation",
		],
		order_by="posting_datetime asc, creation asc",
	)


def on_submit_stock_voucher(doc, method=None) -> None:
	"""Mirror vouchers that move stock outside the Delivery Note into Stock Comptable.

	Covers Purchase Receipt, Stock Entry, Purchase Invoice with update stock, Subcontracting
	Receipt and Asset Capitalization. The movements are read from the Stock Ledger Entries the
	voucher posted, so a voucher that moves no stock (a Purchase Invoice without update stock)
	posts nothing.
	"""
	if not is_stock_comptable_enabled():
		return

	movements = [
		{
			"item_code": sle.item_code,
			"warehouse": sle.warehouse,
			"stock_uom": sle.stock_uom,
			"voucher_detail_no": sle.voucher_detail_no,
			"actual_qty": sle.actual_qty,
		}
		for sle in _stock_ledger_entries_of(doc)
		if flt(sle.actual_qty)
	]
	_post_movements(movements, doc)


def on_cancel_stock_voucher(doc, method=None) -> None:
	"""Reverse Stock Comptable entries when a mirrored stock voucher is cancelled."""
	_reverse_voucher_entries(doc)


def _quantity_before(sle) -> float:
	"""Return the item-warehouse quantity just before a Stock Ledger Entry, 0 if it is the first."""
	ledger = frappe.qb.DocType("Stock Ledger Entry")
	previous = (
		frappe.qb.from_(ledger)
		.select(ledger.qty_after_transaction)
		.where(ledger.item_code == sle.item_code)
		.where(ledger.warehouse == sle.warehouse)
		.where(ledger.is_cancelled == 0)
		.where(ledger.name != sle.name)
		.where(
			(ledger.posting_datetime < sle.posting_datetime)
			| ((ledger.posting_datetime == sle.posting_datetime) & (ledger.creation < sle.creation))
		)
		.orderby(ledger.posting_datetime, order=Order.desc)
		.orderby(ledger.creation, order=Order.desc)
		.limit(1)
		.run()
	)
	return flt(previous[0][0]) if previous else 0.0


def _row_has_dimensions(row) -> bool:
	"""True when a reconciliation row carries an inventory dimension value."""
	from erpnext.stock.doctype.inventory_dimension.inventory_dimension import get_inventory_dimensions

	return any(row.get(dimension.get("fieldname")) for dimension in get_inventory_dimensions())


def _dimension_row_deltas(doc, precision: int) -> dict:
	"""Return {(item, warehouse): counted - current} for rows with inventory dimensions.

	For those rows ERPNext v16 writes the counted quantity (not the change) as the entry
	quantity and a running balance of 0, so the entries cannot give the delta. ERPNext
	recomputes `current_qty` when the document is submitted, so counted minus current is the
	change. Batch and serial rows are left to the entries.
	"""
	deltas: dict[tuple[str, str], float] = {}
	for row in doc.get("items") or []:
		if row.get("batch_no") or row.get("serial_and_batch_bundle") or not _row_has_dimensions(row):
			continue
		key = (row.item_code, row.warehouse)
		deltas[key] = flt(
			deltas.get(key, 0) + flt(row.qty, precision) - flt(row.current_qty, precision), precision
		)
	return deltas


def _reconciliation_movements(doc) -> list[dict]:
	"""Return one movement per (item, warehouse) from the Stock Ledger Entries of a reconciliation.

	The delta is the sum of the entries' quantities. When that sum is zero (a counted quantity
	stored only in qty_after_transaction), it is the new quantity minus the quantity before the
	voucher. Summing per pair, not per row, keeps batch and serial rows that post several entries.
	Rows with inventory dimensions use counted minus current quantity instead.
	"""
	precision = _qty_precision()
	groups = _group_by_pair([dict(sle) for sle in _stock_ledger_entries_of(doc)])
	dimension_deltas = _dimension_row_deltas(doc, precision)

	movements = []
	for (item_code, warehouse), entries in groups.items():
		if (item_code, warehouse) in dimension_deltas:
			delta = dimension_deltas[(item_code, warehouse)]
		else:
			delta = flt(sum(flt(entry["actual_qty"], precision) for entry in entries), precision)
			if not delta:
				delta = flt(
					flt(entries[-1]["qty_after_transaction"], precision)
					- _quantity_before(frappe._dict(entries[0])),
					precision,
				)
		if delta:
			movements.append(
				{
					"item_code": item_code,
					"warehouse": warehouse,
					"stock_uom": entries[0]["stock_uom"],
					"voucher_detail_no": entries[0]["voucher_detail_no"],
					"actual_qty": delta,
				}
			)
	return movements


def on_submit_stock_reconciliation(doc, method=None) -> None:
	"""Mirror quantity changes of a Stock Reconciliation into Stock Comptable."""
	if not is_stock_comptable_enabled():
		return
	# An "Adjustment Entry" re-aligns balances and valuation. ERPNext v16 writes several entries
	# per row for it, which are not quantity deltas, so it is left out. Any real quantity drift
	# stays visible in the Stock vs Stock Comptable report.
	if doc.get("purpose") == "Adjustment Entry":
		return
	_post_movements(_reconciliation_movements(doc), doc)


def initialise_missing_bins(item_code: str | None = None) -> dict:
	"""Seed a Stock Comptable bin from the real stock for every positive pair that has none yet.

	Idempotent: a pair that already has a bin is left untouched, so running it twice changes
	nothing. A pair with negative real stock is not seeded (it would bypass the negative-stock
	setting) and is counted in `skipped_negative`. Each seeded pair gets one opening entry,
	voucher Trade Import Settings. Run it as a background job for a large stock: the job commits
	once, when it ends.
	"""
	precision = _qty_precision()
	extra = {"item_code": item_code} if item_code else {}
	real_bins = frappe.get_all(
		"Bin",
		filters={"actual_qty": [">", 0], **extra},
		fields=["item_code", "warehouse", "actual_qty", "stock_uom"],
		order_by="item_code asc, warehouse asc",
	)
	skipped_negative = frappe.db.count("Bin", {"actual_qty": ["<", 0], **extra})
	existing = {
		(b.item_code, b.warehouse) for b in frappe.get_all(BIN_DOCTYPE, fields=["item_code", "warehouse"])
	}
	posting_date, posting_time = nowdate(), nowtime()
	posting_datetime = get_combine_datetime(posting_date, posting_time)

	created = 0
	prev_flag = frappe.flags.in_stock_comptable_posting
	frappe.flags.in_stock_comptable_posting = True
	try:
		for real in real_bins:
			if (real.item_code, real.warehouse) in existing:
				continue
			company = frappe.get_cached_value("Warehouse", real.warehouse, "company")
			bin_name, current_qty = _get_or_create_bin(
				real.item_code, real.warehouse, company, real.stock_uom
			)
			if current_qty:
				continue
			qty = flt(real.actual_qty, precision)
			frappe.db.set_value(BIN_DOCTYPE, bin_name, "actual_qty", qty, update_modified=True)
			frappe.get_doc(
				{
					"doctype": ENTRY_DOCTYPE,
					"item_code": real.item_code,
					"warehouse": real.warehouse,
					"company": company,
					"stock_uom": real.stock_uom,
					"posting_date": posting_date,
					"posting_time": posting_time,
					"posting_datetime": posting_datetime,
					"voucher_type": SETTINGS_DOCTYPE,
					"voucher_no": SETTINGS_DOCTYPE,
					"actual_qty": qty,
					"qty_after_transaction": qty,
					"is_cancelled": 0,
				}
			).insert(ignore_permissions=True)
			created += 1
	finally:
		frappe.flags.in_stock_comptable_posting = prev_flag
	return {
		"created": created,
		"already_present": len(real_bins) - created,
		"skipped_negative": skipped_negative,
	}


def seed_in_background() -> None:
	"""Background job: seed the ledger from the real stock, then tell the user who asked for it."""
	result = initialise_missing_bins()
	frappe.publish_realtime(
		"msgprint",
		{
			"title": _("Stock comptable"),
			"message": _(
				"Initialisation terminée. Soldes créés : {0}. Déjà présents : {1}. "
				"Stock réel négatif ignoré : {2}."
			).format(result["created"], result["already_present"], result["skipped_negative"]),
		},
		user=frappe.session.user,
	)


def enqueue_seeding() -> None:
	"""Queue the seeding on the long queue: thousands of pairs do not belong in a web request."""
	frappe.enqueue(
		"trade_import.stock_comptable.seed_in_background",
		queue="long",
		timeout=3600,
		enqueue_after_commit=True,
	)


@frappe.whitelist()
def initialise_from_real_stock() -> dict:
	"""Seed the Stock Comptable from the real stock (button on Trade Import Settings)."""
	frappe.only_for(("System Manager", "Stock Manager"))
	if not is_stock_comptable_enabled():
		frappe.throw(_("Activez d'abord le stock comptable parallèle."))
	enqueue_seeding()
	return {"queued": True}
