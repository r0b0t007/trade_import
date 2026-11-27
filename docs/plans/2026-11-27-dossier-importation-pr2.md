# Dossier Importation, PR 2: costs, split engine, landed cost voucher

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Collect the import costs of a Dossier from linked cost invoices, spread each cost over the received items with its own method, and create ERPNext's Landed Cost Voucher with the result, so the real cost per item reaches stock valuation.

**Architecture:** First split the 545-line `dossier_flow.py` into a package `trade_import/dossier/` (pure rules, line logic, API, receipts, costs, split engine). Then add one row per received item (`Dossier Importation Reception`) so that costs are split on the real receipt lines, each with its own value. Cost invoices are ordinary Purchase Invoices whose lines name a cost type; the Dossier adds them up per cost type. "Finaliser les coûts" splits the unclaimed cost invoices over the receipt rows with the pure engine and creates a draft Landed Cost Voucher ("Distribute Manually"). Spec: `docs/specs/2026-11-26-dossier-importation-design.md`. Context: PR 1 is merged (`docs/plans/2026-11-26-dossier-importation-pr1.md`).

**Tech Stack:** Frappe/ERPNext v16, Python 3.14, `frappe.qb`, `IntegrationTestCase` / `UnitTestCase`.

## Global Constraints

- `trade_import` is a **generic app**: it never imports, names or depends on `marone_custom`, `morocco_localization` or `hrms`; no client name or value anywhere.
- **No core edits.** Use Custom Fields (fixtures), `doc_events` and new DocTypes only.
- **Every UI customization is exported to this app's fixtures** (Custom Fields, and the shipped cost-type records).
- **User-facing text in French**, wrapped in `_()` in Python and `__()` in JavaScript.
- **Money:** `flt(value, precision)` with the field precision; company currency for all Dossier amounts.
- **Standard chart only.** No dependency on the CGNC chart or the accountant (parked). The voucher credits the expense account that the cost invoice line was booked to, so any account works.
- **Python formatting:** tabs; a ruff-format hook runs after each edit. Run `pre-commit run --all-files` in `apps/trade_import` before each commit.
- **Commits:** reference `CHW-106`; end the message with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; never put the text of a forced-flag option in a message.
- **Test data is fictional.** `marone.localhost` holds real data: every test class rolls back (savepoint), and nothing is created there by hand.

**Execution order:** 1, 2, 3, 4, 5, 6, 7, 10, 8, 9 (Task 10 changes the cost code of Tasks 5 and 7; Task 8 builds the UI on top of it).

## Decisions made for this PR (differences from the spec; Task 9 amends the spec)

1. **No "keep the estimate".** A cost that is never invoiced would credit an account with no matching debit. "Finaliser" works only from real cost invoices. A cost line without an invoice stays an estimate on the Dossier, for forecast versus actual, and is simply not posted.
2. **A voucher covers the cost invoices not yet claimed.** The voucher's vendor-invoice table claims each invoice, and ERPNext marks it claimed on submit. A late invoice gets its own second voucher with the same split methods. There is no "difference" arithmetic.
3. **Cost type DocType is named `Type Frais Importation`** (no apostrophe in a DocType name).
4. **Percentage and manual splits are keyed by `purchase_receipt_item`** (stable across refreshes), stored as JSON on the cost line, edited in a dialog.
5. **`Coûts finalisés` is computed**: at least one submitted voucher for the Dossier and no unclaimed cost invoice. A late invoice sends it back to `Réceptionné`. `Clôturé` stays manual.
6. The refresh flag `from_receipt_refresh` is renamed `from_linked_document` (it now covers cost invoices and cash costs too).
7. **Cash costs.** Some real costs have no invoice (handling, porters, port counter fees). They are recorded as a submitted Journal Entry of voucher type "Cash Entry" (debit an expense account, credit the company's cash account) linked to the Dossier, with a cost type, a description of who was paid and for what, and an attached receipt or internal cash voucher. No approval step (owner's decision). They count like cost invoices: actual amounts, the same split, the same voucher. A voucher records which entries it covered in a hidden field, because a Journal Entry has no claim counter like an invoice. Only documentable costs are in scope: nothing here is meant to carry informal payments to officials.

## File structure

| File | Responsibility |
| -- | -- |
| `trade_import/dossier/__init__.py` | empty package marker |
| `trade_import/dossier/rules.py` | constants and pure rules: `compute_status`, `unit_weight_kg`, `packing_values`, cost method names |
| `trade_import/dossier/split.py` | pure split engine (no database) |
| `trade_import/dossier/lines.py` | `prepare_lines`, `set_totals`, `status_of`, `available_qty`, `check_lines` |
| `trade_import/dossier/api.py` | whitelisted: `get_open_order_lines`, `add_order_lines`, `create_receipts`, `finalise_costs`, `close_dossier` |
| `trade_import/dossier/receipts.py` | `refresh_from_receipts`, receipt hooks, `link_purchase_document` |
| `trade_import/dossier/costs.py` | `prepare_costs`, `refresh_costs`, cost invoice hooks, cash costs, voucher creation and hooks |
| `trade_import/trade_import/doctype/dossier_importation_reception/` | child table: one row per received item |
| `trade_import/trade_import/doctype/dossier_importation_frais/` | child table: one row per cost type |
| `trade_import/trade_import/doctype/type_frais_importation/` | cost types (DocType + shipped records as fixtures) |
| `trade_import/fixtures/` | `custom_field.json` (+2 fields in Task 3, +5 in Task 10), `type_frais_importation.json` |
| tests | `test_dossier_flow.py` (rules), `test_dossier_split.py` (engine), `test_dossier_importation.py` (flows), `test_dossier_costs.py` (costs and voucher) |

## Commands used in this plan

Run from `C:\Users\Chouchou\Desktop\Ahmed\Code Projects\MaroneERP` in Git Bash. `SITE` is `generic.localhost` or `marone.localhost` (the latter holds real data: only the test modules, once, at the end of a task).

```bash
export MSYS_NO_PATHCONV=1
BENCH="docker compose -f fake-company-infra/dev/compose.yml exec -T frappe bash -lc"
$BENCH 'cd frappe-bench && bench --site SITE migrate'
$BENCH 'cd frappe-bench && bench --site SITE run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site SITE run-tests --app trade_import'
```

## Interfaces (what later tasks rely on)

```python
# trade_import/dossier/rules.py (Task 1; compute_status gains `finalised` in Task 5)
STATUS_DRAFT, STATUS_ORDERED, STATUS_IN_TRANSIT, STATUS_IN_CUSTOMS = "Brouillon", "Commandé", "En transit", "En dédouanement"
STATUS_RECEIVED, STATUS_FINALISED, STATUS_CLOSED = "Réceptionné", "Coûts finalisés", "Clôturé"
FROM_LIST, FROM_ITEM = "Liste de colisage", "Fiche article"
METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME = "Valeur", "Quantité", "Poids", "Volume"
METHOD_PERCENT, METHOD_MANUAL = "Pourcentage", "Montant manuel"
METHODS = (METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME, METHOD_PERCENT, METHOD_MANUAL)
def compute_status(has_lines, departed, arrived, all_received, finalised, current) -> str

# trade_import/dossier/split.py (Task 6)
class SplitError(Exception): ...
def split_amount(rows: list[dict], amount: float, method: str, precision: int,
                 repartition: dict[str, float] | None = None) -> dict[str, float]
# rows: [{"key": str, "valeur": float, "quantite": float, "poids": float, "volume": float}]

# trade_import/dossier/costs.py (Tasks 4, 5, 7)
def prepare_costs(doc) -> None
def refresh_costs(dossier: str, ignore_invoice: str | None = None) -> None
def invoice_validate(doc, method=None) -> None
def invoice_on_submit(doc, method=None) -> None
def invoice_on_cancel(doc, method=None) -> None
def create_voucher(dossier: str) -> str                      # draft Landed Cost Voucher name
def voucher_on_submit(doc, method=None) -> None
def voucher_on_cancel(doc, method=None) -> None

# trade_import/dossier/api.py (Tasks 1 and 7)
def finalise_costs(dossier: str) -> str      # whitelisted: calls costs.create_voucher
def close_dossier(dossier: str) -> None      # whitelisted
# Task 10 (cash costs):
def create_cash_cost(dossier, type_frais, amount, description, justificatif, posting_date=None) -> str  # submitted Journal Entry name
def cash_entry_validate(doc, method=None) -> None
def cash_entry_on_submit(doc, method=None) -> None
def cash_entry_on_cancel(doc, method=None) -> None
# api.py: add_cash_cost(dossier, type_frais, amount, description, justificatif, posting_date=None) -> str   # whitelisted
```

---

### Task 1: Split `dossier_flow.py` into the `trade_import/dossier/` package

**Files:**
- Create: `trade_import/dossier/__init__.py` (empty), `rules.py`, `lines.py`, `api.py`, `receipts.py`
- Delete: `trade_import/dossier_flow.py`
- Modify: `trade_import/hooks.py` (the Purchase Receipt and Purchase Invoice handler paths), `trade_import/trade_import/doctype/dossier_importation/dossier_importation.py`, `dossier_importation.js`, `trade_import/tests/test_dossier_flow.py`, `trade_import/tests/test_dossier_importation.py`

**Interfaces:**
- Produces: the module layout of the File structure table, with every PR 1 function moved unchanged.

This task changes no behaviour. The existing 56 + 13 tests are the proof.

- [ ] **Step 1: Record the baseline**

Run the whole suite and the two Dossier modules on `generic.localhost`. Expected: all pass (110 tests in the suite). Save the count.

- [ ] **Step 2: Move the code, verbatim, with this mapping**

Create the package folder and an empty `__init__.py`. Move each function body from `trade_import/dossier_flow.py` without changing it, into:

| Module | Contents (names as today) |
| -- | -- |
| `rules.py` | the module docstring (reworded for the pure rules), the `STATUS_*` and `FROM_*` constants, `_LATER_STATUSES`, `compute_status`, `unit_weight_kg`, `packing_values`; add the `METHOD_*` constants and `METHODS` from the Interfaces block |
| `lines.py` | `prepare_lines`, `set_totals`, `status_of`, `available_qty`, `check_lines` (imports what it needs from `rules`) |
| `api.py` | `get_open_order_lines`, `add_order_lines`, `create_receipts` (all with their `@frappe.whitelist()` decorators; `add_order_lines` and `create_receipts` import `available_qty` from `lines` as needed) |
| `receipts.py` | `refresh_from_receipts`, `receipt_on_submit`, `receipt_on_cancel`, `link_purchase_document` |

Inside the moved code replace the flag name `from_receipt_refresh` by `from_linked_document` everywhere (the flag set in `receipts.refresh_from_receipts` and read in `lines.check_lines`), and update the two docstrings that mention it. Keep `import json`, `import frappe`, `from frappe import _`, `from frappe.utils import flt` only where used (ruff will flag the rest).

Then delete `trade_import/dossier_flow.py`.

- [ ] **Step 3: Update every caller**

- `hooks.py`: `trade_import.dossier_flow.link_purchase_document` → `trade_import.dossier.receipts.link_purchase_document` (Purchase Receipt and Purchase Invoice validate), `receipt_on_submit` and `receipt_on_cancel` → `trade_import.dossier.receipts.receipt_on_submit` / `receipt_on_cancel`.
- `dossier_importation.py`: `from trade_import.dossier import lines` and `lines.check_lines(self)`, `lines.prepare_lines(self)`, `lines.set_totals(self)`, `self.status = lines.status_of(self)`.
- `dossier_importation.js`: the three dotted paths become `trade_import.dossier.api.get_open_order_lines`, `trade_import.dossier.api.add_order_lines`, `trade_import.dossier.api.create_receipts`.
- `tests/test_dossier_flow.py`: `from trade_import.dossier import rules` and `flow.` → `rules.`.
- `tests/test_dossier_importation.py`: replace `from trade_import import dossier_flow as flow` by `from trade_import.dossier import api, lines, receipts, rules` and each `flow.<name>` by `<module>.<name>`: `flow.STATUS_*`, `flow.FROM_*`, `flow.compute_status` → `rules.`; `flow.available_qty`, `flow.check_lines`, `flow.prepare_lines` → `lines.`; `flow.get_open_order_lines`, `flow.add_order_lines`, `flow.create_receipts` → `api.`; `flow.refresh_from_receipts`, `flow.link_purchase_document` → `receipts.`. Any `patch.object(flow, ...)` or string path `"trade_import.dossier_flow...."` follows the same mapping. Keep local variable names unchanged except where they would shadow a module name (`lines`, `receipts`, `api`, `rules`): rename the local variable (for example `lines` → `open_lines`).

- [ ] **Step 4: Run everything**

```bash
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --app trade_import'
```
Expected: the same count as Step 1, all passing. Then run `trade_import.tests.test_dossier_importation` once on `marone.localhost` and check the leftover counts are 0 (`tabDossier Importation`, `tabSupplier` and `tabCompany` named `_Test DI%`, receipts and invoices with a Dossier).

- [ ] **Step 5: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "refactor(CHW-106): split dossier_flow into the trade_import.dossier package

No behaviour change. The refresh flag is renamed from_linked_document.

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 2: One row per received item, and line value from the real receipts

**Files:**
- Create: `trade_import/trade_import/doctype/dossier_importation_reception/{__init__.py,dossier_importation_reception.json,dossier_importation_reception.py}`
- Modify: `trade_import/trade_import/doctype/dossier_importation/dossier_importation.json` (add the `receptions` table), `trade_import/dossier/receipts.py`, `trade_import/dossier/lines.py`
- Test: `trade_import/tests/test_dossier_importation.py` (append `TestReceptionRows`)

**Interfaces:**
- Consumes: `receipts.refresh_from_receipts(dossier, ignore_receipt=None)` and `lines.prepare_lines(doc)` from Task 1.
- Produces: `Dossier.receptions` rows with fields `purchase_order_item`, `purchase_receipt`, `purchase_receipt_item`, `item_code`, `qty`, `stock_qty`, `base_net_amount`, `poids_kg`, `volume_m3`. Task 6 and 7 split costs over these rows.

- [ ] **Step 1: Write the failing tests** (append to `test_dossier_importation.py`; `DossierTestCase`, `make_order` and the `loaded` helper pattern of `TestReceipts` already exist there)

```python
class TestReceptionRows(DossierTestCase):
	def receive(self, dossier, qty, rate):
		"""Create the draft receipt for what is left on the Dossier, set its qty and rate, submit it."""
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		receipt.items[0].qty = qty
		receipt.items[0].received_qty = qty
		receipt.conversion_rate = rate
		receipt.save()
		receipt.submit()
		return receipt

	def loaded(self, order):
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		return dossier

	def test_a_submitted_receipt_adds_one_row_per_receipt_item(self):
		dossier = self.loaded(self.order(qty=100, price=2.5, rate=10.8))
		receipt = self.receive(dossier, 100, 11.0)
		dossier.reload()
		self.assertEqual(len(dossier.receptions), 1)
		row = dossier.receptions[0]
		self.assertEqual(row.purchase_receipt, receipt.name)
		self.assertEqual(row.purchase_receipt_item, receipt.items[0].name)
		self.assertEqual(flt(row.qty), 100)
		self.assertEqual(flt(row.base_net_amount), 2750)  # 100 x 2.5 x 11.0

	def test_lots_at_different_rates_keep_each_lot_value(self):
		dossier = self.loaded(self.order(qty=100, price=2.5, rate=10.8))
		self.receive(dossier, 60, 11.0)
		self.receive(dossier, 40, 11.2)
		dossier.reload()
		self.assertEqual([flt(r.base_net_amount) for r in dossier.receptions], [1650, 1120])
		# The line is worth what ERPNext booked (1650 + 1120), not 100 x 2.5 x 11.2.
		self.assertEqual(flt(dossier.articles[0].valeur_mad), 2770)

	def test_packing_figures_follow_the_received_share(self):
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		dossier = self.loaded(self.order(qty=100, price=2.5, rate=10.8))
		self.receive(dossier, 60, 11.0)
		self.receive(dossier, 40, 11.0)
		dossier.reload()
		self.assertEqual([flt(r.poids_kg) for r in dossier.receptions], [120, 80])
		self.assertEqual([flt(r.volume_m3, 6) for r in dossier.receptions], [0.6, 0.4])

	def test_the_unreceived_part_is_valued_at_the_order_price(self):
		dossier = self.loaded(self.order(qty=100, price=2.5, rate=10.8))
		self.receive(dossier, 60, 11.0)
		dossier.reload()
		# 60 received at 11.0 (1650) + 40 still to come at 2.5 x the line's rate (11.0).
		self.assertEqual(flt(dossier.articles[0].valeur_mad), 1650 + 40 * 2.5 * 11.0)

	def test_cancelling_a_receipt_removes_its_rows(self):
		dossier = self.loaded(self.order(qty=100, price=2.5, rate=10.8))
		receipt = self.receive(dossier, 100, 11.0)
		receipt.cancel()
		dossier.reload()
		self.assertEqual(len(dossier.receptions), 0)
		self.assertEqual(flt(dossier.articles[0].valeur_mad), 2700)  # back to the order's rate
```

Note: `self.dossier()` and `make_order` come from the PR 1 helpers; if `self.order(...)` there takes different keyword names, use the existing signature (it is `order(supplier=..., currency="EUR", rate=10.8, qty=100, price=2.5)`).

- [ ] **Step 2: Run to confirm failure**

Run the module on `generic.localhost`. Expected: ERROR (`receptions` is not a field).

- [ ] **Step 3: Create the child DocType**

`dossier_importation_reception.json`:

```json
{
 "actions": [],
 "creation": "2026-11-27 09:00:00",
 "doctype": "DocType",
 "editable_grid": 1,
 "engine": "InnoDB",
 "field_order": ["purchase_order_item", "purchase_receipt", "purchase_receipt_item", "item_code", "qty", "stock_qty", "base_net_amount", "poids_kg", "volume_m3"],
 "fields": [
  {"fieldname": "purchase_order_item", "fieldtype": "Data", "hidden": 1, "label": "Ligne de commande", "read_only": 1, "search_index": 1},
  {"fieldname": "purchase_receipt", "fieldtype": "Link", "in_list_view": 1, "label": "Réception", "options": "Purchase Receipt", "read_only": 1},
  {"fieldname": "purchase_receipt_item", "fieldtype": "Data", "hidden": 1, "label": "Ligne de réception", "read_only": 1, "search_index": 1},
  {"fieldname": "item_code", "fieldtype": "Link", "in_list_view": 1, "label": "Article", "options": "Item", "read_only": 1},
  {"fieldname": "qty", "fieldtype": "Float", "in_list_view": 1, "label": "Quantité reçue", "read_only": 1},
  {"fieldname": "stock_qty", "fieldtype": "Float", "label": "Quantité en stock", "read_only": 1},
  {"fieldname": "base_net_amount", "fieldtype": "Currency", "in_list_view": 1, "label": "Valeur (devise société)", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "poids_kg", "fieldtype": "Float", "label": "Poids (kg)", "read_only": 1},
  {"fieldname": "volume_m3", "fieldtype": "Float", "label": "Volume (m³)", "precision": "6", "read_only": 1}
 ],
 "index_web_pages_for_search": 1,
 "istable": 1,
 "links": [],
 "modified": "2026-11-27 09:00:00",
 "modified_by": "Administrator",
 "module": "Trade Import",
 "name": "Dossier Importation Reception",
 "owner": "Administrator",
 "permissions": [],
 "sort_field": "modified",
 "sort_order": "DESC",
 "states": []
}
```

`dossier_importation_reception.py`:

```python
from frappe.model.document import Document


class DossierImportationReception(Document):
	pass
```

In `dossier_importation.json`: append to `field_order`, after `"articles"`: `"section_receptions", "receptions"`, and append to `fields`:

```json
  {"fieldname": "section_receptions", "fieldtype": "Section Break", "label": "Réceptions"},
  {"fieldname": "receptions", "fieldtype": "Table", "label": "Lignes reçues", "options": "Dossier Importation Reception", "read_only": 1},
```

- [ ] **Step 4: Rebuild the rows in `refresh_from_receipts`** (`receipts.py`)

In the query, also select `item.name.as_("receipt_item")`, `item.item_code`, `item.stock_qty`, `item.base_net_amount`. After the `received` dict is built and before the loop over `doc.articles`, rebuild the child rows from it. The existing loop over `doc.articles` keeps setting `received_qty`, `purchase_receipt` and `exchange_rate`. Add, inside that loop after `exchange_rate` is set:

```python
		share_base = flt(row.stock_qty)
		for entry in entries:
			share = flt(entry.stock_qty) / share_base if share_base else 0
			doc.append(
				"receptions",
				{
					"purchase_order_item": row.purchase_order_item,
					"purchase_receipt": entry.receipt,
					"purchase_receipt_item": entry.receipt_item,
					"item_code": entry.item_code,
					"qty": entry.qty,
					"stock_qty": entry.stock_qty,
					"base_net_amount": entry.base_net_amount,
					"poids_kg": flt(flt(row.poids_kg) * share, 3),
					"volume_m3": flt(flt(row.volume_m3) * share, 6),
				},
			)
```

and, immediately before that loop, `doc.set("receptions", [])`.

- [ ] **Step 5: Value a line from its receipt rows** (`lines.py`, `prepare_lines`)

Right after `row.valeur_mad = flt(row.amount * row.exchange_rate, row.precision("valeur_mad"))` add:

```python
		received_rows = [r for r in doc.get("receptions") or [] if r.purchase_order_item == row.purchase_order_item]
		if received_rows:
			# What ERPNext booked for the received lots, plus the part still to come at the line's price.
			received_value = sum(flt(r.base_net_amount) for r in received_rows)
			still_to_come = max(flt(row.qty) - flt(row.received_qty), 0)
			row.valeur_mad = flt(
				received_value + still_to_come * flt(row.rate) * flt(row.exchange_rate),
				row.precision("valeur_mad"),
			)
```

- [ ] **Step 6: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
```
Expected: PASS, including the 5 new tests and every earlier one (an earlier test that asserts `valeur_mad` after a receipt keeps passing because one lot at one rate gives the same value). If an earlier assertion about `valeur_mad` changes by a few centimes, report it rather than editing it.

- [ ] **Step 7: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): one row per received item, line value from the receipts

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Cost types and the two Custom Fields

**Files:**
- Create: `trade_import/trade_import/doctype/type_frais_importation/{__init__.py,type_frais_importation.json,type_frais_importation.py}`, `trade_import/fixtures/type_frais_importation.json`
- Modify: `trade_import/fixtures/custom_field.json`, `trade_import/hooks.py` (fixtures)
- Test: `trade_import/tests/test_dossier_costs.py` (new)

**Interfaces:**
- Produces: DocType `Type Frais Importation` (name = `nom`, field `methode_par_defaut`); Custom Fields `Purchase Invoice Item-type_frais_importation` (Link) and `Landed Cost Voucher-dossier_importation` (Link). The nine shipped records exist after migrate.

- [ ] **Step 1: Write the failing tests** — create `tests/test_dossier_costs.py`:

```python
import frappe
from frappe.tests import IntegrationTestCase

SHIPPED = {
	"Fret international": "Poids",
	"Assurance": "Valeur",
	"Droits de douane": "Valeur",
	"Transit / dédouanement": "Valeur",
	"Magasinage / frais de port": "Volume",
	"Transport local": "Poids",
	"Frais bancaires": "Valeur",
	"Commission": "Valeur",
	"Autre": "Valeur",
}


class TestCostTypes(IntegrationTestCase):
	def test_the_shipped_cost_types_exist_with_their_default_method(self):
		for name, method in SHIPPED.items():
			self.assertEqual(
				frappe.db.get_value("Type Frais Importation", name, "methode_par_defaut"), method, name
			)

	def test_invoice_lines_and_vouchers_can_point_to_cost_types_and_dossiers(self):
		line_field = frappe.get_meta("Purchase Invoice Item").get_field("type_frais_importation")
		self.assertEqual(line_field.options, "Type Frais Importation")
		voucher_field = frappe.get_meta("Landed Cost Voucher").get_field("dossier_importation")
		self.assertEqual(voucher_field.options, "Dossier Importation")
```

- [ ] **Step 2: Run to confirm failure**

Run `trade_import.tests.test_dossier_costs` on `generic.localhost`. Expected: FAIL (DocType not found).

- [ ] **Step 3: Create the DocType**

`type_frais_importation.json`:

```json
{
 "actions": [],
 "autoname": "field:nom",
 "creation": "2026-11-27 09:00:00",
 "doctype": "DocType",
 "engine": "InnoDB",
 "field_order": ["nom", "methode_par_defaut", "description"],
 "fields": [
  {"fieldname": "nom", "fieldtype": "Data", "in_list_view": 1, "label": "Nom", "reqd": 1, "unique": 1},
  {"default": "Valeur", "fieldname": "methode_par_defaut", "fieldtype": "Select", "in_list_view": 1, "label": "Méthode de répartition par défaut", "options": "Valeur\nQuantité\nPoids\nVolume\nPourcentage\nMontant manuel", "reqd": 1},
  {"fieldname": "description", "fieldtype": "Small Text", "label": "Description"}
 ],
 "index_web_pages_for_search": 1,
 "links": [],
 "modified": "2026-11-27 09:00:00",
 "modified_by": "Administrator",
 "module": "Trade Import",
 "name": "Type Frais Importation",
 "owner": "Administrator",
 "permissions": [
  {"create": 1, "delete": 1, "email": 1, "print": 1, "read": 1, "report": 1, "role": "System Manager", "share": 1, "write": 1},
  {"create": 1, "email": 1, "print": 1, "read": 1, "report": 1, "role": "Purchase Manager", "share": 1, "write": 1},
  {"read": 1, "report": 1, "role": "Purchase User"}
 ],
 "sort_field": "modified",
 "sort_order": "ASC",
 "states": [],
 "title_field": "nom"
}
```

`type_frais_importation.py`:

```python
from frappe.model.document import Document


class TypeFraisImportation(Document):
	pass
```

- [ ] **Step 4: Fixtures**

`trade_import/fixtures/type_frais_importation.json`:

```json
[
 {"doctype": "Type Frais Importation", "name": "Fret international", "nom": "Fret international", "methode_par_defaut": "Poids"},
 {"doctype": "Type Frais Importation", "name": "Assurance", "nom": "Assurance", "methode_par_defaut": "Valeur"},
 {"doctype": "Type Frais Importation", "name": "Droits de douane", "nom": "Droits de douane", "methode_par_defaut": "Valeur"},
 {"doctype": "Type Frais Importation", "name": "Transit / dédouanement", "nom": "Transit / dédouanement", "methode_par_defaut": "Valeur"},
 {"doctype": "Type Frais Importation", "name": "Magasinage / frais de port", "nom": "Magasinage / frais de port", "methode_par_defaut": "Volume"},
 {"doctype": "Type Frais Importation", "name": "Transport local", "nom": "Transport local", "methode_par_defaut": "Poids"},
 {"doctype": "Type Frais Importation", "name": "Frais bancaires", "nom": "Frais bancaires", "methode_par_defaut": "Valeur"},
 {"doctype": "Type Frais Importation", "name": "Commission", "nom": "Commission", "methode_par_defaut": "Valeur"},
 {"doctype": "Type Frais Importation", "name": "Autre", "nom": "Autre", "methode_par_defaut": "Valeur"}
]
```

Append to `custom_field.json` (inside the array, after the existing five entries; mind the comma):

```json
 {"doctype": "Custom Field", "name": "Purchase Invoice Item-type_frais_importation", "dt": "Purchase Invoice Item", "module": "Trade Import", "fieldname": "type_frais_importation", "fieldtype": "Link", "label": "Type de frais d'importation", "options": "Type Frais Importation", "insert_after": "item_name", "description": "Renseigné sur une facture de frais d'un dossier d'importation."},
 {"doctype": "Custom Field", "name": "Landed Cost Voucher-dossier_importation", "dt": "Landed Cost Voucher", "module": "Trade Import", "fieldname": "dossier_importation", "fieldtype": "Link", "label": "Dossier d'importation", "options": "Dossier Importation", "insert_after": "company", "read_only": 1, "allow_on_submit": 1, "in_standard_filter": 1, "no_copy": 1, "search_index": 1}
```

In `hooks.py`, extend the `fixtures` list: add the two names to the Custom Field name list (`"Purchase Invoice Item-type_frais_importation"`, `"Landed Cost Voucher-dossier_importation"`) and add a second fixture entry:

```python
(
	{
		"dt": "Type Frais Importation",
		"filters": [
			[
				"name",
				"in",
				[
					"Fret international",
					"Assurance",
					"Droits de douane",
					"Transit / dédouanement",
					"Magasinage / frais de port",
					"Transport local",
					"Frais bancaires",
					"Commission",
					"Autre",
				],
			]
		],
	},
)
```

- [ ] **Step 5: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
```
Expected: PASS (2 tests). Also run `bench --site generic.localhost export-fixtures --app trade_import` and read the diff: it may add export metadata but must keep the same records; keep the exported files.

- [ ] **Step 6: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): cost types, cost type link on invoice lines, voucher link

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Cost lines on the Dossier

**Files:**
- Create: `trade_import/trade_import/doctype/dossier_importation_frais/{__init__.py,dossier_importation_frais.json,dossier_importation_frais.py}`, `trade_import/dossier/costs.py`
- Modify: `trade_import/trade_import/doctype/dossier_importation/dossier_importation.json`, `dossier_importation.py`
- Test: `trade_import/tests/test_dossier_costs.py` (append)

**Interfaces:**
- Consumes: the method constants in `rules`.
- Produces: `Dossier.frais` rows with `type_frais`, `methode`, `montant_estime`, `montant_reel`, `ecart`, `montant_comptabilise`, `repartition`; Dossier fields `total_frais_estime`, `total_frais_reel`, `pourcentage_frais`, `couts_finalises`; `costs.prepare_costs(doc)`.

- [ ] **Step 1: Write the failing tests** (append to `test_dossier_costs.py`; `DossierTestCase` comes from `test_dossier_importation`)

```python
from frappe.utils import flt

from trade_import.tests.test_dossier_importation import DossierTestCase


class TestCostLines(DossierTestCase):
	def cost_dossier(self, *costs):
		"""A Dossier with one order line (100 x 2.5 EUR at 10.8 = 2700) and the given (type, method, estimate) lines."""
		order = self.order()
		dossier = self.dossier()
		from trade_import.dossier import api

		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		for type_frais, methode, estimate in costs:
			dossier.append(
				"frais", {"type_frais": type_frais, "methode": methode, "montant_estime": estimate}
			)
		dossier.save()
		return dossier

	def test_totals_and_percentage_of_goods_value(self):
		dossier = self.cost_dossier(("Fret international", "Poids", 400), ("Assurance", "Valeur", 50))
		self.assertEqual(flt(dossier.total_frais_estime), 450)
		self.assertEqual(flt(dossier.total_frais_reel), 0)
		self.assertAlmostEqual(flt(dossier.pourcentage_frais), 450 / 2700 * 100, places=2)

	def test_the_gap_is_actual_minus_estimate(self):
		dossier = self.cost_dossier(("Assurance", "Valeur", 50))
		dossier.frais[0].montant_reel = 62.5
		dossier.save()
		self.assertEqual(flt(dossier.frais[0].ecart), 12.5)

	def test_a_cost_type_appears_once(self):
		with self.assertRaisesRegex(frappe.ValidationError, "une seule fois"):
			self.cost_dossier(("Assurance", "Valeur", 50), ("Assurance", "Quantité", 10))

	def test_an_estimate_cannot_be_negative(self):
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			self.cost_dossier(("Assurance", "Valeur", -5))

	def test_the_method_defaults_to_the_cost_type_default(self):
		order = self.order()
		dossier = self.dossier()
		from trade_import.dossier import api

		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.append("frais", {"type_frais": "Fret international"})
		dossier.save()
		self.assertEqual(dossier.frais[0].methode, "Poids")
```

- [ ] **Step 2: Run to confirm failure**

Expected: ERROR (`frais` is not a field).

- [ ] **Step 3: Create the child DocType**

`dossier_importation_frais.json`:

```json
{
 "actions": [],
 "creation": "2026-11-27 09:00:00",
 "doctype": "DocType",
 "editable_grid": 1,
 "engine": "InnoDB",
 "field_order": ["type_frais", "methode", "montant_estime", "montant_reel", "ecart", "montant_comptabilise", "repartition"],
 "fields": [
  {"fieldname": "type_frais", "fieldtype": "Link", "in_list_view": 1, "label": "Type de frais", "options": "Type Frais Importation", "reqd": 1},
  {"fieldname": "methode", "fieldtype": "Select", "in_list_view": 1, "label": "Répartition", "options": "\nValeur\nQuantité\nPoids\nVolume\nPourcentage\nMontant manuel"},
  {"default": "0", "fieldname": "montant_estime", "fieldtype": "Currency", "in_list_view": 1, "label": "Estimé", "options": "Company:company:default_currency"},
  {"default": "0", "fieldname": "montant_reel", "fieldtype": "Currency", "in_list_view": 1, "label": "Réel", "options": "Company:company:default_currency", "read_only": 1},
  {"default": "0", "fieldname": "ecart", "fieldtype": "Currency", "in_list_view": 1, "label": "Écart", "options": "Company:company:default_currency", "read_only": 1},
  {"default": "0", "fieldname": "montant_comptabilise", "fieldtype": "Currency", "label": "Comptabilisé", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "repartition", "fieldtype": "Long Text", "hidden": 1, "label": "Répartition (JSON)"}
 ],
 "index_web_pages_for_search": 1,
 "istable": 1,
 "links": [],
 "modified": "2026-11-27 09:00:00",
 "modified_by": "Administrator",
 "module": "Trade Import",
 "name": "Dossier Importation Frais",
 "owner": "Administrator",
 "permissions": [],
 "sort_field": "modified",
 "sort_order": "DESC",
 "states": []
}
```

`dossier_importation_frais.py`:

```python
from frappe.model.document import Document


class DossierImportationFrais(Document):
	pass
```

In `dossier_importation.json` append to `field_order` at the end: `"tab_couts", "frais", "section_totaux_frais", "total_frais_estime", "total_frais_reel", "column_break_frais", "pourcentage_frais", "couts_finalises"` and to `fields`:

```json
  {"fieldname": "tab_couts", "fieldtype": "Tab Break", "label": "Coûts"},
  {"fieldname": "frais", "fieldtype": "Table", "label": "Frais d'importation", "options": "Dossier Importation Frais"},
  {"fieldname": "section_totaux_frais", "fieldtype": "Section Break", "label": "Totaux des frais"},
  {"fieldname": "total_frais_estime", "fieldtype": "Currency", "label": "Frais estimés", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "total_frais_reel", "fieldtype": "Currency", "label": "Frais réels", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "column_break_frais", "fieldtype": "Column Break"},
  {"fieldname": "pourcentage_frais", "fieldtype": "Percent", "label": "Frais / valeur des marchandises (%)", "read_only": 1},
  {"default": "0", "fieldname": "couts_finalises", "fieldtype": "Check", "hidden": 1, "label": "Coûts finalisés", "no_copy": 1, "read_only": 1}
```

- [ ] **Step 4: Write `trade_import/dossier/costs.py`**

```python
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
	doc.pourcentage_frais = flt(doc.total_frais_reel / goods * 100, 2) if goods else 0
```

Add the method constants to `rules.py` (Interfaces block) if Task 1 did not already, and make `prepare_costs` run in `DossierImportation.validate` after `lines.set_totals(self)` and before the status line:

```python
from trade_import.dossier import costs, lines
...
		lines.set_totals(self)
		costs.prepare_costs(self)
		self.status = lines.status_of(self)
```

- [ ] **Step 5: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
```
Expected: PASS (7 tests in the costs module so far; the PR 1 module unchanged).

- [ ] **Step 6: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): cost lines on the Dossier with estimates, gaps and totals

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Cost invoices feed the actual amounts

**Files:**
- Modify: `trade_import/dossier/costs.py`, `trade_import/dossier/rules.py` (`compute_status` gains `finalised`), `trade_import/dossier/lines.py` (`status_of`), `trade_import/hooks.py`, `trade_import/tests/test_dossier_flow.py` (status tests)
- Test: `trade_import/tests/test_dossier_costs.py` (append `TestCostInvoices`)

**Interfaces:**
- Consumes: `prepare_costs`, `refresh_from_receipts` pattern (the `from_linked_document` flag).
- Produces: `costs.refresh_costs(dossier, ignore_invoice=None)`, `costs.invoice_validate`, `costs.invoice_on_submit`, `costs.invoice_on_cancel`; `compute_status(has_lines, departed, arrived, all_received, finalised, current)`; `Dossier.couts_finalises` maintained by `refresh_costs`.

- [ ] **Step 1: Write the failing tests**

In `test_dossier_flow.py` change `TestComputeStatus.status` helper to pass `finalised`:

```python
def status(
	self, has_lines=True, departed=False, arrived=False, all_received=False, finalised=False, current=None
):
	return rules.compute_status(has_lines, departed, arrived, all_received, finalised, current)
```

replace `test_later_statuses_are_kept` with:

```python
def test_finalised_follows_the_flag_and_needs_the_goods_received(self):
	self.assertEqual(self.status(all_received=True, finalised=True), rules.STATUS_FINALISED)
	self.assertEqual(self.status(all_received=False, finalised=True), rules.STATUS_ORDERED)


def test_closed_is_kept(self):
	self.assertEqual(
		self.status(all_received=True, finalised=False, current=rules.STATUS_CLOSED), rules.STATUS_CLOSED
	)
	self.assertEqual(self.status(has_lines=False, current=rules.STATUS_CLOSED), rules.STATUS_CLOSED)


def test_a_dossier_that_was_finalised_goes_back_when_a_late_invoice_arrives(self):
	self.assertEqual(
		self.status(all_received=True, finalised=False, current=rules.STATUS_FINALISED), rules.STATUS_RECEIVED
	)
```

Append to `test_dossier_costs.py`:

```python
class CostTestCase(DossierTestCase):
	def setUp(self):
		super().setUp()
		self.forwarder = make_supplier("_Test DI Forwarder", self.company_currency)
		if not frappe.db.exists("Item", "_Test DI Freight"):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": "_Test DI Freight",
					"item_name": "_Test DI Freight",
					"item_group": frappe.db.get_value("Item", self.item_code, "item_group"),
					"stock_uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)

	def received_dossier(self, qty=100):
		"""A Dossier with one order line fully received (100 x 2.5 EUR at 10.8)."""
		from trade_import.dossier import api

		order = self.order(qty=qty)
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		receipt.submit()
		dossier.reload()
		return dossier

	def cost_invoice(self, dossier, *lines, submit=True, **fields):
		"""A cost invoice from the forwarder: lines are (cost type, amount)."""
		cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		expense = frappe.get_cached_value("Company", self.company, "default_expense_account")
		invoice = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"supplier": self.forwarder,
				"company": self.company,
				"bill_no": "_TEST-DI",
				"dossier_importation": dossier.name if dossier else None,
				"items": [
					{
						"item_code": "_Test DI Freight",
						"qty": 1,
						"rate": amount,
						"expense_account": expense,
						"cost_center": cost_center,
						"type_frais_importation": type_frais,
					}
					for type_frais, amount in lines
				],
				**fields,
			}
		).insert()
		if submit:
			invoice.submit()
		return invoice


class TestCostInvoices(CostTestCase):
	def test_a_submitted_cost_invoice_sets_the_actual_amount_and_adds_the_line(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400), ("Assurance", 30))
		dossier.reload()
		rows = {r.type_frais: r for r in dossier.frais}
		self.assertEqual(flt(rows["Fret international"].montant_reel), 400)
		self.assertEqual(rows["Fret international"].methode, "Poids")  # the type's default
		self.assertEqual(flt(rows["Assurance"].montant_reel), 30)
		self.assertEqual(flt(dossier.total_frais_reel), 430)

	def test_several_invoices_add_up_and_a_cancel_takes_one_away(self):
		dossier = self.received_dossier()
		first = self.cost_invoice(dossier, ("Assurance", 30))
		self.cost_invoice(dossier, ("Assurance", 20))
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 50)
		first.cancel()
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 20)

	def test_an_estimate_is_kept_next_to_the_actual(self):
		dossier = self.received_dossier()
		dossier.append("frais", {"type_frais": "Assurance", "methode": "Valeur", "montant_estime": 25})
		dossier.save()
		self.cost_invoice(dossier, ("Assurance", 30))
		dossier.reload()
		self.assertEqual(
			(
				flt(dossier.frais[0].montant_estime),
				flt(dossier.frais[0].montant_reel),
				flt(dossier.frais[0].ecart),
			),
			(25, 30, 5),
		)

	def test_a_draft_invoice_does_not_count(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Assurance", 30), submit=False)
		dossier.reload()
		self.assertEqual(len(dossier.frais), 0)

	def test_a_cost_line_needs_a_dossier(self):
		with self.assertRaisesRegex(frappe.ValidationError, "dossier"):
			self.cost_invoice(None, ("Assurance", 30))

	def test_the_dossier_must_be_of_the_same_company(self):
		other = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "_Test DI Other",
				"abbr": "TDO",
				"default_currency": self.company_currency,
				"country": frappe.db.get_value("Company", self.company, "country"),
			}
		).insert(ignore_permissions=True)
		dossier = frappe.get_doc({"doctype": "Dossier Importation", "company": other.name}).insert()
		with self.assertRaisesRegex(frappe.ValidationError, "société"):
			self.cost_invoice(dossier, ("Assurance", 30))

	def test_a_stock_invoice_cannot_carry_cost_lines(self):
		dossier = self.received_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "stock"):
			self.cost_invoice(dossier, ("Assurance", 30), update_stock=1)

	def test_an_invoice_without_cost_lines_is_left_alone(self):
		dossier = self.received_dossier()
		self.cost_invoice(dossier, (None, 30))
		dossier.reload()
		self.assertEqual(len(dossier.frais), 0)
```

Also add `from trade_import.tests.test_dossier_importation import DossierTestCase, make_supplier` at the top of the file (replacing the single import added in Task 4).

- [ ] **Step 2: Run to confirm failure**

Run `test_dossier_flow` (`compute_status` takes 5 arguments) and `test_dossier_costs`. Expected: errors.

- [ ] **Step 3: Update `compute_status`** (`rules.py`) and `status_of` (`lines.py`)

```python
def compute_status(
	has_lines: bool,
	departed: bool,
	arrived: bool,
	all_received: bool,
	finalised: bool,
	current: str | None,
) -> str:
	"""The status the dates, receipts and cost vouchers give. A closed Dossier keeps its status."""
	if current == STATUS_CLOSED:
		return current
	if all_received and has_lines:
		return STATUS_FINALISED if finalised else STATUS_RECEIVED
	if arrived:
		return STATUS_IN_CUSTOMS
	if departed:
		return STATUS_IN_TRANSIT
	return STATUS_ORDERED if has_lines else STATUS_DRAFT
```

(delete `_LATER_STATUSES`), and in `lines.status_of` pass `bool(doc.couts_finalises)` before `doc.status`:

```python
	return rules.compute_status(
		bool(rows),
		bool(doc.date_depart_reelle),
		bool(doc.date_arrivee_reelle),
		all_received,
		bool(doc.couts_finalises),
		doc.status,
	)
```

- [ ] **Step 4: Write the cost invoice logic** (append to `costs.py`)

```python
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
	return query.run(as_dict=True)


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
		if flt(entry.claimed) > 0:
			posted[entry.type_frais] = posted.get(entry.type_frais, 0) + flt(entry.base_net_amount)
	rows = {row.type_frais: row for row in doc.frais}
	for type_frais in actual:
		if type_frais not in rows:
			rows[type_frais] = doc.append("frais", {"type_frais": type_frais})
	for type_frais, row in rows.items():
		row.montant_reel = flt(actual.get(type_frais, 0), row.precision("montant_reel"))
		row.montant_comptabilise = flt(posted.get(type_frais, 0), row.precision("montant_comptabilise"))
	has_voucher = bool(
		frappe.db.exists("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 1})
	)
	unclaimed = any(flt(entry.claimed) <= 0 for entry in cost_lines)
	doc.couts_finalises = 1 if has_voucher and not unclaimed else 0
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
```

- [ ] **Step 5: Register the hooks** (`hooks.py`)

The Purchase Invoice entry exists with `validate: link_purchase_document` (from PR 1). Change it to:

```python
	"Purchase Invoice": {
		"validate": [
			"trade_import.dossier.receipts.link_purchase_document",
			"trade_import.dossier.costs.invoice_validate",
		],
		"on_submit": "trade_import.dossier.costs.invoice_on_submit",
		"on_cancel": "trade_import.dossier.costs.invoice_on_cancel",
	},
```

If the Purchase Invoice entry already has other handlers (for example stock_comptable), keep them in the lists in their current order and add these after.

- [ ] **Step 6: Run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_flow'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
```
Expected: PASS. Note that `test_a_stock_invoice_cannot_carry_cost_lines` may be refused earlier by ERPNext (a stock invoice needs warehouses); if the message differs, make the invoice valid for ERPNext (set a `warehouse` on the line and use the stock item) so that our check is the one that fires, and keep the regex.

- [ ] **Step 7: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): cost invoices feed the actual amounts, finalised status is computed

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 6: The split engine

**Files:**
- Create: `trade_import/dossier/split.py`
- Test: `trade_import/tests/test_dossier_split.py`

**Interfaces:**
- Produces: `SplitError`, `split_amount(rows, amount, method, precision, repartition=None) -> dict[str, float]` exactly as in the Interfaces block.

- [ ] **Step 1: Write the failing tests** — `tests/test_dossier_split.py`:

```python
from frappe.tests import UnitTestCase

from trade_import.dossier.split import SplitError, split_amount

ROWS = [
	{"key": "a", "valeur": 2700.0, "quantite": 100.0, "poids": 200.0, "volume": 1.0},
	{"key": "b", "valeur": 900.0, "quantite": 100.0, "poids": 50.0, "volume": 3.0},
	{"key": "c", "valeur": 400.0, "quantite": 50.0, "poids": 50.0, "volume": 1.0},
]


class TestSplitAmount(UnitTestCase):
	def test_by_value(self):
		shares = split_amount(ROWS, 400, "Valeur", 2)
		self.assertEqual(shares, {"a": 270.0, "b": 90.0, "c": 40.0})

	def test_by_quantity_weight_and_volume(self):
		self.assertEqual(split_amount(ROWS, 250, "Quantité", 2), {"a": 100.0, "b": 100.0, "c": 50.0})
		self.assertEqual(split_amount(ROWS, 300, "Poids", 2), {"a": 200.0, "b": 50.0, "c": 50.0})
		self.assertEqual(split_amount(ROWS, 500, "Volume", 2), {"a": 100.0, "b": 300.0, "c": 100.0})

	def test_shares_add_up_to_the_amount_exactly(self):
		rows = [{"key": k, "valeur": 1.0, "quantite": 1, "poids": 1, "volume": 1} for k in "abc"]
		shares = split_amount(rows, 100, "Valeur", 2)  # 33.33 x 3 = 99.99
		self.assertEqual(round(sum(shares.values()), 2), 100.0)
		self.assertEqual(sorted(shares.values()), [33.33, 33.33, 33.34])

	def test_the_leftover_goes_to_the_row_with_the_largest_basis(self):
		rows = [
			{"key": "small", "valeur": 1.0, "quantite": 1, "poids": 1, "volume": 1},
			{"key": "big", "valeur": 2.0, "quantite": 1, "poids": 1, "volume": 1},
		]
		shares = split_amount(rows, 100.01, "Valeur", 2)
		self.assertEqual(round(shares["small"] + shares["big"], 2), 100.01)
		self.assertEqual(shares["small"], 33.34)  # round(33.3367, 2); the leftover (0.01) went to "big"
		self.assertEqual(shares["big"], 66.67)

	def test_a_negative_amount_splits_with_the_same_proportions(self):
		self.assertEqual(split_amount(ROWS, -400, "Valeur", 2), {"a": -270.0, "b": -90.0, "c": -40.0})

	def test_percentages(self):
		shares = split_amount(ROWS, 200, "Pourcentage", 2, {"a": 50, "b": 30, "c": 20})
		self.assertEqual(shares, {"a": 100.0, "b": 60.0, "c": 40.0})

	def test_percentages_must_add_up_to_100(self):
		with self.assertRaisesRegex(SplitError, "100"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 50, "b": 30, "c": 10})

	def test_manual_amounts_must_add_up_to_the_cost(self):
		self.assertEqual(
			split_amount(ROWS, 200, "Montant manuel", 2, {"a": 120, "b": 50, "c": 30}),
			{"a": 120.0, "b": 50.0, "c": 30.0},
		)
		with self.assertRaisesRegex(SplitError, "somme"):
			split_amount(ROWS, 200, "Montant manuel", 2, {"a": 120, "b": 50, "c": 20})

	def test_a_manual_or_percentage_split_must_name_every_row_and_only_them(self):
		with self.assertRaisesRegex(SplitError, "incomplète"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 60, "b": 40})
		with self.assertRaisesRegex(SplitError, "inconnue"):
			split_amount(ROWS, 200, "Pourcentage", 2, {"a": 50, "b": 30, "c": 10, "z": 10})
		with self.assertRaisesRegex(SplitError, "incomplète"):
			split_amount(ROWS, 200, "Montant manuel", 2, None)

	def test_a_zero_basis_total_is_refused(self):
		rows = [{"key": "a", "valeur": 100.0, "quantite": 1, "poids": 0.0, "volume": 0.0}]
		with self.assertRaisesRegex(SplitError, "poids"):
			split_amount(rows, 50, "Poids", 2)

	def test_a_negative_basis_is_refused(self):
		rows = [
			{"key": "a", "valeur": -5.0, "quantite": 1, "poids": 1, "volume": 1},
			{"key": "b", "valeur": 10.0, "quantite": 1, "poids": 1, "volume": 1},
		]
		with self.assertRaisesRegex(SplitError, "négative"):
			split_amount(rows, 50, "Valeur", 2)

	def test_no_rows_is_refused(self):
		with self.assertRaisesRegex(SplitError, "aucune ligne"):
			split_amount([], 50, "Valeur", 2)

	def test_an_unknown_method_is_refused(self):
		with self.assertRaisesRegex(SplitError, "méthode"):
			split_amount(ROWS, 50, "Au hasard", 2)

	def test_the_precision_is_respected(self):
		shares = split_amount(ROWS, 1, "Valeur", 3)
		self.assertEqual(round(sum(shares.values()), 3), 1.0)
		self.assertTrue(all(round(v, 3) == v for v in shares.values()))
```

- [ ] **Step 2: Run to confirm failure**

Run `trade_import.tests.test_dossier_split` on `generic.localhost`. Expected: ERROR (`No module named trade_import.dossier.split`).

- [ ] **Step 3: Write the engine** — `trade_import/dossier/split.py`:

```python
"""Spread one cost over the received items of a Dossier (CHW-106). Pure: no database, no frappe.

A row is {"key", "valeur", "quantite", "poids", "volume"}. The result maps each key to its share.
Shares are rounded to `precision` and always add up to the amount exactly: the leftover of the
rounding goes to the row with the largest basis (the first one on a tie).
"""

from trade_import.dossier.rules import (
	METHOD_MANUAL,
	METHOD_PERCENT,
	METHOD_QTY,
	METHOD_VALUE,
	METHOD_VOLUME,
	METHOD_WEIGHT,
)

_BASIS = {
	METHOD_VALUE: ("valeur", "valeur"),
	METHOD_QTY: ("quantite", "quantité"),
	METHOD_WEIGHT: ("poids", "poids"),
	METHOD_VOLUME: ("volume", "volume"),
}


class SplitError(Exception):
	"""The cost cannot be split with this method and these figures (the message is in French)."""


def split_amount(
	rows: list[dict],
	amount: float,
	method: str,
	precision: int,
	repartition: dict[str, float] | None = None,
) -> dict[str, float]:
	if not rows:
		raise SplitError("Aucune ligne reçue : il n'y a rien sur quoi répartir ce frais.")
	if method in _BASIS:
		return _by_basis(rows, amount, method, precision)
	if method in (METHOD_PERCENT, METHOD_MANUAL):
		return _by_repartition(rows, amount, method, precision, repartition)
	raise SplitError(f"Méthode de répartition inconnue : {method}.")


def _by_basis(rows, amount, method, precision):
	field, label = _BASIS[method]
	bases = {row["key"]: float(row[field] or 0) for row in rows}
	if any(basis < 0 for basis in bases.values()):
		raise SplitError(f"Base de répartition négative ({label}).")
	total = sum(bases.values())
	if not total:
		raise SplitError(
			f"La somme du {label} de toutes les lignes reçues est nulle : répartition impossible."
		)
	shares = {key: round(amount * basis / total, precision) for key, basis in bases.items()}
	return _settle(shares, bases, amount, precision)


def _by_repartition(rows, amount, method, precision, repartition):
	keys = [row["key"] for row in rows]
	if not repartition or set(keys) - set(repartition):
		raise SplitError("Répartition incomplète : chaque ligne reçue doit avoir sa part.")
	if set(repartition) - set(keys):
		raise SplitError("Répartition avec une ligne inconnue : mettez-la à jour.")
	values = {key: float(repartition[key] or 0) for key in keys}
	if method == METHOD_PERCENT:
		if abs(sum(values.values()) - 100) > 0.01:
			raise SplitError("Les pourcentages doivent faire 100 au total.")
		shares = {key: round(amount * value / 100, precision) for key, value in values.items()}
		return _settle(shares, values, amount, precision)
	if round(sum(values.values()), precision) != round(amount, precision):
		raise SplitError("La somme des montants saisis ne correspond pas au frais à répartir.")
	return {key: round(value, precision) for key, value in values.items()}


def _settle(shares, bases, amount, precision):
	"""Give the rounding leftover to the largest basis so the shares add up to the amount."""
	leftover = round(amount - sum(shares.values()), precision)
	if leftover:
		largest = max(bases, key=lambda key: abs(bases[key]))
		shares[largest] = round(shares[largest] + leftover, precision)
	return shares
```

- [ ] **Step 4: Run to confirm they pass**

Expected: PASS (14 tests). `max` returns the first of equal keys, which is the stated tie rule.

- [ ] **Step 5: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): pure engine that splits a cost over the received items

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Finaliser les coûts: the landed cost voucher

**Files:**
- Modify: `trade_import/dossier/costs.py` (append), `trade_import/dossier/api.py` (append), `trade_import/hooks.py` (Landed Cost Voucher events)
- Test: `trade_import/tests/test_dossier_costs.py` (append `TestVoucher`)

**Interfaces:**
- Consumes: `split.split_amount`, `costs.refresh_costs`, `costs._cost_lines`, `CostTestCase` helpers `received_dossier()` and `cost_invoice(...)` from Task 5.
- Produces: `costs.create_voucher(dossier) -> str`, `costs.voucher_on_submit`, `costs.voucher_on_cancel`, `api.finalise_costs(dossier)`, `api.close_dossier(dossier)`.

- [ ] **Step 1: Write the failing tests** (append to `test_dossier_costs.py`)

```python
from trade_import.dossier import api, costs


class TestVoucher(CostTestCase):
	def weighted_dossier(self):
		"""One line 100 x 2.5 EUR at 10.8 received (value 2700), 200 kg."""
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg", "volume_par_unite": 0.01}
		)
		return self.received_dossier()

	def test_the_voucher_carries_each_item_share_and_claims_the_invoices(self):
		dossier = self.weighted_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400), ("Droits de douane", 270))
		name = costs.create_voucher(dossier.name)
		voucher = frappe.get_doc("Landed Cost Voucher", name)
		self.assertEqual(voucher.docstatus, 0)
		self.assertEqual(voucher.dossier_importation, dossier.name)
		self.assertEqual(voucher.distribute_charges_based_on, "Distribute Manually")
		self.assertEqual(len(voucher.items), 1)
		self.assertEqual(flt(voucher.items[0].applicable_charges), 670)
		self.assertEqual(flt(voucher.total_taxes_and_charges), 670)
		self.assertEqual(
			{t.description: flt(t.amount) for t in voucher.taxes},
			{"Fret international": 400, "Droits de douane": 270},
		)
		self.assertEqual(
			[(v.vendor_invoice, flt(v.amount)) for v in voucher.vendor_invoices], [(invoice.name, 670)]
		)

	def test_two_items_are_split_by_each_costs_own_method(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg"})
		from trade_import.dossier import api as dossier_api

		dossier = self.dossier()
		a = self.order(qty=100, price=2.5)  # 2700 MAD, 100 kg
		dossier_api.add_order_lines(dossier.name, [a.items[0].name])
		b = self.order(
			supplier="_Test DI Supplier B", currency="USD", rate=9.9, qty=100, price=1.0
		)  # 990 MAD, 100 kg
		dossier_api.add_order_lines(dossier.name, [b.items[0].name])
		for name in dossier_api.create_receipts(dossier.name):
			frappe.get_doc("Purchase Receipt", name).submit()
		self.cost_invoice(dossier, ("Fret international", 200), ("Assurance", 36.9))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		by_item = sorted(voucher.items, key=lambda i: i.amount, reverse=True)
		# freight by weight: 100 / 100 kg -> 100 each; insurance by value: 2700 / 990 of 36.90 -> 27.00 and 9.90
		self.assertEqual([flt(i.applicable_charges) for i in by_item], [127.0, 109.9])

	def test_a_late_invoice_gets_a_second_voucher_for_itself_only(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		first = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		first.submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		late = self.cost_invoice(dossier, ("Fret international", 50))
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")  # a late invoice reopens it
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(second.total_taxes_and_charges), 50)
		self.assertEqual([v.vendor_invoice for v in second.vendor_invoices], [late.name])

	def test_submitting_the_voucher_finalises_the_dossier_and_values_the_stock(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400), ("Droits de douane", 270))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		self.assertEqual(dossier.couts_finalises, 1)
		rows = {r.type_frais: r for r in dossier.frais}
		self.assertEqual(flt(rows["Fret international"].montant_comptabilise), 400)
		receipt_item = dossier.receptions[0].purchase_receipt_item
		self.assertEqual(
			flt(frappe.db.get_value("Purchase Receipt Item", receipt_item, "landed_cost_voucher_amount")), 670
		)

	def test_cancelling_the_voucher_reopens_the_dossier(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		voucher.submit()
		voucher.cancel()
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")
		self.assertEqual(flt(dossier.frais[0].montant_comptabilise), 0)

	def test_finalising_needs_everything_received(self):
		order = self.order()
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		self.cost_invoice(dossier, ("Fret international", 400))
		with self.assertRaisesRegex(frappe.ValidationError, "reçues"):
			costs.create_voucher(dossier.name)

	def test_finalising_needs_a_cost_invoice_not_yet_claimed(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "facture de frais"):
			costs.create_voucher(dossier.name)

	def test_a_second_draft_voucher_is_refused(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		costs.create_voucher(dossier.name)
		with self.assertRaisesRegex(frappe.ValidationError, "brouillon"):
			costs.create_voucher(dossier.name)

	def test_a_percentage_split_uses_the_saved_repartition(self):
		dossier = self.weighted_dossier()
		self.cost_invoice(dossier, ("Assurance", 100))
		dossier.reload()
		row = dossier.frais[0]
		row.methode = "Pourcentage"
		row.repartition = frappe.as_json({dossier.receptions[0].purchase_receipt_item: 100})
		dossier.save()
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(voucher.items[0].applicable_charges), 100)

	def test_a_split_error_reaches_the_user_in_french(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 0})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))  # by weight, no weight known
		with self.assertRaisesRegex(frappe.ValidationError, "poids"):
			costs.create_voucher(dossier.name)

	def test_closing_needs_finalised_costs_and_no_draft(self):
		dossier = self.weighted_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "finalisés"):
			api.close_dossier(dossier.name)
		self.cost_invoice(dossier, ("Fret international", 400))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		with self.assertRaisesRegex(frappe.ValidationError, "finalisés"):
			api.close_dossier(dossier.name)
		voucher.submit()
		api.close_dossier(dossier.name)
		self.assertEqual(frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Clôturé")
```

- [ ] **Step 2: Run to confirm failure**

Expected: ERROR (`create_voucher` is not defined).

- [ ] **Step 3: Write `create_voucher` and the voucher hooks** (append to `costs.py`; add `import json` and `from trade_import.dossier import split` at the top)

```python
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
	unclaimed = [entry for entry in _cost_lines(dossier) if flt(entry.claimed) <= 0]
	if not unclaimed:
		frappe.throw(_("Aucune facture de frais à comptabiliser : toutes sont déjà prises en compte."))

	precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
	currency = frappe.get_cached_value("Company", doc.company, "default_currency")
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
	for entry in unclaimed:
		by_type[entry.type_frais] = by_type.get(entry.type_frais, 0) + flt(entry.base_net_amount)
	for type_frais, amount in by_type.items():
		cost_line = methods[type_frais]
		repartition = json.loads(cost_line.repartition) if cost_line.repartition else None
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
	by_charge: dict[tuple, float] = {}
	for entry in unclaimed:
		key = (entry.type_frais, entry.expense_account)
		by_charge[key] = by_charge.get(key, 0) + flt(entry.base_net_amount)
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
	by_invoice: dict[str, float] = {}
	for entry in unclaimed:
		by_invoice[entry.invoice] = by_invoice.get(entry.invoice, 0) + flt(entry.base_net_amount)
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
```

Notes for the implementer (not code to change): `refresh_costs` reads the voucher's effect through `Purchase Invoice.claimed_landed_cost_amount` and through `exists(... docstatus=1)`. When a voucher is cancelled, ERPNext resets the invoices' claimed amount itself in its own `on_cancel`; the Dossier hook runs after it. If the status assertion fails on cancel, check that the hook ran after ERPNext's `update_claimed_landed_cost` and that `exists(... docstatus=1)` no longer sees the cancelled voucher.

- [ ] **Step 4: Register the hooks** (`hooks.py`, new `doc_events` entry)

```python
	"Landed Cost Voucher": {
		"on_submit": "trade_import.dossier.costs.voucher_on_submit",
		"on_cancel": "trade_import.dossier.costs.voucher_on_cancel",
	},
```

- [ ] **Step 5: Add the two whitelisted functions** (append to `api.py`; add `from trade_import.dossier import costs, rules` to its imports)

```python
@frappe.whitelist()
def finalise_costs(dossier: str) -> str:
	"""Create the draft Landed Cost Voucher for the Dossier's unclaimed cost invoices."""
	return costs.create_voucher(dossier)


@frappe.whitelist()
def close_dossier(dossier: str) -> None:
	"""Close a Dossier whose costs are finalised and that has no draft document left."""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	drafts = [
		("Purchase Receipt", {"dossier_importation": dossier, "docstatus": 0}),
		("Purchase Invoice", {"dossier_importation": dossier, "docstatus": 0}),
		("Landed Cost Voucher", {"dossier_importation": dossier, "docstatus": 0}),
	]
	if doc.status != rules.STATUS_FINALISED or any(frappe.db.exists(dt, filters) for dt, filters in drafts):
		frappe.throw(
			_(
				"Les coûts doivent être finalisés et aucun document ne doit rester en brouillon pour clôturer le dossier."
			),
			title=_("Clôture impossible"),
		)
	doc.status = rules.STATUS_CLOSED
	doc.flags.from_linked_document = True
	doc.save()
```

(`close_dossier` sets the status directly; `compute_status` keeps `Clôturé` on later saves.)

- [ ] **Step 6: Run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
```
Expected: PASS. Likely adjustments, to fix in code and not in the test unless the cause is ERPNext's behaviour: (a) ERPNext may require `Purchase Receipt Item.cost_center`; the receipt items have one by default. (b) `voucher.insert()` calls `validate`, which recomputes `total_taxes_and_charges` and `validate_vendor_invoice_claims` (the claim must not exceed the invoice's `base_total`; our claim equals the sum of its cost lines, so it cannot exceed it). (c) The submit assertion on `landed_cost_voucher_amount` needs perpetual inventory off or on; both work, and the test company has it off. Report any ERPNext behaviour that differs from this plan.

- [ ] **Step 7: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): finalise the costs through a landed cost voucher

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 10: Cash costs (real costs with no invoice)

**Files:**
- Modify: `trade_import/fixtures/custom_field.json`, `trade_import/hooks.py`, `trade_import/dossier/costs.py`, `trade_import/dossier/api.py`, `trade_import/trade_import/doctype/dossier_importation/dossier_importation.js`
- Test: `trade_import/tests/test_dossier_costs.py` (append `TestCashCosts`)

**Interfaces:**
- Consumes: `costs._cost_lines`, `costs.refresh_costs`, `costs.create_voucher`, `costs.voucher_on_submit/on_cancel` (Tasks 5 and 7); `CostTestCase.received_dossier()` and `cost_invoice(...)`.
- Produces: `costs.create_cash_cost(...)`, the Journal Entry hooks, `api.add_cash_cost(...)`; `_cost_lines` now returns invoice lines AND cash entries with the same keys `type_frais`, `document`, `kind` ("invoice" or "cash"), `expense_account`, `base_net_amount`, `claimed`.

- [ ] **Step 1: Write the failing tests** (append to `test_dossier_costs.py`; add `import json` to its imports if missing)

```python
class TestCashCosts(CostTestCase):
	def cash(
		self,
		dossier,
		type_frais="Transport local",
		amount=150,
		description="Manutention au port, bon n° 12",
		justificatif="/files/recu-12.pdf",
	):
		return costs.create_cash_cost(dossier.name, type_frais, amount, description, justificatif)

	def test_a_cash_cost_is_a_submitted_cash_entry_linked_to_the_dossier(self):
		dossier = self.received_dossier()
		name = self.cash(dossier)
		entry = frappe.get_doc("Journal Entry", name)
		self.assertEqual(
			(entry.docstatus, entry.voucher_type, entry.dossier_importation), (1, "Cash Entry", dossier.name)
		)
		self.assertEqual(entry.type_frais_importation, "Transport local")
		self.assertEqual(entry.justificatif, "/files/recu-12.pdf")
		self.assertEqual(entry.user_remark, "Manutention au port, bon n° 12")
		self.assertEqual(flt(entry.total_debit), 150)
		credit = [a for a in entry.accounts if flt(a.credit) > 0][0]
		self.assertEqual(
			credit.account, frappe.get_cached_value("Company", self.company, "default_cash_account")
		)

	def test_it_sets_the_actual_amount_like_an_invoice(self):
		dossier = self.received_dossier()
		self.cash(dossier)
		self.cost_invoice(dossier, ("Transport local", 50))
		dossier.reload()
		row = dossier.frais[0]
		self.assertEqual(
			(row.type_frais, flt(row.montant_reel), row.methode), ("Transport local", 200, "Poids")
		)

	def test_what_is_needed_to_record_it(self):
		dossier = self.received_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "montant"):
			self.cash(dossier, amount=0)
		with self.assertRaisesRegex(frappe.ValidationError, "description"):
			self.cash(dossier, description="  ")
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			self.cash(dossier, justificatif="")

	def test_a_closed_dossier_takes_no_cash_cost(self):
		dossier = self.received_dossier()
		frappe.db.set_value("Dossier Importation", dossier.name, "status", "Clôturé")
		with self.assertRaisesRegex(frappe.ValidationError, "clôtur"):
			self.cash(dossier)

	def test_a_hand_made_entry_with_a_cost_type_needs_the_rules(self):
		dossier = self.received_dossier()
		cash = frappe.get_cached_value("Company", self.company, "default_cash_account")
		expense = frappe.get_cached_value("Company", self.company, "default_expense_account")
		cost_center = frappe.get_cached_value("Company", self.company, "cost_center")

		def entry(**fields):
			return frappe.get_doc(
				{
					"doctype": "Journal Entry",
					"voucher_type": "Cash Entry",
					"company": self.company,
					"posting_date": frappe.utils.nowdate(),
					"accounts": [
						{"account": expense, "debit_in_account_currency": 40, "cost_center": cost_center},
						{"account": cash, "credit_in_account_currency": 40, "cost_center": cost_center},
					],
					**fields,
				}
			)

		with self.assertRaisesRegex(frappe.ValidationError, "dossier"):
			entry(type_frais_importation="Autre", user_remark="x", justificatif="/files/x").insert()
		with self.assertRaisesRegex(frappe.ValidationError, "justificatif"):
			entry(type_frais_importation="Autre", dossier_importation=dossier.name, user_remark="x").insert()

	def test_the_voucher_includes_cash_costs_and_marks_them_when_submitted(self):
		dossier = self.received_dossier()
		invoice = self.cost_invoice(dossier, ("Fret international", 400))
		cash_entry = self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(voucher.total_taxes_and_charges), 550)
		self.assertEqual([v.vendor_invoice for v in voucher.vendor_invoices], [invoice.name])
		self.assertEqual(json.loads(voucher.entrees_especes), [cash_entry])
		self.assertEqual(flt(voucher.items[0].applicable_charges), 550)
		voucher.submit()
		self.assertEqual(frappe.db.get_value("Journal Entry", cash_entry, "couts_comptabilises"), 1)
		dossier.reload()
		self.assertEqual(dossier.status, "Coûts finalisés")
		voucher.cancel()
		self.assertEqual(frappe.db.get_value("Journal Entry", cash_entry, "couts_comptabilises"), 0)
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")

	def test_a_voucher_can_be_made_of_cash_costs_only(self):
		dossier = self.received_dossier()
		self.cash(dossier, "Transport local", 150)
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(len(voucher.vendor_invoices), 0)
		self.assertEqual(flt(voucher.total_taxes_and_charges), 150)

	def test_a_cash_entry_already_in_a_voucher_is_not_taken_again(self):
		dossier = self.received_dossier()
		self.cash(dossier, "Transport local", 150)
		first = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		first.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "facture de frais"):
			costs.create_voucher(dossier.name)
		self.cash(dossier, "Autre", 20, "Pourboire documenté")
		second = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual(flt(second.total_taxes_and_charges), 20)

	def test_cancelling_a_cash_entry_takes_it_out_of_the_actual_amount(self):
		dossier = self.received_dossier()
		name = self.cash(dossier, "Transport local", 150)
		frappe.get_doc("Journal Entry", name).cancel()
		dossier.reload()
		self.assertEqual(flt(dossier.frais[0].montant_reel), 0)

	def test_the_api_wrapper_checks_permission_and_returns_the_entry(self):
		dossier = self.received_dossier()
		name = api.add_cash_cost(
			dossier.name, "Autre", 30, "Frais de dossier documentés", "/files/recu-30.pdf"
		)
		self.assertEqual(frappe.db.get_value("Journal Entry", name, "dossier_importation"), dossier.name)
```

- [ ] **Step 2: Run to confirm failure**

Run `test_dossier_costs` on `generic.localhost`. Expected: FAIL/ERROR (`create_cash_cost` is not defined).

- [ ] **Step 3: Custom Fields and the fixtures hook**

Append to `custom_field.json` (inside the array; mind the commas):

```json
 {"doctype": "Custom Field", "name": "Journal Entry-dossier_importation", "dt": "Journal Entry", "module": "Trade Import", "fieldname": "dossier_importation", "fieldtype": "Link", "label": "Dossier d'importation", "options": "Dossier Importation", "insert_after": "company", "read_only": 1, "allow_on_submit": 1, "in_standard_filter": 1, "no_copy": 1, "search_index": 1},
 {"doctype": "Custom Field", "name": "Journal Entry-type_frais_importation", "dt": "Journal Entry", "module": "Trade Import", "fieldname": "type_frais_importation", "fieldtype": "Link", "label": "Type de frais d'importation", "options": "Type Frais Importation", "insert_after": "dossier_importation", "read_only": 1, "allow_on_submit": 1, "no_copy": 1},
 {"doctype": "Custom Field", "name": "Journal Entry-justificatif", "dt": "Journal Entry", "module": "Trade Import", "fieldname": "justificatif", "fieldtype": "Attach", "label": "Justificatif (reçu ou bon de caisse)", "insert_after": "type_frais_importation", "read_only": 1, "allow_on_submit": 1, "no_copy": 1},
 {"doctype": "Custom Field", "name": "Journal Entry-couts_comptabilises", "dt": "Journal Entry", "module": "Trade Import", "fieldname": "couts_comptabilises", "fieldtype": "Check", "label": "Pris en compte dans un bon de coût d'achat", "insert_after": "justificatif", "hidden": 1, "read_only": 1, "allow_on_submit": 1, "no_copy": 1},
 {"doctype": "Custom Field", "name": "Landed Cost Voucher-entrees_especes", "dt": "Landed Cost Voucher", "module": "Trade Import", "fieldname": "entrees_especes", "fieldtype": "Long Text", "label": "Frais en espèces pris en compte (JSON)", "insert_after": "dossier_importation", "hidden": 1, "read_only": 1, "allow_on_submit": 1, "no_copy": 1}
```

In `hooks.py` add the five names to the Custom Field name list of the `fixtures` entry, and add the Journal Entry events to `doc_events` (merge with an existing Journal Entry entry if there is one):

```python
	"Journal Entry": {
		"validate": "trade_import.dossier.costs.cash_entry_validate",
		"on_submit": "trade_import.dossier.costs.cash_entry_on_submit",
		"on_cancel": "trade_import.dossier.costs.cash_entry_on_cancel",
	},
```

- [ ] **Step 4: Change the cost code of Tasks 5 and 7, and add the cash code** (`costs.py`)

First, in `_cost_lines` (Task 5): rename the selected `line.parent.as_("invoice")` to `line.parent.as_("document")`, add `ConstantColumn("invoice").as_("kind")` to its select (`from pypika.terms import ConstantColumn`), and rename its `ignore_invoice` parameter to `ignore_document`. Update the callers: `refresh_costs(dossier, ignore_document=None)`, `invoice_on_cancel` (`ignore_document=doc.name`) and any test call that passes `ignore_invoice`. Rename the function itself to `_invoice_lines` and add the following, so that `_cost_lines` returns both kinds:

```python
def _cash_lines(dossier: str, ignore_document: str | None = None) -> list[frappe._dict]:
	"""Submitted cash entries of the Dossier, in company currency."""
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
			entry.couts_comptabilises.as_("claimed"),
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
	return query.run(as_dict=True)


def _cost_lines(dossier: str, ignore_document: str | None = None) -> list[frappe._dict]:
	"""Submitted cost invoice lines and cash entries of the Dossier, oldest first within each kind."""
	return _invoice_lines(dossier, ignore_document) + _cash_lines(dossier, ignore_document)
```

In `create_voucher` (Task 7): use `entry.document` where it used `entry.invoice`; build `by_invoice` only from entries with `kind == "invoice"`; collect `cash_entries = sorted({e.document for e in unclaimed if e.kind == "cash"})` and, before `voucher.insert()`, set `voucher.entrees_especes = json.dumps(cash_entries) if cash_entries else None`. The message when nothing is unclaimed becomes "Aucune facture de frais ou frais en espèces à comptabiliser : tout est déjà pris en compte." (it must still contain "facture de frais": the tests match that text).

Replace `voucher_on_submit` and `voucher_on_cancel` (Task 7) so that they mark or unmark the entries the voucher covered before refreshing the Dossier:

```python
def _mark_cash_entries(doc, value: int) -> None:
	for name in json.loads(doc.get("entrees_especes") or "[]"):
		frappe.db.set_value("Journal Entry", name, "couts_comptabilises", value, update_modified=False)


def voucher_on_submit(doc, method=None) -> None:
	_mark_cash_entries(doc, 1)
	_refresh_after_voucher(doc)


def voucher_on_cancel(doc, method=None) -> None:
	_mark_cash_entries(doc, 0)
	_refresh_after_voucher(doc)
```

Then add the cash cost code:

```python
def create_cash_cost(
	dossier: str,
	type_frais: str,
	amount: float,
	description: str,
	justificatif: str,
	posting_date: str | None = None,
) -> str:
	"""Record a real cost paid in cash, with no invoice, as a submitted Cash Entry of the Dossier."""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("write")
	if doc.status == rules.STATUS_CLOSED:
		frappe.throw(_("Le dossier est clôturé : on ne peut plus y ajouter de frais."))
	amount = flt(amount, frappe.get_precision("Journal Entry Account", "debit_in_account_currency"))
	if amount <= 0:
		frappe.throw(_("Le montant du frais doit être supérieur à zéro."))
	if not (description or "").strip():
		frappe.throw(_("Une description est nécessaire : qui a été payé, et pour quoi."))
	if not justificatif:
		frappe.throw(_("Joignez un justificatif : un reçu ou un bon de caisse signé."))
	cash = frappe.get_cached_value("Company", doc.company, "default_cash_account")
	expense = frappe.db.get_value(
		"Account",
		{"company": doc.company, "account_type": "Expenses Included In Valuation", "is_group": 0},
	) or frappe.get_cached_value("Company", doc.company, "default_expense_account")
	if not cash or not expense:
		frappe.throw(_("La société doit avoir un compte de caisse et un compte de charges par défaut."))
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
	entry.flags.ignore_permissions = True  # the user may write the Dossier without owning Journal Entries
	entry.insert()
	entry.submit()
	return entry.name


def cash_entry_validate(doc, method=None) -> None:
	"""A Journal Entry with a cost type is a cash cost of a Dossier: it must follow the rules."""
	if not doc.get("type_frais_importation"):
		return
	if not doc.get("dossier_importation"):
		frappe.throw(_("Un frais en espèces demande un dossier d'importation."), title=_("Dossier manquant"))
	if frappe.db.get_value("Dossier Importation", doc.dossier_importation, "company") != doc.company:
		frappe.throw(_("Le dossier appartient à une autre société."), title=_("Société différente"))
	if not doc.get("justificatif"):
		frappe.throw(_("Joignez un justificatif : un reçu ou un bon de caisse signé."))
	if not (doc.get("user_remark") or "").strip():
		frappe.throw(_("Une description est nécessaire : qui a été payé, et pour quoi."))
	if len([row for row in doc.accounts if flt(row.debit) > 0]) != 1:
		frappe.throw(_("Un frais en espèces a une seule ligne au débit : le compte de charge."))


def cash_entry_on_submit(doc, method=None) -> None:
	if doc.get("dossier_importation") and doc.get("type_frais_importation"):
		refresh_costs(doc.dossier_importation)


def cash_entry_on_cancel(doc, method=None) -> None:
	if doc.get("dossier_importation") and doc.get("type_frais_importation"):
		refresh_costs(doc.dossier_importation, ignore_document=doc.name)
```

(`rules` is already imported in `costs.py` from Task 4.) Append to `api.py`:

```python
@frappe.whitelist()
def add_cash_cost(
	dossier: str,
	type_frais: str,
	amount: float,
	description: str,
	justificatif: str,
	posting_date: str | None = None,
) -> str:
	"""Record a cost paid in cash, with a description and a receipt, on the Dossier."""
	return costs.create_cash_cost(dossier, type_frais, amount, description, justificatif, posting_date)
```

- [ ] **Step 5: The dialog** (`dossier_importation.js`)

In `refresh(frm)`, in the permitted block next to the other action buttons (same gating: write permission, status not "Clôturé"), add `frm.add_custom_button(__("Ajouter un frais en espèces"), () => save_first(frm, () => show_cash_dialog(frm)), group);` and append:

```javascript
function show_cash_dialog(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Frais payé en espèces"),
		fields: [
			{ fieldname: "type_frais", fieldtype: "Link", options: "Type Frais Importation", label: __("Type de frais"), reqd: 1 },
			{ fieldname: "amount", fieldtype: "Currency", label: __("Montant"), reqd: 1 },
			{ fieldname: "posting_date", fieldtype: "Date", label: __("Date"), default: frappe.datetime.get_today(), reqd: 1 },
			{ fieldname: "description", fieldtype: "Small Text", label: __("Qui a été payé, et pour quoi"), reqd: 1 },
			{ fieldname: "justificatif", fieldtype: "Attach", label: __("Justificatif (reçu ou bon de caisse signé)"), reqd: 1 },
		],
		primary_action_label: __("Enregistrer"),
		primary_action(values) {
			frappe.call({
				method: "trade_import.dossier.api.add_cash_cost",
				args: { dossier: frm.doc.name, ...values },
				freeze: true,
				callback: ({ message }) => {
					dialog.hide();
					frappe.show_alert({
						message: __("Frais enregistré : {0}", [frappe.utils.escape_html(message)]),
						indicator: "green",
					});
					frm.reload_doc();
				},
			});
		},
	});
	dialog.show();
}
```

`save_first(frm, next)` is the helper added in PR 1 (it saves a dirty form, then calls `next`).

- [ ] **Step 6: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
```
Expected: PASS. Likely adjustments, fixed in the code and not in the tests unless ERPNext's behaviour is the cause: a Cash Entry may demand fields the plain voucher type does not; the debit account line must not be a group; ERPNext's Journal Entry validation may refuse changes to the `allow_on_submit` fields after submit (they are set before submit here). Report any ERPNext behaviour that differs from this plan.

- [ ] **Step 7: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): cash costs without an invoice, recorded as cash entries

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 8: The Coûts tab: buttons and the split dialog

**Files:**
- Modify: `trade_import/trade_import/doctype/dossier_importation/dossier_importation.js`

**Interfaces:**
- Consumes: whitelisted `trade_import.dossier.api.finalise_costs`, `close_dossier`; Dossier fields `frais`, `receptions`, `status`.

- [ ] **Step 1: Add the actions and the dialog**

In `dossier_importation.js`, inside the `refresh(frm)` handler, after the existing buttons (keep the same gating: skip when the form is new, when the user cannot write, or when the status is "Clôturé"), add:

```javascript
		const received = (frm.doc.articles || []).length && (frm.doc.articles || []).every((row) => row.received_qty >= row.qty);
		const has_unposted = (frm.doc.frais || []).some((row) => row.montant_reel > row.montant_comptabilise);
		if (received && has_unposted) {
			frm.add_custom_button(__("Finaliser les coûts"), () => finalise_costs(frm), group);
		}
		if ((frm.doc.frais || []).some((row) => ["Pourcentage", "Montant manuel"].includes(row.methode))) {
			frm.add_custom_button(__("Définir la répartition"), () => show_split_dialog(frm), group);
		}
		if (frm.doc.status === "Coûts finalisés") {
			frm.add_custom_button(__("Clôturer le dossier"), () => close_dossier(frm), group);
		}
```

(`group` is the existing `__("Actions")` constant of that handler; if the gating was written as an early return, place these inside the same permitted block.)

Append the three functions to the file:

```javascript
function finalise_costs(frm) {
	save_first(frm, () => {
		frappe.call({
			method: "trade_import.dossier.api.finalise_costs",
			args: { dossier: frm.doc.name },
			freeze: true,
			callback: ({ message }) => {
				frappe.set_route("Form", "Landed Cost Voucher", message);
			},
		});
	});
}

function close_dossier(frm) {
	frappe.confirm(__("Clôturer ce dossier ? Cette étape ne se défait pas."), () => {
		frappe.call({
			method: "trade_import.dossier.api.close_dossier",
			args: { dossier: frm.doc.name },
			freeze: true,
			callback: () => frm.reload_doc(),
		});
	});
}

function show_split_dialog(frm) {
	const lines = (frm.doc.frais || []).filter((row) => ["Pourcentage", "Montant manuel"].includes(row.methode));
	const received = (frm.doc.receptions || []).map((row) => ({
		purchase_receipt_item: row.purchase_receipt_item,
		item_code: row.item_code,
		qty: row.qty,
		part: 0,
	}));
	if (!received.length) {
		frappe.msgprint(__("Aucune ligne reçue : réceptionnez d'abord les marchandises."));
		return;
	}
	const dialog = new frappe.ui.Dialog({
		title: __("Définir la répartition"),
		size: "large",
		fields: [
			{
				fieldname: "frais",
				fieldtype: "Select",
				label: __("Frais"),
				options: lines.map((row) => row.type_frais),
				default: lines[0].type_frais,
				reqd: 1,
				onchange() {
					const row = lines.find((r) => r.type_frais === dialog.get_value("frais"));
					const saved = row.repartition ? JSON.parse(row.repartition) : {};
					dialog.fields_dict.parts.df.data = received.map((r) => ({ ...r, part: saved[r.purchase_receipt_item] || 0 }));
					dialog.fields_dict.parts.grid.refresh();
				},
			},
			{
				fieldname: "parts",
				fieldtype: "Table",
				label: __("Parts par ligne reçue"),
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: true,
				data: received,
				fields: [
					{ fieldname: "item_code", fieldtype: "Link", options: "Item", label: __("Article"), in_list_view: 1, read_only: 1 },
					{ fieldname: "qty", fieldtype: "Float", label: __("Quantité"), in_list_view: 1, read_only: 1 },
					{ fieldname: "part", fieldtype: "Float", label: __("Part (% ou montant)"), in_list_view: 1 },
					{ fieldname: "purchase_receipt_item", fieldtype: "Data", hidden: 1 },
				],
			},
		],
		primary_action_label: __("Enregistrer"),
		primary_action(values) {
			const row = lines.find((r) => r.type_frais === values.frais);
			const parts = {};
			(dialog.fields_dict.parts.df.data || []).forEach((r) => {
				parts[r.purchase_receipt_item] = flt(r.part);
			});
			frappe.model.set_value(row.doctype, row.name, "repartition", JSON.stringify(parts));
			dialog.hide();
			frm.save();
		},
	});
	dialog.show();
	dialog.fields_dict.frais.df.onchange();
}
```

`save_first(frm, next)` is the helper added in PR 1 (it saves a dirty form, then calls `next`). If it has a different name in the file, use that name.

- [ ] **Step 2: Build and check the syntax**

```bash
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
$BENCH 'cd frappe-bench/apps/trade_import/trade_import/trade_import/doctype/dossier_importation && node --check dossier_importation.js'
```
Expected: no output from `node --check`. Run `pre-commit run --all-files` (prettier and eslint); fix what they report.

- [ ] **Step 3: Run the Python tests once**

`trade_import.tests.test_dossier_importation` and `test_dossier_costs` on `generic.localhost`. Expected: PASS.

- [ ] **Step 4: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): Coûts tab actions and split dialog

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

The controller checks this task by hand in the browser (a subagent cannot): seed a received Dossier and a cost invoice on `generic.localhost`, use "Finaliser les coûts", the percentage dialog and "Clôturer le dossier", then restore the site.

---

### Task 9: Verify, amend the spec, review and open the PR

**Files:**
- Modify: `docs/specs/2026-11-26-dossier-importation-design.md`

- [ ] **Step 1: Full runs**

```bash
$BENCH 'cd frappe-bench && for s in generic.localhost marone.localhost; do bench --site $s migrate && bench --site $s run-tests --app trade_import 2>&1 | grep -E "^(OK|Ran|FAILED)"; done'
$BENCH 'cd frappe-bench && bench --site marone.localhost mariadb -e "select count(*) from \`tabDossier Importation\`; select count(*) from \`tabLanded Cost Voucher\` where dossier_importation is not null; select count(*) from tabSupplier where name like \"_Test DI%\""'
```
Expected: `OK` on both sites; the three counts 0. (The full suite on `marone.localhost` runs the older stock-comptable tests too, which roll back.)

- [ ] **Step 2: Fixtures round trip**

`bench --site marone.localhost export-fixtures --app trade_import`, then `git status --short` and read the diff: the twelve Custom Fields and the nine cost types must be unchanged in content. Keep the exported formatting.

- [ ] **Step 3: Amend the spec**

In `docs/specs/2026-11-26-dossier-importation-design.md`:
- "Dossier Importation Frais": remove "keep the estimate" and the "Manual and percentage splits" bullet's `item row` wording; say splits are keyed by purchase receipt item.
- "Type de frais d'importation": the DocType is named `Type Frais Importation`.
- "Flow 4, Finaliser les coûts": replace the "Allowed when" and "Steps" with the invoice-based flow of the Decisions section above, and delete "Late costs" in favour of "a late invoice gets its own voucher".
- "Status": "Coûts finalisés" is computed (a submitted voucher and no unclaimed cost invoice); "Clôturé" is set by "Clôturer le dossier".
- Add under Data model: the `Dossier Importation Reception` table (one row per received item with its value, weight and volume share), and the line value rule (received lots at their booked value, the rest at the order price).
- "Delivery": PR 2 as built; PR 3 unchanged.

- [ ] **Step 4: Reviews**

Run the `frappe-reviewer` and the `accounting-checker` subagents on `git diff main...HEAD` (the checker on the voucher, the claim of cost invoices, the split rounding, and the effect on stock valuation). Fix every finding that is a defect, rerun Step 1, commit.

- [ ] **Step 5: Push and open the PR**

```bash
cd apps/trade_import
git add -A && git commit -m "docs(CHW-106): Dossier spec as built in PR 2

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
git push -u origin chw-106-pr2-costs
gh pr create --repo r0b0t007/trade_import --base main --title "CHW-106: Dossier Importation, costs and landed cost voucher (PR 2 of 3)" --body-file <description file>
```

The description lists what changed (the package split, receipt rows, cost lines, cost invoices, the split engine, "Finaliser les coûts", the status rules), what was verified (test counts on both sites, the browser check, no leftovers), what is not verified (CI on this branch), the decisions that differ from the spec, and what PR 3 brings (pricing, reports, role). End it with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Wait for green CI before merging.

---

## Self-review

**Spec coverage (PR 2 scope).**

| Spec item | Task |
| -- | -- |
| Cost types with default methods, shipped as fixtures | 3 |
| Cost lines: estimate, actual, gap, totals, % of goods value | 4 |
| Cost invoices with a cost type per line; actual amounts from submitted invoices | 3, 5 |
| Split engine: value, quantity, weight, volume, percentage, manual; rounding; errors | 6 |
| Finaliser les coûts: voucher with Distribute Manually, charges, vendor invoices | 7 |
| Late costs: a second voucher | 7 |
| Status Coûts finalisés, Clôturé; reopening on cancel or late invoice | 5, 7 |
| Coûts tab, buttons, percentage and manual dialog | 8 |
| PR 1 follow-ups: per-receipt-item rows, value per lot, module split | 1, 2 |

Deferred on purpose (PR 3): pricing and the price list update, the two reports, the "Responsable Import" role and Accounts User read access. Not in this plan: UOM and rejected-quantity basis, returns, concurrency locks, clearing the order links (each stays a recorded follow-up).

**Placeholder scan.** No TBD. Task 1 is a move with an exact mapping instead of reprinting 545 lines; the tests are its proof. Tasks 2, 5 and 7 each name the ERPNext behaviours most likely to differ and say what to do.

**Type consistency.** `split_amount(rows, amount, method, precision, repartition)` is called with that signature in Task 7 and tested in Task 6; row keys are `purchase_receipt_item` in the engine call, the repartition JSON and the dialog. `compute_status` takes six arguments from Task 5 on, and `lines.status_of` passes them in that order. The flag is `from_linked_document` everywhere after Task 1. Method names are the French labels in `rules.METHODS`, the Select options of the child table and the type's default.

**Known risks while executing.**
- Task 1 renames many test references; run the whole suite before and after and compare the count.
- Task 5's stock-invoice test may be refused by ERPNext before our check; the step says how to make it reach ours.
- Task 7 depends on ERPNext's claim bookkeeping order on cancel; the note after Step 3 says where to look.
- Task 8 cannot be unit-tested; the controller checks it in the browser.
