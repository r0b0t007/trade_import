# Dossier Importation, PR 3: landed cost per item, prices, reports, role

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show the landed cost per stock unit of every item of a Dossier, estimated before any voucher and then as ERPNext posted it into stock, suggest a selling price at a markup on that cost, let an import manager write the ticked prices to a selling price list, reopen a closed Dossier, and give the import team two read-only reports and its own role.

**Architecture:** A new module `trade_import/dossier/pricing.py` runs on every Dossier save, after the cost lines. It splits each cost line's best known amount over the item lines with the PR 2 split engine (the estimate). Once a voucher of the Dossier is submitted, it reads, for each received row, what ERPNext posted into stock from the Purchase Receipt Item (the actual). It then fills one row per item in a new child table `Dossier Importation Prix`, with the current price on the Dossier's selling price list and the suggested price. A whitelisted `update_prices` writes Item Price records for the ticked rows only. A new `access.py` holds the "Responsable Import" checks: the server checks the role, then writes the draft voucher or the Item Price itself, so no Custom DocPerm is added to an ERPNext DocType. Two script reports read the Dossier and its costing rows. Spec: `docs/specs/2026-11-26-dossier-importation-design.md`. Context: PR 1 and PR 2 are merged on `main` (35ac8eb); plans `docs/plans/2026-11-26-dossier-importation-pr1.md` and `docs/plans/2026-11-27-dossier-importation-pr2.md`.

**Tech Stack:** Frappe/ERPNext v16 (≥ 16.60), Python 3.14, `frappe.qb`, `IntegrationTestCase` / `UnitTestCase`, Frappe form and script report JavaScript.

## Global Constraints

- **No core edits.** Change behaviour through `hooks.py`, Custom Fields, Property Setters and this app's own DocTypes only. No Custom DocPerm on an ERPNext DocType.
- **Generic app.** `trade_import` never imports, names or depends on the tenant app, its site or any client value. The repo is public: no client name, identifier, price or address in code, tests, fixtures, comments, commits or the PR.
- **Everything as fixtures.** Every Desk customization is exported to this app's fixtures (the new Role included). This app's own DocTypes and Reports carry their permissions in their JSON.
- **French first.** User-facing text in French, wrapped in `_()` in Python and `__()` in JavaScript. Every new DocType, Report and Role gets a French name in `translations/fr.csv` (the existing test enforces it).
- **Money:** `flt(value, precision)` with the field precision; company currency for all Dossier amounts.
- **Submitted documents are cancelled and amended, never deleted.**
- **Dependencies:** never list `frappe` or `erpnext` in `[project] dependencies`; use `[tool.bench.frappe-dependencies]`.
- **Tests roll back and leave no records.** Every test class works inside a savepoint (`DossierTestCase` and its children do), and caches touched through the database are cleared in `addCleanup`.
- **Tests run one module at a time** (the dev machine is short on memory). Never `--app` in this plan.
- **The tenant dev site holds real data.** On it: tests only, nothing created by hand, no query that prints a record. Counts only.
- **Python formatting:** tabs; a ruff-format hook runs after each edit. Run `pre-commit run --all-files` in `apps/trade_import` before each commit.
- **Commits:** reference `CHW-106`; end every message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **DocType and Report JSON:** every edit bumps `"modified"` to a timestamp later than the one in the file, or `bench migrate` does not sync it.

---

## Owner decisions (2026-11-28) and the choices this plan makes

1. **Suggested price** = landed cost per stock unit × (1 + target %), a markup on cost, rounded to the price list currency precision. Field label "Taux de marge (%)" (the owner chose the formula; the label was corrected from "Taux de marque sur coût", see below). Default in Trade Import Settings, value per Dossier.
2. **"Rouvrir le dossier"**: "Responsable Import" and System Manager only; a reason is required and logged as a comment on the Dossier; the status returns to its computed value.
3. **Task 1 is the PR 2 hardening follow-ups.**
4. **The price list update never runs on its own.** A dialog with checkboxes and editable values writes Item Price only for the ticked rows, on the Dossier's selling price list; a price list whose currency is not the company currency is refused.
5. **Two script reports**, read-only.
6. **Role "Responsable Import"** as a fixture, with the spec's permissions; Accounts User reads the Dossier and the cost types.

Choices made here (Task 7 writes them into the spec):

- **Pricing is per item, not per item line.** Item Price is keyed by item and unit, and one item can come from two order lines at two prices. The item lines keep their own cost results (estimated and actual cost share and unit cost); the prices live in one row per item, in the new child table `Dossier Importation Prix` on the "Coût de revient" tab.
- **The estimate uses the best known amount of each cost line:** the actual (invoiced) amount when there is one, else the estimate. Before any invoice it is the estimate; once the invoices are in, it already matches the actual within a cent.
- **Finalising costs and updating prices go through the role, not through rights on ERPNext DocTypes.** A Custom DocPerm on Landed Cost Voucher or Item Price would replace all of ERPNext's standard permissions on that DocType and freeze them in a fixture. So the server checks the role (`access.py`) and writes the draft voucher or the Item Price with `ignore_permissions`. Users who could already do it keep doing it: a user who may create a Landed Cost Voucher may still finalise, and a user who may create and write Item Price may still update prices. **Submitting the voucher stays with ERPNext's own rights** (Stock Manager): the importer prepares it, a stock manager checks and posts it.
- **Journal Entry rights for cash costs stay with the user's existing roles.** The spec gives the role no cash-cost right; PR 2's test that a user without Journal Entry rights is refused stays as it is.
- **The role is given on top of Purchase User.** It does not copy ERPNext's read rights (Purchase Order, Item, Supplier, Price List); an import manager also holds Purchase User.
- **Purchase Manager keeps "create" on the Dossier** (granted since PR 1). The spec said "read and write"; removing create would take away what buyers use today. Task 7 amends the spec.
- **Report names.** The spec's names are French, but the translation test refuses a translation equal to its source. The reports are named `Dossier Importation Tracking` and `Landed Cost per Item`, with French names "Suivi des dossiers d'importation" and "Coût de revient par article" in `fr.csv`, like `Stock vs Stock Comptable`.
- **"Taux de marge", not "taux de marque".** In French trade usage the "taux de marge" is the margin over the cost (price = cost × (1 + rate)), which is the owner's formula; the "taux de marque" is the margin over the selling price. The fields, labels and messages use "taux de marge"; the field description gives the formula.

## Landed cost and price: the formula, with a worked example

All amounts are in the company currency. "Rounded" means `flt(value, precision)` with the field's precision (2 for the company currency on the dev sites).

**Estimate** (always computed; used for the price until a voucher of the Dossier is submitted):

- For each cost line *f* of the Dossier, the amount to spread is *A(f)* = `montant_reel` if it is not zero, else `montant_estime`.
- *A(f)* is split over the stock item lines of the Dossier (rows with a purchase order line and `stock_qty` > 0) with the PR 2 engine `split.split_amount`, on the line's method: Valeur → `valeur_mad`, Quantité → `stock_qty`, Poids → `poids_kg`, Volume → `volume_m3`. Pourcentage and Montant manuel are keyed by received rows, so they are split by value for the estimate; any split error (for example a weight split with no weight) also falls back to value, and a line that still cannot be split is skipped. An estimate never blocks a save.
- `part_frais_estimee(a)` = sum of the shares of item line *a*, rounded.
- `cout_revient_estime(a)` = round((`valeur_mad(a)` + `part_frais_estimee(a)`) / `stock_qty(a)`).

**Actual** (once the Dossier has at least one submitted Landed Cost Voucher):

- For each received row *r* of the Dossier (`Dossier Importation Reception`, stock items only, as the voucher uses them) read its Purchase Receipt Item *p*:
  - goods(*r*) = `p.base_net_amount` + `p.amount_difference_with_purchase_invoice`;
  - charges(*r*) = `p.item_tax_amount` (the receipt's own valuation charges) + `p.landed_cost_voucher_amount` (ERPNext keeps it equal to the applicable charges of the **submitted** vouchers on that row).
  - goods(*r*) + charges(*r*) = `p.valuation_rate` × `p.stock_qty`: exactly what ERPNext posted into stock for that row.
- Per item line *a* (its rows *r*): `part_frais_reelle(a)` = Σ charges(*r*); `cout_revient_reel(a)` = round(Σ (goods + charges) / Σ `stock_qty`).
- Per item *i* (all rows *r* of item *i*, across item lines and receipts): one `Dossier Importation Prix` row with `stock_qty` = Σ `stock_qty`, `valeur_marchandises` = Σ goods, `frais` = Σ charges, `cout_unitaire` = round((`valeur_marchandises` + `frais`) / `stock_qty`), `source_cout` = "Réel". An item with no posted row takes the sums of its item lines' estimate instead (`valeur_mad`, `part_frais_estimee`, `stock_qty`), with `source_cout` = "Estimé".

**Suggested price** = `flt(cout_unitaire × (1 + taux_marge / 100), price precision)`, from the unit cost shown on the row (so anyone can redo it by hand), where the price precision is that of Item Price's `price_list_rate` for the price list currency (the company currency, by decision 4).

**Worked example** (the Task 3 and Task 4 tests use these literal numbers; markup 25 %):

| | Item A | Item B |
| -- | -- | -- |
| Order | 100 × 2.50 EUR at 10.8 = 2700.00 | 10 × 5.00 EUR at 10.8 = 540.00 |
| Weight (item card) | 1 kg / unit → 100 kg | 4 kg / unit → 40 kg |
| Estimated costs on the Dossier | Fret international 150.00 (Poids), Droits de douane 300.00 (Valeur) | |
| Freight estimate, 150 by weight 100 / 40 | 107.14 | 42.86 (largest remainder takes the cent) |
| Duties estimate, 300 by value 2700 / 540 | 250.00 | 50.00 |
| Estimated unit cost (6 decimals) | (2700 + 357.14) / 100 = **30.5714** | (540 + 92.86) / 10 = **63.286** |
| Suggested price (estimate) | 30.5714 × 1.25 = 38.21425 → **38.21** | 63.286 × 1.25 = 79.1075 → **79.11** |
| Receipts | lot 1: 60 at 11.0 = 1650.00, 60 kg; lot 2: 40 at 11.2 = 1120.00, 40 kg | 10 at 10.8 = 540.00, 40 kg |
| Cost invoice | Fret international 140.00, Droits de douane 331.00 | |
| Estimate with the invoiced amounts (before the voucher) | (2770 + 100 + 277) / 100 = 31.47 | (540 + 40 + 54) / 10 = 63.40 |
| Voucher: freight 140 by weight 60 / 40 / 40 | lot 1: 60.00, lot 2: 40.00 | 40.00 |
| Voucher: duties 331 by value 1650 / 1120 / 540 | lot 1: 165.00, lot 2: 112.00 | 54.00 |
| Posted per row (= valuation rate × qty) | lot 1: 1875.00 (31.25 / unit), lot 2: 1272.00 (31.80 / unit) | 634.00 (63.40 / unit) |
| Actual unit cost | (1875 + 1272) / 100 = **31.47** | 634 / 10 = **63.40** |
| Suggested price (actual) | 31.47 × 1.25 = 39.3375 → **39.34** | 63.40 × 1.25 = **79.25** |

None of these roundings is an exact half, so the result does not depend on the site's rounding method.

## File structure

| File | Responsibility |
| -- | -- |
| `trade_import/dossier/access.py` (new, Task 2) | the role constant and the three access checks |
| `trade_import/dossier/pricing.py` (new, Tasks 3 and 4) | estimate, actual, per-item costing rows, current and suggested prices, `update_prices` |
| `trade_import/dossier/rules.py` | + `SOURCE_*`, `BASIS_METHODS`, `landed_unit_cost` (Task 3), `suggested_price` (Task 4) |
| `trade_import/dossier/lines.py` | `keep_server_state` restores the order figures (Task 1) |
| `trade_import/dossier/costs.py` | `create_voucher` goes through `access.require_finalise` (Task 2) |
| `trade_import/dossier/api.py` | + `update_prices` (Task 4), `reopen_dossier` (Task 5) |
| `trade_import/trade_import/doctype/dossier_importation/` | JSON (role perms, tab "Coût de revient", price fields), `.py` (validate order), `.js` (closed form, price dialog, reopen) |
| `trade_import/trade_import/doctype/dossier_importation_article/dossier_importation_article.json` | + four cost result fields (Task 3) |
| `trade_import/trade_import/doctype/dossier_importation_prix/` (new, Task 3) | child table: one costing and price row per item |
| `trade_import/trade_import/doctype/trade_import_settings/` | + default markup and default selling price list (Task 4) |
| `trade_import/trade_import/doctype/type_frais_importation/type_frais_importation.json` | + Accounts User and Responsable Import read (Task 2) |
| `trade_import/trade_import/report/dossier_importation_tracking/` (new, Task 6) | "Suivi des dossiers d'importation" |
| `trade_import/trade_import/report/landed_cost_per_item/` (new, Task 6) | "Coût de revient par article" |
| `trade_import/fixtures/role.json` (new, Task 2), `trade_import/hooks.py` | the Role fixture |
| `trade_import/translations/fr.csv` | + role, child DocType, two reports |
| `trade_import/tests/utils.py` (new, Task 2) | `make_user`, `as_user` (no test class, so any test module can import it) |
| tests | `test_dossier_costs.py` (Tasks 1, 5), `test_dossier_permissions.py` (new, Task 2), `test_dossier_pricing.py` (new, Tasks 3, 4), `test_dossier_reports.py` (new, Task 6), `test_dossier_flow.py` (pure rules), `test_translations.py` |

## Commands used in this plan

Run from the project root (the folder that holds `fake-company-infra/` and `apps/`) in Git Bash. `SITE` is `generic.localhost`, or `TENANT_SITE` for the tenant site (there, only the test modules, once, at the end of a task). One module per command.

```bash
export MSYS_NO_PATHCONV=1
BENCH="docker compose -f fake-company-infra/dev/compose.yml exec -T frappe bash -lc"
$BENCH 'cd frappe-bench && bench --site SITE migrate'
$BENCH 'cd frappe-bench && bench --site SITE run-tests --module trade_import.tests.test_dossier_pricing'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site SITE clear-cache'
```

## Interfaces (what later tasks rely on)

```python
# trade_import/dossier/access.py (Task 2)
ROLE_IMPORT_MANAGER = "Responsable Import"
IMPORT_MANAGER_ROLES = (ROLE_IMPORT_MANAGER, "System Manager")
def is_import_manager() -> bool
def require_import_manager(message: str) -> None   # raises frappe.PermissionError with `message`
def require_finalise() -> None                     # import manager, or may create a Landed Cost Voucher
def require_price_update() -> None                 # import manager, or may create and write Item Price

# trade_import/dossier/rules.py
SOURCE_ESTIMATE, SOURCE_ACTUAL = "Estimé", "Réel"                       # Task 3
BASIS_METHODS = (METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME)  # Task 3
def landed_unit_cost(value: float, charges: float, stock_qty: float, precision: int) -> float  # Task 3
def suggested_price(unit_cost: float, markup_percent: float, precision: int) -> float        # Task 4

# trade_import/dossier/pricing.py
def prepare_costing(doc) -> None                                     # Task 3, every save
def check_pricing_inputs(doc) -> None                                # Task 4, user saves only
def price_list_problem(price_list: str, company: str) -> str | None  # Task 4
def price_precision(currency: str | None) -> int                     # Task 4
def current_prices(item_codes: list[str], price_list: str | None) -> dict[tuple[str, str], frappe._dict]  # Task 4
def set_prices(doc) -> None                                          # Task 4, every save
def update_prices(dossier: str, prices: list[dict]) -> list[str]     # Task 4: Item Price names

# trade_import/dossier/api.py (whitelisted)
def update_prices(dossier: str, prices: list[dict] | str) -> list[str]  # Task 4
def reopen_dossier(dossier: str, reason: str) -> str                    # Task 5: the new status

# trade_import/tests/utils.py (Task 2)
def make_user(email: str, *roles: str) -> str
@contextmanager
def as_user(email: str)
```

New fields:

- `Dossier Importation Article` (Task 3, read-only): `part_frais_estimee`, `cout_revient_estime`, `part_frais_reelle`, `cout_revient_reel` (Currency).
- `Dossier Importation Prix` (Task 3, child of the Dossier as `prix`, read-only): `item_code`, `item_name`, `stock_uom`, `stock_qty`, `valeur_marchandises`, `frais`, `cout_unitaire`, `source_cout` (Select "Estimé" / "Réel"), `date_reception`; Task 4 adds `prix_actuel`, `prix_suggere`.
- `Dossier Importation` (Task 4): `liste_prix` (Link Price List), `taux_marge` (Percent).
- `Trade Import Settings` (Task 4): `taux_marge_defaut` (Percent), `liste_prix_vente_defaut` (Link Price List).

`DossierImportation.validate` after Task 4:

```python
	def validate(self):
		if not self.flags.get("from_linked_document"):
			lines.keep_server_state(self)
			costs.keep_cost_amounts(self)
			pricing.check_pricing_inputs(self)
		lines.check_lines(self)
		lines.prepare_lines(self)
		lines.set_totals(self)
		costs.prepare_costs(self)
		pricing.prepare_costing(self)
		pricing.set_prices(self)
		self.status = lines.status_of(self)
```

---

### Task 1: PR 2 hardening follow-ups

**Files:**
- Modify: `trade_import/dossier/lines.py` (`keep_server_state`), `trade_import/trade_import/doctype/dossier_importation/dossier_importation.js` (`refresh`)
- Test: `trade_import/tests/test_dossier_costs.py` (`TestServerOwnedState`, `TestVoucherGuards`, `TestCashCosts`)

**Interfaces:**
- Consumes: `lines.keep_server_state(doc)`, `costs.invoice_before_update_after_submit` (PR 2), the `CostTestCase` helpers `received_dossier`, `cost_invoice`, `hand_made_entry`, `receipt`, `attachments`, `weighted_dossier`.
- Produces: a user save keeps `item_code`, `currency`, `rate`, `exchange_rate`, `conversion_factor` of every saved item line; a closed Dossier's form is read-only. The `refresh` handler gets the shape that Tasks 4 and 5 extend (a closed branch, then the write gate).

- [ ] **Step 1: Write the failing test for the order figures** (append to `TestServerOwnedState` in `test_dossier_costs.py`)

```python
def test_a_user_save_keeps_the_order_figures_of_a_line(self):
	order = self.order()  # 100 x 2.5 EUR at 10.8
	dossier = self.dossier()
	api.add_order_lines(dossier.name, [order.items[0].name])
	dossier.reload()
	row = dossier.articles[0]
	# what a REST client could send: other figures than the order's
	row.item_code = "_Test DI Freight"
	row.currency, row.rate, row.exchange_rate, row.conversion_factor = "USD", 1, 20, 3
	dossier.save()
	dossier.reload()
	row = dossier.articles[0]
	self.assertEqual(
		(row.item_code, row.currency, flt(row.rate), flt(row.exchange_rate), flt(row.conversion_factor)),
		(self.item_code, "EUR", 2.5, 10.8, 1),
	)
	self.assertEqual(
		(flt(row.stock_qty), flt(row.valeur_mad), flt(dossier.total_valeur_mad)), (100, 2700, 2700)
	)


def test_a_user_save_keeps_the_rate_of_the_receipt(self):
	dossier = self.received_dossier()  # received at the order's 10.8
	dossier.articles[0].exchange_rate = 99
	dossier.save()
	dossier.reload()
	self.assertEqual(
		(flt(dossier.articles[0].exchange_rate), flt(dossier.articles[0].valeur_mad)), (10.8, 2700)
	)
```

- [ ] **Step 2: Write the after-submit tests** (append to `TestVoucherGuards`; the helper names do not start with `test_`)

```python
def other_cost_center(self):
	parent = frappe.db.get_value("Cost Center", {"company": self.company, "is_group": 1}, "name")
	return (
		frappe.get_doc(
			{
				"doctype": "Cost Center",
				"cost_center_name": "_Test DI Centre",
				"parent_cost_center": parent,
				"company": self.company,
				"is_group": 0,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def make_project(self):
	return (
		frappe.get_doc({"doctype": "Project", "project_name": "_Test DI Projet", "company": self.company})
		.insert(ignore_permissions=True)
		.name
	)


def allow_invoice_repost(self):
	"""ERPNext reposts an invoice whose cost centre or project changes after submit, if its type may be reposted."""
	self.addCleanup(frappe.clear_document_cache, "Accounts Settings", "Accounts Settings")
	settings = frappe.get_single("Accounts Settings")
	if not any(row.document_type == "Purchase Invoice" for row in settings.get("repost_allowed_types") or []):
		settings.append("repost_allowed_types", {"document_type": "Purchase Invoice"})
		settings.save()


def test_the_cost_centre_of_a_submitted_cost_line_can_change(self):
	dossier = self.weighted_dossier()
	invoice = self.cost_invoice(dossier, ("Fret international", 400))
	cost_center = self.other_cost_center()
	self.allow_invoice_repost()
	invoice.reload()
	invoice.items[0].cost_center = cost_center
	invoice.save()
	self.assertEqual(
		frappe.db.get_value("Purchase Invoice Item", invoice.items[0].name, "cost_center"), cost_center
	)


def test_the_project_of_a_submitted_cost_line_can_change(self):
	dossier = self.weighted_dossier()
	invoice = self.cost_invoice(dossier, ("Fret international", 400))
	project = self.make_project()
	self.allow_invoice_repost()
	invoice.reload()
	invoice.items[0].project = project
	invoice.save()
	self.assertEqual(frappe.db.get_value("Purchase Invoice Item", invoice.items[0].name, "project"), project)
```

- [ ] **Step 3: Rename the cash receipt test and make it prove "on save"** (in `TestCashCosts`, replace `test_a_hand_made_entry_gets_its_receipt_attached_on_submit` entirely)

```python
	def test_a_hand_made_entry_gets_its_receipt_attached_on_save(self):
		dossier = self.weighted_dossier()
		receipt = self.receipt("reçu d'une écriture faite à la main")
		entry = self.hand_made_entry(dossier, justificatif=receipt).insert()
		self.assertEqual(self.attachments(receipt), [("Journal Entry", entry.name, "justificatif")])
		entry.submit()
		self.assertEqual(self.attachments(receipt), [("Journal Entry", entry.name, "justificatif")])
```

- [ ] **Step 4: Run to confirm what fails**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
```
Expected: the two `TestServerOwnedState` tests FAIL (the row keeps `USD`, 1, 20...). The cost centre, project and receipt tests should already PASS (they pin behaviour). If the cost centre or project test fails inside ERPNext's repost (not in `invoice_before_update_after_submit`), report the traceback instead of changing our hook. If the receipt test fails at the first assertion, Frappe attaches the file only on submit: report it and keep the old name.

- [ ] **Step 5: Restore the order figures** (`lines.py`)

Add above `keep_server_state`:

```python
# Figures an item line copies from its purchase order (and the receipts); a user save never sets them.
ORDER_FIELDS = ("item_code", "currency", "rate", "exchange_rate", "conversion_factor")
```

In `keep_server_state`, replace the loop

```python
	for row in doc.articles:
		saved = saved_lines.get(row.purchase_order_item)
		row.received_qty = flt(saved.received_qty) if saved else 0
		row.purchase_receipt = saved.purchase_receipt if saved else None
```

with

```python
	for row in doc.articles:
		saved = saved_lines.get(row.purchase_order_item)
		row.received_qty = flt(saved.received_qty) if saved else 0
		row.purchase_receipt = saved.purchase_receipt if saved else None
		if saved:
			for field in ORDER_FIELDS:
				row.set(field, saved.get(field))
```

and add this sentence to its docstring, after "...the received quantity and last receipt of each item line, and `couts_finalises` are the saved ones;": "a saved item line also keeps the figures it copied from its order (`ORDER_FIELDS`), so a REST save cannot shift the line values or the cost ratio;".

- [ ] **Step 6: Make a closed Dossier's form read-only** (`dossier_importation.js`)

Replace the first two lines of `refresh(frm)`:

```javascript
		if (frm.is_new() || !frm.perm[0].write || frm.doc.status === "Clôturé") return;
		const group = __("Actions");
```

with

```javascript
		if (frm.is_new()) return;
		const group = __("Actions");
		if (frm.doc.status === "Clôturé") {
			// The server refuses any user save of a closed Dossier: show it read-only.
			// set_read_only() drops write from frm.perm only; the next refresh fetches the real rights.
			frm.set_read_only();
			frm.disable_save();
			return;
		}
		if (!frm.perm[0].write) return;
```

- [ ] **Step 7: Run, build and check the syntax**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
$BENCH 'cd frappe-bench/apps/trade_import/trade_import/trade_import/doctype/dossier_importation && node --check dossier_importation.js'
```
Expected: both modules PASS (the costs module has 5 more tests than before; the importation module is unchanged, its hand-built rows are new rows, which keep their figures). No output from `node --check`. Then run `test_dossier_costs` once on `TENANT_SITE`.

- [ ] **Step 8: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "fix(CHW-106): keep the order figures on a user save, read-only closed form

A user save restores item_code, currency, rate, exchange_rate and
conversion_factor of every saved item line. A closed Dossier's form is
read-only. Tests pin that a cost line's cost centre and project still
change after submit, and that a cash receipt is attached on save.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Role "Responsable Import" and the permissions

**Files:**
- Create: `trade_import/dossier/access.py`, `trade_import/fixtures/role.json`, `trade_import/tests/utils.py`, `trade_import/tests/test_dossier_permissions.py`
- Modify: `trade_import/hooks.py` (fixtures), `trade_import/trade_import/doctype/dossier_importation/dossier_importation.json` (permissions), `trade_import/trade_import/doctype/type_frais_importation/type_frais_importation.json` (permissions), `trade_import/dossier/costs.py` (`create_voucher`), `trade_import/trade_import/doctype/dossier_importation/dossier_importation.js` (`finalise_costs`), `trade_import/translations/fr.csv`, `trade_import/tests/test_translations.py`

**Interfaces:**
- Consumes: `costs.create_voucher(dossier)` (PR 2), `CostTestCase` from `test_dossier_costs`.
- Produces: `access.*` (see Interfaces), `tests.utils.make_user` / `as_user`, the Role record `Responsable Import`.

- [ ] **Step 1: Create the test helpers** — `trade_import/tests/utils.py`:

```python
"""Helpers shared by the test modules. No test class here, so any module can import it."""

from contextlib import contextmanager

import frappe


def make_user(email: str, *roles: str) -> str:
	"""A desk user with exactly these roles. The test's rollback removes it; its cached roles are cleared."""
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Test DI",
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		).insert(ignore_permissions=True)
	frappe.clear_cache(user=email)
	return email


@contextmanager
def as_user(email: str):
	"""Run the block as `email`, then return to the user the test started with."""
	previous = frappe.session.user
	frappe.set_user(email)
	try:
		yield
	finally:
		frappe.set_user(previous)
```

Use one e-mail per role set across all modules: `_test_di_import@example.com` (Responsable Import), `_test_di_purchase_manager@example.com` (Purchase Manager), `_test_di_purchase_user@example.com` (Purchase User), `_test_di_accounts@example.com` (Accounts User).

- [ ] **Step 2: Write the failing tests** — `trade_import/tests/test_dossier_permissions.py`:

```python
import frappe
from frappe.tests import IntegrationTestCase

from trade_import.dossier import access, costs
from trade_import.tests.test_dossier_costs import CostTestCase
from trade_import.tests.utils import as_user, make_user

IMPORT = "_test_di_import@example.com"
PURCHASE_MANAGER = "_test_di_purchase_manager@example.com"
PURCHASE_USER = "_test_di_purchase_user@example.com"
ACCOUNTS = "_test_di_accounts@example.com"


class TestImportRole(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("test_dossier_permissions")

	def tearDown(self):
		frappe.db.rollback(save_point="test_dossier_permissions")
		super().tearDown()

	def test_the_role_ships_with_desk_access(self):
		self.assertEqual(frappe.db.get_value("Role", access.ROLE_IMPORT_MANAGER, "desk_access"), 1)

	def test_dossier_rights_by_role(self):
		cases = (
			(IMPORT, "Responsable Import", {"read": True, "write": True, "create": True, "delete": False}),
			(PURCHASE_MANAGER, "Purchase Manager", {"read": True, "write": True}),
			(PURCHASE_USER, "Purchase User", {"read": True, "write": False, "create": False}),
			(ACCOUNTS, "Accounts User", {"read": True, "write": False, "create": False}),
		)
		for email, role, rights in cases:
			user = make_user(email, role)
			for ptype, allowed in rights.items():
				with self.subTest(role=role, ptype=ptype):
					self.assertEqual(
						bool(frappe.has_permission("Dossier Importation", ptype, user=user)), allowed
					)

	def test_accounts_users_and_import_managers_can_pick_a_cost_type(self):
		for email, role in ((ACCOUNTS, "Accounts User"), (IMPORT, "Responsable Import")):
			user = make_user(email, role)
			with self.subTest(role=role):
				self.assertTrue(frappe.has_permission("Type Frais Importation", "read", user=user))
				self.assertFalse(frappe.has_permission("Type Frais Importation", "write", user=user))

	def test_the_role_adds_no_right_on_an_erpnext_doctype(self):
		self.assertEqual(frappe.get_all("Custom DocPerm", filters={"role": access.ROLE_IMPORT_MANAGER}), [])


class TestFinaliseAccess(CostTestCase):
	def finalisable(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		return dossier

	def test_an_import_manager_creates_the_draft_voucher_without_voucher_rights(self):
		dossier = self.finalisable()
		user = make_user(IMPORT, "Responsable Import")
		with as_user(user):
			name = costs.create_voucher(dossier.name)
		voucher = frappe.get_doc("Landed Cost Voucher", name)
		self.assertEqual(
			(voucher.docstatus, voucher.owner, voucher.dossier_importation), (0, user, dossier.name)
		)
		# submitting stays with ERPNext's own rights: a stock manager checks and posts it
		with as_user(user), self.assertRaises(frappe.PermissionError):
			frappe.get_doc("Landed Cost Voucher", name).submit()

	def test_a_purchase_manager_without_voucher_rights_cannot_finalise(self):
		dossier = self.finalisable()
		with (
			as_user(make_user(PURCHASE_MANAGER, "Purchase Manager")),
			self.assertRaises(frappe.PermissionError),
		):
			costs.create_voucher(dossier.name)

	def test_a_reader_cannot_finalise(self):
		dossier = self.finalisable()
		with as_user(make_user(PURCHASE_USER, "Purchase User")), self.assertRaises(frappe.PermissionError):
			costs.create_voucher(dossier.name)
```

In `test_translations.py`, add `import json` at the top and, in `test_every_doctype_report_and_the_module_has_a_french_name`, after the Report line:

```python
		with open(frappe.get_app_path("trade_import", "fixtures", "role.json"), encoding="utf-8") as file:
			names += [role["name"] for role in json.load(file)]
```

- [ ] **Step 3: Run to confirm failure**

Run `trade_import.tests.test_dossier_permissions` on `generic.localhost`. Expected: ERROR (`trade_import.dossier.access` does not exist).

- [ ] **Step 4: Write `trade_import/dossier/access.py`**

```python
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
	"""Updating prices: an import manager, or a user who may create and change Item Price."""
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
```

- [ ] **Step 5: Finalising goes through the check** (`costs.py`, `create_voucher`)

Add `from trade_import.dossier import access, rules, split` (replacing the `rules, split` import). After `doc.check_permission("write")` add `access.require_finalise()`. Replace `voucher.insert()` with:

```python
	# access.require_finalise() is the gate: ERPNext gives Landed Cost Voucher to Stock Manager only
	voucher.insert(ignore_permissions=True)
```

Add to its docstring: "The user needs write on the Dossier and `access.require_finalise`; the draft is written by the server, and submitting it needs the user's own Landed Cost Voucher rights."

- [ ] **Step 6: Permissions in the DocType JSON**

`dossier_importation.json`: append to `permissions` (and bump `modified` to `"2026-11-28 20:00:00"`):

```json
  {"create": 1, "email": 1, "print": 1, "read": 1, "report": 1, "role": "Responsable Import", "share": 1, "write": 1},
  {"read": 1, "report": 1, "role": "Accounts User"}
```

`type_frais_importation.json`: append to `permissions` (bump `modified` to `"2026-11-28 20:00:00"`):

```json
  {"read": 1, "report": 1, "role": "Responsable Import"},
  {"read": 1, "report": 1, "role": "Accounts User"}
```

The DocType sync creates the missing Role (`make_module_and_roles`); the fixture then sets its fields.

- [ ] **Step 7: The Role fixture**

`trade_import/fixtures/role.json`:

```json
[
 {
  "desk_access": 1,
  "disabled": 0,
  "doctype": "Role",
  "home_page": null,
  "is_custom": 0,
  "name": "Responsable Import",
  "restrict_to_domain": null,
  "role_name": "Responsable Import",
  "two_factor_auth": 0
 }
]
```

In `hooks.py`, append to the `fixtures` list:

```python
({"dt": "Role", "filters": [["name", "in", ["Responsable Import"]]]},)
```

Append to `translations/fr.csv`:

```
Responsable Import,Responsable des importations
```

- [ ] **Step 8: The finalise button for a user who cannot open the voucher** (`dossier_importation.js`, `finalise_costs`)

Replace the `callback` of `finalise_costs` with:

```javascript
				callback: ({ message }) => {
					if (frappe.model.can_read("Landed Cost Voucher")) {
						frappe.set_route("Form", "Landed Cost Voucher", message);
						return;
					}
					// An import manager prepares the voucher; a stock manager checks and submits it.
					frappe.msgprint(
						__(
							"Bon de coût d'achat {0} créé en brouillon : un responsable du stock le vérifie et le valide.",
							[frappe.utils.escape_html(message)]
						)
					);
					frm.reload_doc();
				},
```

- [ ] **Step 9: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_permissions'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_translations'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
```
Expected: PASS (7 permission tests, 3 translation tests, the costs module unchanged: it runs as Administrator). If the import manager's `create_voucher` fails with a PermissionError raised inside ERPNext's Landed Cost Voucher validation (not ours), report the traceback; do not add rights on an ERPNext DocType. Run `bench --site generic.localhost export-fixtures --app trade_import` and read the diff: `role.json` may gain export metadata; `custom_field.json` and `type_frais_importation.json` must keep the same records. Then run `test_dossier_permissions` once on `TENANT_SITE`.

- [ ] **Step 10: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): Responsable Import role, Dossier permissions, finalise through the role

Accounts users read the Dossier and the cost types. An import manager
finalises costs without Landed Cost Voucher rights (the server writes
the draft); submitting it stays with ERPNext's own rights. No Custom
DocPerm on an ERPNext DocType.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Landed cost per item line and per item (estimate and actual)

**Files:**
- Create: `trade_import/trade_import/doctype/dossier_importation_prix/{__init__.py,dossier_importation_prix.json,dossier_importation_prix.py}`, `trade_import/dossier/pricing.py`, `trade_import/tests/test_dossier_pricing.py`
- Modify: `trade_import/dossier/rules.py`, `trade_import/trade_import/doctype/dossier_importation_article/dossier_importation_article.json`, `trade_import/trade_import/doctype/dossier_importation/dossier_importation.json`, `dossier_importation.py`, `trade_import/translations/fr.csv`, `trade_import/tests/test_dossier_flow.py`

**Interfaces:**
- Consumes: `split.split_amount(rows, amount, method, precision, repartition=None)`, `costs.stock_reception_lines(doc)`, `costs._has_submitted_voucher(dossier)`, the `METHOD_*` constants (PR 2); `CostTestCase` helpers `received_dossier`, `two_item_dossier`, `cost_invoice`.
- Produces: `rules.SOURCE_ESTIMATE`, `rules.SOURCE_ACTUAL`, `rules.BASIS_METHODS`, `rules.landed_unit_cost`; `pricing.prepare_costing(doc)`; the four Article fields and the `prix` table; `PricingTestCase` with `groupage()`, `receive_groupage(dossier)`, `invoice_and_voucher(dossier)` for Tasks 4 and 6.

- [ ] **Step 1: Write the failing pure tests** (append to `test_dossier_flow.py`)

```python
class TestLandedUnitCost(UnitTestCase):
	def test_goods_plus_charges_per_stock_unit(self):
		self.assertEqual(rules.landed_unit_cost(3147, 0, 100, 2), 31.47)
		self.assertEqual(rules.landed_unit_cost(2700, 357.14, 100, 2), 30.57)
		self.assertEqual(rules.landed_unit_cost(540, 92.86, 10, 2), 63.29)

	def test_no_quantity_gives_zero(self):
		self.assertEqual(rules.landed_unit_cost(100, 10, 0, 2), 0.0)
```

- [ ] **Step 2: Write the failing integration tests** — create `trade_import/tests/test_dossier_pricing.py`:

```python
import frappe
from frappe.utils import flt

from trade_import.dossier import api, costs
from trade_import.tests.test_dossier_costs import CostTestCase
from trade_import.tests.test_dossier_importation import make_order

ITEM_B = "_Test DI Item B"


class PricingTestCase(CostTestCase):
	"""The worked example of the PR 3 plan: item A received in two lots, item B in one."""

	def setUp(self):
		super().setUp()
		if not frappe.db.exists("Item", ITEM_B):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": ITEM_B,
					"item_name": ITEM_B,
					"item_group": frappe.db.get_value("Item", self.item_code, "item_group"),
					"stock_uom": frappe.db.get_value("Item", self.item_code, "stock_uom"),
					"is_stock_item": 1,
				}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.clear_document_cache, "Item", ITEM_B)

	def groupage(self, estimates=True):
		"""A: 100 x 2.5 EUR at 10.8 (2700, 1 kg/unit); B: 10 x 5 EUR at 10.8 (540, 4 kg/unit); estimates 150 + 300."""
		frappe.db.set_value(
			"Item", self.item_code, {"weight_per_unit": 1, "weight_uom": "Kg", "volume_par_unite": 0}
		)
		frappe.db.set_value("Item", ITEM_B, {"weight_per_unit": 4, "weight_uom": "Kg", "volume_par_unite": 0})
		frappe.clear_document_cache("Item", self.item_code)
		frappe.clear_document_cache("Item", ITEM_B)
		dossier = self.dossier()
		a = self.order(qty=100, price=2.5)
		b = make_order(self.supplier_a, "EUR", 10.8, 10, 5.0, ITEM_B, self.warehouse, self.company)
		api.add_order_lines(dossier.name, [a.items[0].name, b.items[0].name])
		dossier.reload()
		if estimates:
			dossier.append("frais", {"type_frais": "Fret international", "montant_estime": 150})
			dossier.append("frais", {"type_frais": "Droits de douane", "montant_estime": 300})
			dossier.save()
		return dossier

	def receive_groupage(self, dossier):
		"""A: 60 at 11.0 (1650) then 40 at 11.2 (1120); B: 10 at 10.8 (540)."""
		first, second = api.create_receipts(dossier.name)  # one per order, A first
		lot_1 = frappe.get_doc("Purchase Receipt", first)
		lot_1.items[0].qty = lot_1.items[0].received_qty = 60
		lot_1.conversion_rate = 11.0
		lot_1.save()
		lot_1.submit()
		frappe.get_doc("Purchase Receipt", second).submit()
		(rest,) = api.create_receipts(dossier.name)
		lot_2 = frappe.get_doc("Purchase Receipt", rest)
		lot_2.conversion_rate = 11.2
		lot_2.save()
		lot_2.submit()
		dossier.reload()
		return dossier

	def invoice_and_voucher(self, dossier, submit_voucher=True):
		"""Fret international 140 (by weight) and Droits de douane 331 (by value), then the voucher."""
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		if submit_voucher:
			voucher.submit()
		dossier.reload()
		return voucher

	def line(self, dossier, item_code):
		return next(row for row in dossier.articles if row.item_code == item_code)

	def costing(self, dossier):
		return [
			(
				row.item_code,
				flt(row.stock_qty),
				flt(row.valeur_marchandises),
				flt(row.frais),
				flt(row.cout_unitaire),
				row.source_cout,
			)
			for row in dossier.prix
		]


class TestLandedCost(PricingTestCase):
	def test_before_any_receipt_the_estimate_splits_the_estimated_costs(self):
		dossier = self.groupage()
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		# freight 150 by weight 100 / 40 -> 107.14 / 42.86; duties 300 by value 2700 / 540 -> 250 / 50
		self.assertEqual((flt(a.part_frais_estimee), flt(a.cout_revient_estime)), (357.14, 30.57))
		self.assertEqual((flt(b.part_frais_estimee), flt(b.cout_revient_estime)), (92.86, 63.29))
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (0, 0))
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2700, 357.14, 30.57, "Estimé"), (ITEM_B, 10, 540, 92.86, 63.29, "Estimé")],
		)

	def test_invoiced_amounts_replace_the_estimates_before_the_voucher(self):
		dossier = self.receive_groupage(self.groupage())
		self.cost_invoice(dossier, ("Fret international", 140), ("Droits de douane", 331))
		dossier.reload()
		self.assertEqual(flt(self.line(dossier, self.item_code).cout_revient_estime), 31.47)
		self.assertEqual(flt(self.line(dossier, ITEM_B).cout_revient_estime), 63.40)
		self.assertEqual([row.source_cout for row in dossier.prix], ["Estimé", "Estimé"])

	def test_after_the_voucher_the_actual_cost_is_what_erpnext_posted(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		a, b = self.line(dossier, self.item_code), self.line(dossier, ITEM_B)
		# lot 1: 60 + 165 = 225, lot 2: 40 + 112 = 152; B: 40 + 54 = 94
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (377, 31.47))
		self.assertEqual((flt(b.part_frais_reelle), flt(b.cout_revient_reel)), (94, 63.40))
		self.assertEqual(
			self.costing(dossier),
			[(self.item_code, 100, 2770, 377, 31.47, "Réel"), (ITEM_B, 10, 540, 94, 63.40, "Réel")],
		)
		# the same figures as ERPNext's valuation rate of each received row
		rates = {
			row.purchase_receipt_item: flt(
				frappe.db.get_value("Purchase Receipt Item", row.purchase_receipt_item, "valuation_rate"), 2
			)
			for row in dossier.receptions
		}
		self.assertEqual(sorted(rates.values()), [31.25, 31.80, 63.40])

	def test_two_order_lines_of_one_item_give_one_costing_row(self):
		dossier = self.two_item_dossier()  # one item: 2700 and 990, 100 kg each
		self.cost_invoice(dossier, ("Fret international", 200), ("Assurance", 36.9))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		# the lines got 127.00 and 109.90 (PR 2's test): 2827 / 100 and 1099.9 / 100
		self.assertEqual(sorted(flt(row.cout_revient_reel) for row in dossier.articles), [11.0, 28.27])
		# the item: (3690 + 236.90) / 200 = 19.6345
		self.assertEqual(self.costing(dossier), [(self.item_code, 200, 3690, 236.9, 19.63, "Réel")])

	def test_cancelling_the_voucher_brings_the_estimate_back(self):
		dossier = self.receive_groupage(self.groupage())
		voucher = self.invoice_and_voucher(dossier)
		voucher.cancel()
		dossier.reload()
		a = self.line(dossier, self.item_code)
		self.assertEqual((flt(a.part_frais_reelle), flt(a.cout_revient_reel)), (0, 0))
		self.assertEqual(
			[(row.source_cout, flt(row.cout_unitaire)) for row in dossier.prix],
			[("Estimé", 31.47), ("Estimé", 63.40)],
		)

	def test_the_receipts_own_valuation_charges_are_in_the_actual_cost(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		order = self.order()  # 100 x 2.5 EUR at 10.8 = 2700
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		receipt = frappe.get_doc("Purchase Receipt", api.create_receipts(dossier.name)[0])
		account = frappe.get_cached_value(
			"Company", self.company, "expenses_included_in_valuation"
		) or frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Expenses Included In Valuation", "is_group": 0},
			"name",
		)
		receipt.append(
			"taxes",
			{
				"category": "Valuation",
				"add_deduct_tax": "Add",
				"charge_type": "Actual",
				"account_head": account,
				"description": "Manutention",
				"tax_amount": 50,
				"cost_center": frappe.get_cached_value("Company", self.company, "cost_center"),
			},
		)
		receipt.save()
		receipt.submit()
		dossier.reload()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		dossier.reload()
		# (2700 + 50 + 400) / 100
		self.assertEqual(flt(dossier.articles[0].cout_revient_reel), 31.5)
		self.assertEqual(
			flt(
				frappe.db.get_value(
					"Purchase Receipt Item", dossier.receptions[0].purchase_receipt_item, "valuation_rate"
				),
				2,
			),
			31.5,
		)

	def test_an_estimate_never_blocks_a_save(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 0, "volume_par_unite": 0})
		frappe.clear_document_cache("Item", self.item_code)
		order = self.order()  # 2700, no weight
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.append(
			"frais", {"type_frais": "Fret international", "methode": "Poids", "montant_estime": 100}
		)
		dossier.append("frais", {"type_frais": "Assurance", "methode": "Pourcentage", "montant_estime": 50})
		dossier.save()
		# both go by value: 100 + 50 on the only line
		self.assertEqual(flt(dossier.articles[0].part_frais_estimee), 150)
		self.assertEqual(flt(dossier.articles[0].cout_revient_estime), 28.5)
```

- [ ] **Step 3: Run to confirm failure**

Run `trade_import.tests.test_dossier_flow` and `trade_import.tests.test_dossier_pricing` on `generic.localhost`. Expected: `landed_unit_cost` is not defined; `part_frais_estimee` / `prix` are not fields.

- [ ] **Step 4: Pure rules** (append to `rules.py`)

```python
# Where the unit cost of a costing row comes from.
SOURCE_ESTIMATE, SOURCE_ACTUAL = "Estimé", "Réel"
# Methods that split on a figure of the item line itself (percentage and manual are keyed by receipt rows).
BASIS_METHODS = (METHOD_VALUE, METHOD_QTY, METHOD_WEIGHT, METHOD_VOLUME)


def landed_unit_cost(value: float, charges: float, stock_qty: float, precision: int) -> float:
	"""Landed cost per stock unit: (goods value + charges) / stock quantity, rounded; 0 without a quantity."""
	if not flt(stock_qty):
		return 0.0
	return flt((flt(value) + flt(charges)) / flt(stock_qty), precision)
```

- [ ] **Step 5: The child DocType `Dossier Importation Prix`**

`dossier_importation_prix.json`:

```json
{
 "actions": [],
 "creation": "2026-11-28 21:00:00",
 "doctype": "DocType",
 "editable_grid": 1,
 "engine": "InnoDB",
 "field_order": ["item_code", "item_name", "stock_uom", "stock_qty", "valeur_marchandises", "frais", "cout_unitaire", "source_cout", "date_reception"],
 "fields": [
  {"fieldname": "item_code", "fieldtype": "Link", "in_list_view": 1, "label": "Article", "options": "Item", "read_only": 1},
  {"fieldname": "item_name", "fieldtype": "Data", "label": "Désignation", "read_only": 1},
  {"fieldname": "stock_uom", "fieldtype": "Link", "in_list_view": 1, "label": "Unité de stock", "options": "UOM", "read_only": 1},
  {"fieldname": "stock_qty", "fieldtype": "Float", "in_list_view": 1, "label": "Quantité", "read_only": 1},
  {"fieldname": "valeur_marchandises", "fieldtype": "Currency", "label": "Valeur des marchandises", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "frais", "fieldtype": "Currency", "label": "Frais", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "cout_unitaire", "fieldtype": "Currency", "in_list_view": 1, "label": "Coût de revient unitaire", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "source_cout", "fieldtype": "Select", "in_list_view": 1, "label": "Source", "options": "\nEstimé\nRéel", "read_only": 1},
  {"fieldname": "date_reception", "fieldtype": "Date", "label": "Dernière réception", "read_only": 1}
 ],
 "index_web_pages_for_search": 1,
 "istable": 1,
 "links": [],
 "modified": "2026-11-28 21:00:00",
 "modified_by": "Administrator",
 "module": "Trade Import",
 "name": "Dossier Importation Prix",
 "owner": "Administrator",
 "permissions": [],
 "sort_field": "modified",
 "sort_order": "DESC",
 "states": []
}
```

`dossier_importation_prix.py`:

```python
from frappe.model.document import Document


class DossierImportationPrix(Document):
	pass
```

and an empty `__init__.py`. Append to `translations/fr.csv`:

```
Dossier Importation Prix,Prix du dossier d'importation
```

- [ ] **Step 6: The Article fields and the tab**

`dossier_importation_article.json` (bump `modified` to `"2026-11-28 21:00:00"`): append to `field_order` after `"purchase_receipt"`: `"section_cout_revient", "part_frais_estimee", "cout_revient_estime", "column_break_cout_revient", "part_frais_reelle", "cout_revient_reel"`, and to `fields`:

```json
  {"fieldname": "section_cout_revient", "fieldtype": "Section Break", "label": "Coût de revient"},
  {"fieldname": "part_frais_estimee", "fieldtype": "Currency", "label": "Part des frais (estimée)", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "cout_revient_estime", "fieldtype": "Currency", "label": "Coût de revient unitaire estimé", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "column_break_cout_revient", "fieldtype": "Column Break"},
  {"fieldname": "part_frais_reelle", "fieldtype": "Currency", "label": "Part des frais (comptabilisée)", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "cout_revient_reel", "fieldtype": "Currency", "label": "Coût de revient unitaire réel", "options": "Company:company:default_currency", "read_only": 1}
```

`dossier_importation.json` (bump `modified` to `"2026-11-28 21:00:00"`): append to `field_order` after `"couts_finalises"`: `"tab_cout_revient", "prix"`, and to `fields`:

```json
  {"fieldname": "tab_cout_revient", "fieldtype": "Tab Break", "label": "Coût de revient"},
  {"fieldname": "prix", "fieldtype": "Table", "label": "Coût de revient par article", "options": "Dossier Importation Prix", "read_only": 1}
```

- [ ] **Step 7: Write `trade_import/dossier/pricing.py`**

```python
"""Dossier Importation: landed cost per stock unit and suggested selling prices (CHW-106).

Estimate: the best known amount of each cost line (the actual when invoiced, else the estimate)
split over the item lines with the split engine. Actual: what ERPNext posted into stock for each
received row, read from its Purchase Receipt Item once a voucher of the Dossier is submitted.
The formula and a worked example are in docs/plans/2026-11-28-dossier-importation-pr3.md.
"""

import frappe
from frappe.utils import flt

from trade_import.dossier import costs, rules, split


def prepare_costing(doc) -> None:
	"""Cost share and landed cost per stock unit of each item line, and one costing row per item. Every save."""
	estimated = _estimated_shares(doc)
	posted = _posted_rows(doc)
	for row in doc.articles:
		row.part_frais_estimee = flt(
			estimated.get(row.purchase_order_item, 0), row.precision("part_frais_estimee")
		)
		row.cout_revient_estime = rules.landed_unit_cost(
			row.valeur_mad, row.part_frais_estimee, row.stock_qty, row.precision("cout_revient_estime")
		)
		mine = [entry for entry in posted if entry.purchase_order_item == row.purchase_order_item]
		row.part_frais_reelle = flt(sum(entry.charges for entry in mine), row.precision("part_frais_reelle"))
		row.cout_revient_reel = (
			rules.landed_unit_cost(
				sum(entry.goods for entry in mine),
				row.part_frais_reelle,
				sum(entry.stock_qty for entry in mine),
				row.precision("cout_revient_reel"),
			)
			if mine
			else 0
		)
	_set_item_rows(doc, posted)


def _split_or_none(basis: list[dict], amount: float, method: str, precision: int) -> dict | None:
	"""The engine's shares, or None when it cannot split: an estimate never blocks a save."""
	try:
		return split.split_amount(basis, amount, method, precision)
	except split.SplitError:
		return None


def _estimated_shares(doc) -> dict[str, float]:
	"""Purchase order item -> its share of every cost line's best known amount."""
	basis = [
		{
			"key": row.purchase_order_item,
			"valeur": flt(row.valeur_mad),
			"quantite": flt(row.stock_qty),
			"poids": flt(row.poids_kg),
			"volume": flt(row.volume_m3),
		}
		for row in doc.articles
		if row.purchase_order_item and flt(row.stock_qty) > 0
	]
	shares = {entry["key"]: 0.0 for entry in basis}
	if not basis:
		return shares
	precision = frappe.get_precision("Dossier Importation Article", "part_frais_estimee")
	for line in doc.get("frais") or []:
		amount = flt(line.montant_reel) or flt(line.montant_estime)
		if not amount:
			continue
		# percentage and manual splits are keyed by received rows: the estimate goes by value
		method = line.methode if line.methode in rules.BASIS_METHODS else rules.METHOD_VALUE
		line_shares = _split_or_none(basis, amount, method, precision)
		if line_shares is None and method != rules.METHOD_VALUE:
			line_shares = _split_or_none(basis, amount, rules.METHOD_VALUE, precision)
		for key, share in (line_shares or {}).items():
			shares[key] += share
	return shares


def _posted_rows(doc) -> list[frappe._dict]:
	"""What ERPNext posted into stock for each received stock row, once a voucher of the Dossier is submitted.

	goods = base_net_amount + amount_difference_with_purchase_invoice; charges = item_tax_amount
	(the receipt's own valuation charges) + landed_cost_voucher_amount (ERPNext keeps it equal to
	the applicable charges of the submitted vouchers on the row). goods + charges is the row's
	valuation_rate x stock_qty.
	"""
	if doc.is_new() or not costs._has_submitted_voucher(doc.name):
		return []
	rows = {row.purchase_receipt_item: row for row in costs.stock_reception_lines(doc)}
	if not rows:
		return []
	receipt = frappe.qb.DocType("Purchase Receipt")
	item = frappe.qb.DocType("Purchase Receipt Item")
	entries = (
		frappe.qb.from_(item)
		.join(receipt)
		.on(item.parent == receipt.name)
		.select(
			item.name,
			item.item_code,
			item.stock_qty,
			item.base_net_amount,
			item.item_tax_amount,
			item.landed_cost_voucher_amount,
			item.amount_difference_with_purchase_invoice,
		)
		.where(item.name.isin(list(rows)) & (receipt.docstatus == 1))
		.run(as_dict=True)
	)
	return [
		frappe._dict(
			purchase_order_item=rows[entry.name].purchase_order_item,
			item_code=entry.item_code,
			stock_qty=flt(entry.stock_qty),
			goods=flt(entry.base_net_amount) + flt(entry.amount_difference_with_purchase_invoice),
			charges=flt(entry.item_tax_amount) + flt(entry.landed_cost_voucher_amount),
		)
		for entry in entries
	]


def _set_item_rows(doc, posted: list[frappe._dict]) -> None:
	"""One costing row per item: the actual from `posted` when there is one, else its lines' estimate."""
	codes = list(dict.fromkeys(row.item_code for row in doc.articles if row.item_code))
	items = (
		{
			item.name: item
			for item in frappe.get_all(
				"Item", filters={"name": ("in", codes)}, fields=["name", "item_name", "stock_uom"]
			)
		}
		if codes
		else {}
	)
	receptions = doc.get("receptions") or []
	receipts = list({row.purchase_receipt for row in receptions if row.purchase_receipt})
	dates = (
		dict(
			frappe.get_all(
				"Purchase Receipt",
				filters={"name": ("in", receipts)},
				fields=["name", "posting_date"],
				as_list=True,
			)
		)
		if receipts
		else {}
	)
	doc.set("prix", [])
	for code in codes:
		actual = [entry for entry in posted if entry.item_code == code]
		if actual:
			qty = sum(entry.stock_qty for entry in actual)
			goods = sum(entry.goods for entry in actual)
			charges = sum(entry.charges for entry in actual)
			source = rules.SOURCE_ACTUAL
		else:
			lines = [row for row in doc.articles if row.item_code == code]
			qty = sum(flt(row.stock_qty) for row in lines)
			goods = sum(flt(row.valeur_mad) for row in lines)
			charges = sum(flt(row.part_frais_estimee) for row in lines)
			source = rules.SOURCE_ESTIMATE
		received = [
			dates[row.purchase_receipt]
			for row in receptions
			if row.item_code == code and row.purchase_receipt in dates
		]
		item = items.get(code) or frappe._dict()
		row = doc.append(
			"prix",
			{
				"item_code": code,
				"item_name": item.item_name,
				"stock_uom": item.stock_uom,
				"source_cout": source,
				"date_reception": max(received) if received else None,
			},
		)
		row.stock_qty = flt(qty, row.precision("stock_qty"))
		row.valeur_marchandises = flt(goods, row.precision("valeur_marchandises"))
		row.frais = flt(charges, row.precision("frais"))
		row.cout_unitaire = rules.landed_unit_cost(
			row.valeur_marchandises, row.frais, row.stock_qty, row.precision("cout_unitaire")
		)
```

- [ ] **Step 8: Call it on every save** (`dossier_importation.py`)

```python
from frappe.model.document import Document

from trade_import.dossier import costs, lines, pricing


class DossierImportation(Document):
	"""One shipment: its orders, receipts and costs. The logic is in trade_import.dossier."""

	def validate(self):
		if not self.flags.get("from_linked_document"):
			# A user save (form or REST API): what the server computes comes from the saved Dossier.
			lines.keep_server_state(self)
			costs.keep_cost_amounts(self)
		lines.check_lines(self)
		lines.prepare_lines(self)
		lines.set_totals(self)
		costs.prepare_costs(self)
		pricing.prepare_costing(self)
		self.status = lines.status_of(self)
```

The costing rows are rebuilt on every save, so a user save never keeps hand-made values in them (like the reception rows).

- [ ] **Step 9: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_flow'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_pricing'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_translations'
```
Expected: PASS (2 new pure tests, 7 pricing tests; the PR 1 and PR 2 modules unchanged). If `test_the_receipts_own_valuation_charges_are_in_the_actual_cost` is refused by ERPNext at the receipt (for example a "Valuation" charge needing another account type), report the message; do not drop `item_tax_amount` from the formula. If a valuation rate in `test_after_the_voucher_the_actual_cost_is_what_erpnext_posted` differs by a cent, report the figures rather than loosening the test. Then run `test_dossier_pricing` once on `TENANT_SITE`.

- [ ] **Step 10: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): landed cost per item line and per item, estimated and actual

The estimate splits each cost line's best known amount over the item
lines; the actual reads what ERPNext posted into stock for each received
row once a voucher is submitted. One costing row per item on the new
Coût de revient tab.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Suggested prices and "Mettre à jour la liste de prix"

**Files:**
- Modify: `trade_import/dossier/rules.py`, `trade_import/dossier/pricing.py`, `trade_import/dossier/api.py`, `trade_import/trade_import/doctype/dossier_importation/{dossier_importation.json,dossier_importation.py,dossier_importation.js}`, `trade_import/trade_import/doctype/dossier_importation_prix/dossier_importation_prix.json`, `trade_import/trade_import/doctype/trade_import_settings/{trade_import_settings.json,trade_import_settings.py,trade_import_settings.js}`
- Test: `trade_import/tests/test_dossier_pricing.py` (append), `trade_import/tests/test_dossier_flow.py` (append)

**Interfaces:**
- Consumes: `pricing.prepare_costing` and the `prix` rows (Task 3); `access.require_price_update`, `access.IMPORT_MANAGER_ROLES` (Task 2); `PricingTestCase` (Task 3); `tests.utils.make_user`, `as_user` (Task 2).
- Produces: `rules.suggested_price`; `pricing.check_pricing_inputs`, `price_list_problem`, `price_precision`, `current_prices`, `set_prices`, `update_prices`; whitelisted `api.update_prices(dossier, prices)`; Dossier fields `liste_prix`, `taux_marge`; costing fields `prix_actuel`, `prix_suggere`; settings `taux_marge_defaut`, `liste_prix_vente_defaut`.

- [ ] **Step 1: Write the failing pure test** (append to `test_dossier_flow.py`)

```python
class TestSuggestedPrice(UnitTestCase):
	def test_a_markup_on_cost(self):
		self.assertEqual(rules.suggested_price(31.47, 25, 2), 39.34)
		self.assertEqual(rules.suggested_price(63.40, 25, 2), 79.25)
		self.assertEqual(rules.suggested_price(30.57, 25, 2), 38.21)

	def test_no_markup_gives_the_cost(self):
		self.assertEqual(rules.suggested_price(31.47, 0, 2), 31.47)
```

- [ ] **Step 2: Write the failing integration tests** (append to `test_dossier_pricing.py`; add `from trade_import.dossier import api, costs, pricing` and `from trade_import.tests.utils import as_user, make_user` to the imports)

```python
class PriceTestCase(PricingTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.clear_document_cache, "Trade Import Settings", "Trade Import Settings")

	def price_list(self, name="_Test DI Vente", currency=None, selling=1, buying=0):
		if not frappe.db.exists("Price List", name):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": name,
					"currency": currency or self.company_currency,
					"selling": selling,
					"buying": buying,
					"enabled": 1,
				}
			).insert(ignore_permissions=True)
		return name

	def item_price(self, item_code, price_list, rate, **fields):
		return frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": item_code,
				"price_list": price_list,
				"uom": frappe.db.get_value("Item", item_code, "stock_uom"),
				"price_list_rate": rate,
				**fields,
			}
		).insert(ignore_permissions=True)

	def priced_groupage(self):
		"""The worked example with a 25 % markup on the selling list, received and finalised."""
		dossier = self.groupage()
		dossier.liste_prix = self.price_list()
		dossier.taux_marge = 25
		dossier.save()
		self.receive_groupage(dossier)
		self.invoice_and_voucher(dossier)
		return dossier

	def prices_of(self, price_list, item_code):
		return frappe.get_all(
			"Item Price", filters={"price_list": price_list, "item_code": item_code}, pluck="price_list_rate"
		)


class TestSuggestedPrices(PriceTestCase):
	def test_the_estimate_gives_a_first_suggestion(self):
		dossier = self.groupage()
		dossier.liste_prix, dossier.taux_marge = self.price_list(), 25
		dossier.save()
		self.assertEqual([flt(row.prix_suggere) for row in dossier.prix], [38.21, 79.11])

	def test_the_actual_cost_gives_the_final_suggestion(self):
		dossier = self.priced_groupage()
		self.assertEqual([flt(row.prix_suggere) for row in dossier.prix], [39.34, 79.25])

	def test_the_current_price_is_the_one_in_force_today_on_the_dossier_list(self):
		selling = self.price_list()
		self.item_price(self.item_code, selling, 35)
		self.item_price(
			self.item_code, selling, 99, valid_from=frappe.utils.add_days(frappe.utils.nowdate(), 10)
		)
		self.item_price(self.item_code, self.price_list("_Test DI Vente 2"), 50)
		dossier = self.groupage()
		dossier.liste_prix = selling
		dossier.save()
		self.assertEqual([flt(row.prix_actuel) for row in dossier.prix], [35, 0])

	def test_a_new_dossier_takes_the_settings_defaults(self):
		selling = self.price_list()
		frappe.db.set_single_value(
			"Trade Import Settings", {"taux_marge_defaut": 25, "liste_prix_vente_defaut": selling}
		)
		frappe.clear_document_cache("Trade Import Settings", "Trade Import Settings")
		new = self.dossier()
		self.assertEqual((flt(new.taux_marge), new.liste_prix), (25, selling))
		self.assertEqual(flt(self.dossier(taux_marge=10).taux_marge), 10)  # a typed rate is kept

	def test_a_default_list_in_another_currency_is_not_applied(self):
		foreign = self.price_list("_Test DI Vente EUR", currency="EUR")
		frappe.db.set_single_value("Trade Import Settings", "liste_prix_vente_defaut", foreign)
		frappe.clear_document_cache("Trade Import Settings", "Trade Import Settings")
		self.assertFalse(self.dossier().liste_prix)

	def test_a_list_in_another_currency_is_refused(self):
		dossier = self.groupage()
		dossier.liste_prix = self.price_list("_Test DI Vente EUR", currency="EUR")
		with self.assertRaisesRegex(frappe.ValidationError, "devise de la société"):
			dossier.save()

	def test_a_buying_list_is_refused(self):
		dossier = self.groupage()
		dossier.liste_prix = self.price_list("_Test DI Achat", selling=0, buying=1)
		with self.assertRaisesRegex(frappe.ValidationError, "liste de vente"):
			dossier.save()

	def test_a_negative_markup_is_refused(self):
		dossier = self.groupage()
		dossier.taux_marge = -5
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			dossier.save()

	def test_the_settings_refuse_a_negative_markup_or_a_buying_list(self):
		# validate() alone: saving the settings would also create payable accounts (on_update)
		settings = frappe.get_single("Trade Import Settings")
		settings.taux_marge_defaut = -1
		with self.assertRaisesRegex(frappe.ValidationError, "négatif"):
			settings.validate()
		settings.taux_marge_defaut = 25
		settings.liste_prix_vente_defaut = self.price_list("_Test DI Achat", selling=0, buying=1)
		with self.assertRaisesRegex(frappe.ValidationError, "liste de vente"):
			settings.validate()


class TestPriceUpdate(PriceTestCase):
	def test_only_the_ticked_rows_are_written(self):
		dossier = self.priced_groupage()
		names = api.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		self.assertEqual(len(names), 1)
		self.assertEqual(self.prices_of("_Test DI Vente", self.item_code), [39.34])
		self.assertEqual(self.prices_of("_Test DI Vente", ITEM_B), [])
		dossier.reload()
		self.assertEqual(flt(dossier.prix[0].prix_actuel), 39.34)

	def test_an_edited_value_updates_the_same_item_price(self):
		dossier = self.priced_groupage()
		first = api.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])
		second = api.update_prices(dossier.name, frappe.as_json([{"item_code": self.item_code, "rate": 40}]))
		self.assertEqual(first, second)
		self.assertEqual(self.prices_of("_Test DI Vente", self.item_code), [40])

	def test_nothing_is_written_on_its_own(self):
		self.priced_groupage()  # receipts, invoice and voucher submitted
		self.assertEqual(frappe.db.count("Item Price", {"price_list": "_Test DI Vente"}), 0)

	def test_a_list_in_another_currency_is_refused_at_update(self):
		dossier = self.priced_groupage()
		frappe.db.set_value(
			"Dossier Importation",
			dossier.name,
			"liste_prix",
			self.price_list("_Test DI Vente EUR", currency="EUR"),
		)
		with self.assertRaisesRegex(frappe.ValidationError, "devise de la société"):
			api.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 39.34}])

	def test_what_the_update_refuses(self):
		dossier = self.priced_groupage()
		with self.assertRaisesRegex(frappe.ValidationError, "Cochez"):
			api.update_prices(dossier.name, [])
		with self.assertRaisesRegex(frappe.ValidationError, "pas dans ce dossier"):
			api.update_prices(dossier.name, [{"item_code": "_Test DI Freight", "rate": 10}])
		with self.assertRaisesRegex(frappe.ValidationError, "supérieur à zéro"):
			api.update_prices(dossier.name, [{"item_code": self.item_code, "rate": 0}])

	def test_an_import_manager_updates_prices_without_item_price_rights(self):
		dossier = self.priced_groupage()
		user = make_user("_test_di_import@example.com", "Responsable Import")
		with as_user(user):
			(name,) = api.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.25}])
		self.assertEqual(frappe.db.get_value("Item Price", name, ["owner", "price_list_rate"]), (user, 79.25))

	def test_a_purchase_manager_cannot_update_prices(self):
		dossier = self.priced_groupage()
		with as_user(make_user("_test_di_purchase_manager@example.com", "Purchase Manager")):
			with self.assertRaises(frappe.PermissionError):
				api.update_prices(dossier.name, [{"item_code": ITEM_B, "rate": 79.25}])
```

- [ ] **Step 3: Run to confirm failure**

Run `test_dossier_flow` and `test_dossier_pricing` on `generic.localhost`. Expected: `suggested_price` and `api.update_prices` missing; `liste_prix` not a field.

- [ ] **Step 4: Pure rule** (append to `rules.py`)

```python
def suggested_price(unit_cost: float, markup_percent: float, precision: int) -> float:
	"""Selling price at a markup on cost: unit cost x (1 + markup / 100), rounded to `precision`."""
	return flt(flt(unit_cost) * (1 + flt(markup_percent) / 100), precision)
```

- [ ] **Step 5: The fields**

`dossier_importation.json` (bump `modified` to `"2026-11-28 22:00:00"`): in `field_order` replace `"tab_cout_revient", "prix"` with `"tab_cout_revient", "liste_prix", "column_break_prix", "taux_marge", "section_prix", "prix"`, and append to `fields`:

```json
  {"fieldname": "liste_prix", "fieldtype": "Link", "label": "Liste de prix de vente", "options": "Price List", "description": "Les prix actuels, les prix suggérés et la mise à jour portent sur cette liste, en devise de la société."},
  {"fieldname": "column_break_prix", "fieldtype": "Column Break"},
  {"fieldname": "taux_marge", "fieldtype": "Percent", "label": "Taux de marge (%)", "description": "Prix suggéré = coût de revient unitaire × (1 + taux / 100)."},
  {"fieldname": "section_prix", "fieldtype": "Section Break", "label": "Coût de revient et prix par article"}
```

`dossier_importation_prix.json` (bump `modified` to `"2026-11-28 22:00:00"`): in `field_order` insert `"prix_actuel", "prix_suggere"` after `"source_cout"`, and append to `fields`:

```json
  {"fieldname": "prix_actuel", "fieldtype": "Currency", "in_list_view": 1, "label": "Prix actuel", "options": "Company:company:default_currency", "read_only": 1},
  {"fieldname": "prix_suggere", "fieldtype": "Currency", "in_list_view": 1, "label": "Prix suggéré", "options": "Company:company:default_currency", "read_only": 1}
```

`trade_import_settings.json` (add `"modified": "2026-11-28 22:00:00"` if the file has none, else bump it): in `field_order` insert after `"allow_negative_stock_comptable"`: `"pricing_section", "taux_marge_defaut", "liste_prix_vente_defaut"`, and add to `fields` after the `allow_negative_stock_comptable` field:

```json
  {
   "fieldname": "pricing_section",
   "fieldtype": "Section Break",
   "label": "Prix de vente suggérés"
  },
  {
   "description": "Proposé sur chaque nouveau dossier. Prix suggéré = coût de revient unitaire × (1 + taux / 100).",
   "fieldname": "taux_marge_defaut",
   "fieldtype": "Percent",
   "label": "Taux de marge par défaut (%)"
  },
  {
   "description": "Liste de vente proposée sur chaque nouveau dossier, si elle est en devise de la société du dossier.",
   "fieldname": "liste_prix_vente_defaut",
   "fieldtype": "Link",
   "label": "Liste de prix de vente par défaut",
   "options": "Price List"
  },
```

- [ ] **Step 6: The pricing code** (append to `pricing.py`; add `from frappe import _`, `from frappe.query_builder.functions import IfNull`, `from frappe.utils import flt, getdate` and `from trade_import.dossier import access, costs, rules, split` to its imports)

```python
def price_list_problem(price_list: str, company: str) -> str | None:
	"""Why a price list cannot take the Dossier's suggested prices, in French; None when it can."""
	values = frappe.db.get_value("Price List", price_list, ["currency", "selling", "enabled"], as_dict=True)
	name = frappe.bold(price_list)
	if not values:
		return _("La liste de prix {0} n'existe pas.").format(name)
	if not values.selling:
		return _("La liste de prix {0} n'est pas une liste de vente.").format(name)
	if not values.enabled:
		return _("La liste de prix {0} est désactivée.").format(name)
	currency = frappe.get_cached_value("Company", company, "default_currency")
	if values.currency != currency:
		return _(
			"La liste de prix {0} est en {1} : choisissez une liste de prix en {2}, la devise de la société."
		).format(name, values.currency, currency)
	return None


def check_pricing_inputs(doc) -> None:
	"""On a user save: the settings defaults for a new Dossier, then the markup and the price list."""
	if doc.is_new():
		if not flt(doc.get("taux_marge")):
			doc.taux_marge = flt(frappe.get_single_value("Trade Import Settings", "taux_marge_defaut"))
		if not doc.get("liste_prix"):
			default = frappe.get_single_value("Trade Import Settings", "liste_prix_vente_defaut")
			if default and not price_list_problem(default, doc.company):
				doc.liste_prix = default
	if flt(doc.get("taux_marge")) < 0:
		frappe.throw(_("Le taux de marge ne peut pas être négatif."), title=_("Taux de marge"))
	if doc.get("liste_prix"):
		problem = price_list_problem(doc.liste_prix, doc.company)
		if problem:
			frappe.throw(problem, title=_("Liste de prix"))


def price_precision(currency: str | None) -> int:
	"""The precision of Item Price's rate for `currency`: the suggested price is rounded to it."""
	from frappe.model.meta import get_field_precision

	return get_field_precision(frappe.get_meta("Item Price").get_field("price_list_rate"), currency=currency)


def current_prices(item_codes: list[str], price_list: str | None) -> dict[tuple[str, str], frappe._dict]:
	"""(item, unit) -> the Item Price in force today on the list, not tied to a customer, supplier or batch."""
	if not item_codes or not price_list:
		return {}
	price = frappe.qb.DocType("Item Price")
	today = getdate()
	rows = (
		frappe.qb.from_(price)
		.select(price.name, price.item_code, price.uom, price.price_list_rate)
		.where(
			(price.price_list == price_list)
			& price.item_code.isin(list(item_codes))
			& (IfNull(price.customer, "") == "")
			& (IfNull(price.supplier, "") == "")
			& (IfNull(price.batch_no, "") == "")
			& (price.valid_from.isnull() | (price.valid_from <= today))
			& (price.valid_upto.isnull() | (price.valid_upto >= today))
		)
		.orderby(price.valid_from, order=frappe.qb.desc)
		.orderby(price.modified, order=frappe.qb.desc)
		.run(as_dict=True)
	)
	found: dict[tuple[str, str], frappe._dict] = {}
	for row in rows:
		found.setdefault((row.item_code, row.uom), row)
	return found


def set_prices(doc) -> None:
	"""Current and suggested price of each costing row, on the Dossier's price list. Every save."""
	price_list = doc.get("liste_prix")
	currency = (
		frappe.db.get_value("Price List", price_list, "currency") if price_list else None
	) or frappe.get_cached_value("Company", doc.company, "default_currency")
	precision = price_precision(currency)
	current = current_prices([row.item_code for row in doc.prix], price_list)
	for row in doc.prix:
		hit = current.get((row.item_code, row.stock_uom))
		row.prix_actuel = flt(hit.price_list_rate, precision) if hit else 0
		row.prix_suggere = (
			rules.suggested_price(row.cout_unitaire, doc.taux_marge, precision)
			if flt(row.cout_unitaire) > 0
			else 0
		)


def update_prices(dossier: str, prices: list[dict]) -> list[str]:
	"""Write the ticked prices to the Dossier's selling price list; return the Item Price names.

	Called only from the "Mettre à jour la liste de prix" dialog: no hook or job calls it. `prices`
	holds the ticked rows only, as {"item_code", "rate"}, with the rate the user may have edited.
	"""
	doc = frappe.get_doc("Dossier Importation", dossier)
	doc.check_permission("read")
	access.require_price_update()
	wanted = {entry.get("item_code"): entry for entry in prices or []}
	if not wanted:
		frappe.throw(_("Cochez au moins un article."))
	if not doc.get("liste_prix"):
		frappe.throw(_("Choisissez d'abord la liste de prix de vente du dossier, puis enregistrez."))
	problem = price_list_problem(doc.liste_prix, doc.company)
	if problem:
		frappe.throw(problem, title=_("Liste de prix"))
	precision = price_precision(frappe.get_cached_value("Company", doc.company, "default_currency"))
	rows = {row.item_code: row for row in doc.prix}
	current = current_prices(list(rows), doc.liste_prix)
	written = []
	for code, entry in wanted.items():
		row = rows.get(code)
		if not row:
			frappe.throw(_("L'article {0} n'est pas dans ce dossier.").format(frappe.bold(code or "?")))
		rate = flt(entry.get("rate"), precision)
		if rate <= 0:
			frappe.throw(_("Le prix de l'article {0} doit être supérieur à zéro.").format(frappe.bold(code)))
		hit = current.get((code, row.stock_uom))
		if hit:
			price = frappe.get_doc("Item Price", hit.name)
			price.price_list_rate = rate
		else:
			price = frappe.get_doc(
				{
					"doctype": "Item Price",
					"item_code": code,
					"price_list": doc.liste_prix,
					"uom": row.stock_uom,
					"price_list_rate": rate,
				}
			)
		# access.require_price_update() is the gate: ERPNext gives Item Price to its master managers only
		price.save(ignore_permissions=True)
		written.append(price.name)
	# show the new current prices on the Dossier (a closed Dossier keeps its status)
	doc.flags.from_linked_document = True
	doc.save(ignore_permissions=True)
	return written
```

- [ ] **Step 7: Wire it** — `dossier_importation.py`: write `validate` exactly as in the Interfaces section (adds `pricing.check_pricing_inputs(self)` to the user-save branch and `pricing.set_prices(self)` after `prepare_costing`).

`api.py`: add `pricing` to `from trade_import.dossier import costs, rules` and append:

```python
@frappe.whitelist()
def update_prices(dossier: str, prices: list[dict] | str) -> list[str]:
	"""Write the ticked suggested prices to the Dossier's selling price list (the update dialog)."""
	if isinstance(prices, str):
		prices = json.loads(prices)
	return pricing.update_prices(dossier, prices)
```

`trade_import_settings.py`: add `flt` to `from frappe.utils import cint` and append to `validate`:

```python
		if flt(self.get("taux_marge_defaut")) < 0:
			frappe.throw(_("Le taux de marge par défaut ne peut pas être négatif."))
		if self.get("liste_prix_vente_defaut") and not frappe.db.get_value(
			"Price List", self.liste_prix_vente_defaut, "selling"
		):
			frappe.throw(
				_("La liste de prix {0} n'est pas une liste de vente.").format(
					frappe.bold(self.liste_prix_vente_defaut)
				)
			)
```

`trade_import_settings.js`: add before `refresh(frm) {`:

```javascript
	setup(frm) {
		frm.set_query("liste_prix_vente_defaut", () => ({ filters: { selling: 1, enabled: 1 } }));
	},
```

- [ ] **Step 8: The dialog** (`dossier_importation.js`)

At the top of the file, after `MANUAL_METHODS`:

```javascript
const IMPORT_MANAGER_ROLES = ["Responsable Import", "System Manager"];
```

Add a `setup` handler as the first entry of `frappe.ui.form.on("Dossier Importation", {`:

```javascript
	setup(frm) {
		frm.set_query("liste_prix", () => ({ filters: { selling: 1, enabled: 1 } }));
	},
```

In `refresh`, right after `const group = __("Actions");` (before the closed branch, so a closed Dossier can still update prices):

```javascript
		add_price_button(frm, group);
```

Append to the file:

```javascript
// Same rule as the server's access.require_price_update.
function can_update_prices() {
	return (
		frappe.user.has_role(IMPORT_MANAGER_ROLES) ||
		(frappe.model.can_create("Item Price") && frappe.model.can_write("Item Price"))
	);
}

function add_price_button(frm, group) {
	const suggested = (frm.doc.prix || []).some((row) => flt(row.prix_suggere) > 0);
	if (!frm.doc.liste_prix || !suggested || !can_update_prices()) return;
	frm.add_custom_button(__("Mettre à jour la liste de prix"), () => show_price_dialog(frm), group);
}

function show_price_dialog(frm) {
	save_first(frm, () => {
		const rows = (frm.doc.prix || [])
			.filter((row) => flt(row.prix_suggere) > 0)
			.map((row) => ({
				item_code: row.item_code,
				stock_uom: row.stock_uom,
				source_cout: row.source_cout,
				cout_unitaire: row.cout_unitaire,
				prix_actuel: row.prix_actuel,
				prix: row.prix_suggere,
			}));
		const dialog = new frappe.ui.Dialog({
			title: __("Mettre à jour la liste de prix"),
			size: "extra-large",
			fields: [
				{
					fieldname: "liste_prix",
					fieldtype: "Link",
					options: "Price List",
					label: __("Liste de prix"),
					default: frm.doc.liste_prix,
					read_only: 1,
				},
				{
					fieldname: "aide",
					fieldtype: "HTML",
					options: `<p class="text-muted">${__(
						"Cochez les articles à mettre à jour et corrigez le prix si besoin. Rien n'est écrit pour les lignes non cochées."
					)}</p>`,
				},
				{
					fieldname: "rows",
					fieldtype: "Table",
					label: __("Prix suggérés"),
					cannot_add_rows: true,
					cannot_delete_rows: true,
					in_place_edit: true,
					data: rows,
					fields: [
						{ fieldname: "item_code", fieldtype: "Link", options: "Item", label: __("Article"), in_list_view: 1, read_only: 1 },
						{ fieldname: "stock_uom", fieldtype: "Link", options: "UOM", label: __("Unité"), in_list_view: 1, read_only: 1 },
						{ fieldname: "source_cout", fieldtype: "Data", label: __("Source"), in_list_view: 1, read_only: 1 },
						{ fieldname: "cout_unitaire", fieldtype: "Currency", label: __("Coût de revient"), in_list_view: 1, read_only: 1 },
						{ fieldname: "prix_actuel", fieldtype: "Currency", label: __("Prix actuel"), in_list_view: 1, read_only: 1 },
						{ fieldname: "prix", fieldtype: "Currency", label: __("Nouveau prix"), in_list_view: 1 },
					],
				},
			],
			primary_action_label: __("Mettre à jour"),
			primary_action() {
				const chosen = dialog.fields_dict.rows.grid.get_selected_children();
				if (!chosen.length) {
					frappe.msgprint(__("Cochez au moins un article."));
					return;
				}
				frappe.call({
					method: "trade_import.dossier.api.update_prices",
					args: {
						dossier: frm.doc.name,
						prices: chosen.map((row) => ({ item_code: row.item_code, rate: row.prix })),
					},
					freeze: true,
					callback: ({ message }) => {
						dialog.hide();
						frappe.show_alert({
							message: __("{0} prix mis à jour sur {1}", [
								(message || []).length,
								frappe.utils.escape_html(frm.doc.liste_prix),
							]),
							indicator: "green",
						});
						frm.reload_doc();
					},
				});
			},
		});
		dialog.show();
	});
}
```

- [ ] **Step 9: Migrate, run, build**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_flow'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_pricing'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_importation'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
$BENCH 'cd frappe-bench/apps/trade_import/trade_import/trade_import/doctype/dossier_importation && node --check dossier_importation.js'
```
Expected: PASS (2 new pure tests; 9 + 7 new pricing tests; the PR 1 and PR 2 modules unchanged, because a new Dossier with no settings defaults keeps a 0 % markup and no list). If `frappe.db.set_single_value` with a dict is not accepted, call it once per field. If ERPNext refuses the future-dated Item Price as a duplicate, give it also `valid_upto` 20 days ahead and report it. Then run `test_dossier_pricing` once on `TENANT_SITE`.

- [ ] **Step 10: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): suggested prices at a markup on cost, price list update dialog

Taux de marge (%) per Dossier, with a default in Trade Import
Settings. The dialog writes Item Price only for the ticked rows, on the
Dossier's selling price list in company currency; nothing runs on its own.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: "Rouvrir le dossier"

**Files:**
- Modify: `trade_import/dossier/api.py`, `trade_import/trade_import/doctype/dossier_importation/dossier_importation.js`
- Test: `trade_import/tests/test_dossier_costs.py` (append `TestReopen`)

**Interfaces:**
- Consumes: `access.require_import_manager`, `access.IMPORT_MANAGER_ROLES` (Task 2), `api.close_dossier`, `costs.create_voucher`, `rules.STATUS_*` (PR 2), `tests.utils.make_user`, `as_user`; the `IMPORT_MANAGER_ROLES` JS constant (Task 4).
- Produces: whitelisted `api.reopen_dossier(dossier, reason) -> str`.

- [ ] **Step 1: Write the failing tests** (append to `test_dossier_costs.py`; add `from trade_import.tests.utils import as_user, make_user` to its imports)

```python
class TestReopen(CostTestCase):
	def closed_dossier(self):
		frappe.db.set_value("Item", self.item_code, {"weight_per_unit": 2, "weight_uom": "Kg"})
		dossier = self.received_dossier()
		self.cost_invoice(dossier, ("Fret international", 400))
		frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name)).submit()
		api.close_dossier(dossier.name)
		dossier.reload()
		self.assertEqual(dossier.status, "Clôturé")
		return dossier

	def comments(self, dossier):
		return frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Dossier Importation",
				"reference_name": dossier.name,
				"comment_type": "Comment",
			},
			pluck="content",
		)

	def test_reopening_logs_the_reason_and_computes_the_status_again(self):
		dossier = self.closed_dossier()
		status = api.reopen_dossier(dossier.name, "  Redressement des droits de douane  ")
		self.assertEqual(status, "Coûts finalisés")
		self.assertEqual(
			frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Coûts finalisés"
		)
		self.assertEqual(
			self.comments(dossier), ["Dossier rouvert. Motif : Redressement des droits de douane"]
		)

	def test_a_late_cost_is_accepted_after_reopening(self):
		dossier = self.closed_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "clôturé"):
			self.cost_invoice(dossier, ("Droits de douane", 120))
		api.reopen_dossier(dossier.name, "Redressement des droits de douane")
		late = self.cost_invoice(dossier, ("Droits de douane", 120))
		dossier.reload()
		self.assertEqual(dossier.status, "Réceptionné")  # a late invoice reopens the costs
		voucher = frappe.get_doc("Landed Cost Voucher", costs.create_voucher(dossier.name))
		self.assertEqual([row.vendor_invoice for row in voucher.vendor_invoices], [late.name])

	def test_a_reason_is_required(self):
		dossier = self.closed_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "motif"):
			api.reopen_dossier(dossier.name, "   ")
		self.assertEqual(frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Clôturé")

	def test_only_a_closed_dossier_can_be_reopened(self):
		dossier = self.received_dossier()
		with self.assertRaisesRegex(frappe.ValidationError, "n'est pas clôturé"):
			api.reopen_dossier(dossier.name, "Essai")

	def test_other_roles_cannot_reopen(self):
		dossier = self.closed_dossier()
		with as_user(make_user("_test_di_purchase_manager@example.com", "Purchase Manager")):
			with self.assertRaises(frappe.PermissionError):
				api.reopen_dossier(dossier.name, "Redressement")
		self.assertEqual(frappe.db.get_value("Dossier Importation", dossier.name, "status"), "Clôturé")

	def test_an_import_manager_can_reopen(self):
		dossier = self.closed_dossier()
		with as_user(make_user("_test_di_import@example.com", "Responsable Import")):
			self.assertEqual(api.reopen_dossier(dossier.name, "Redressement"), "Coûts finalisés")

	def test_the_reason_is_escaped_in_the_comment(self):
		dossier = self.closed_dossier()
		api.reopen_dossier(dossier.name, "<b>Redressement</b>")
		self.assertEqual(self.comments(dossier), ["Dossier rouvert. Motif : &lt;b&gt;Redressement&lt;/b&gt;"])
```

- [ ] **Step 2: Run to confirm failure**

Run `trade_import.tests.test_dossier_costs` on `generic.localhost`. Expected: `AttributeError: ... reopen_dossier`.

- [ ] **Step 3: Write `reopen_dossier`** (`api.py`; add `access` to `from trade_import.dossier import ...`)

```python
@frappe.whitelist()
def reopen_dossier(dossier: str, reason: str) -> str:
	"""Reopen a closed Dossier: an import manager only, with a reason logged as a comment.

	The status is computed again from the documents, as for any refresh, so a Dossier whose costs
	are still covered goes back to "Coûts finalisés" and a late cost then reopens the costs.
	"""
	access.require_import_manager(_("Seul un responsable des importations peut rouvrir un dossier."))
	doc = frappe.get_doc("Dossier Importation", dossier, for_update=True)
	doc.check_permission("write")
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Indiquez le motif de la réouverture."), title=_("Motif requis"))
	if doc.status != rules.STATUS_CLOSED:
		frappe.throw(_("Le dossier {0} n'est pas clôturé.").format(frappe.bold(doc.name)))
	doc.status = None  # compute_status keeps "Clôturé"; cleared, the save computes it again
	doc.flags.from_linked_document = True
	doc.save()
	doc.add_comment("Comment", _("Dossier rouvert. Motif : {0}").format(frappe.utils.escape_html(reason)))
	return doc.status
```

- [ ] **Step 4: The button** (`dossier_importation.js`)

In the closed branch of `refresh`, before `return;`:

```javascript
			if (frappe.user.has_role(IMPORT_MANAGER_ROLES)) {
				frm.add_custom_button(__("Rouvrir le dossier"), () => reopen_dossier(frm), group);
			}
```

In `close_dossier`, change the confirm text to:

```javascript
			frappe.confirm(__("Clôturer ce dossier ? Seul un responsable des importations pourra le rouvrir."), () => {
```

Append:

```javascript
function reopen_dossier(frm) {
	frappe.prompt(
		[
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Motif de la réouverture"),
				reqd: 1,
			},
		],
		({ reason }) => {
			frappe.call({
				method: "trade_import.dossier.api.reopen_dossier",
				args: { dossier: frm.doc.name, reason },
				freeze: true,
				callback: () => frm.reload_doc(),
			});
		},
		__("Rouvrir le dossier"),
		__("Rouvrir")
	);
}
```

- [ ] **Step 5: Run and build**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_costs'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
$BENCH 'cd frappe-bench/apps/trade_import/trade_import/trade_import/doctype/dossier_importation && node --check dossier_importation.js'
```
Expected: PASS (7 new tests). If the comment content comes back wrapped (for example in `<p>`), compare with `assertIn` on the escaped reason and report it. Then run `test_dossier_costs` once on `TENANT_SITE`.

- [ ] **Step 6: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): Rouvrir le dossier, for import managers, with a logged reason

The status is computed again; a late cost is accepted after reopening.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: The two reports

**Files:**
- Create: `trade_import/trade_import/report/dossier_importation_tracking/{__init__.py,dossier_importation_tracking.json,dossier_importation_tracking.py,dossier_importation_tracking.js}`, `trade_import/trade_import/report/landed_cost_per_item/{__init__.py,landed_cost_per_item.json,landed_cost_per_item.py,landed_cost_per_item.js}`, `trade_import/tests/test_dossier_reports.py`
- Modify: `trade_import/translations/fr.csv`

**Interfaces:**
- Consumes: Dossier fields (PR 1, PR 2), the `prix` rows (Tasks 3 and 4), `PricingTestCase` (Task 3), `tests.utils` (Task 2).
- Produces: Script Reports `Dossier Importation Tracking` ("Suivi des dossiers d'importation") and `Landed Cost per Item` ("Coût de revient par article"); pure helpers `gap_percent(estimate, actual)` and `transit_days(departed, arrived, today)` in the tracking report module.

- [ ] **Step 1: Write the failing tests** — `trade_import/tests/test_dossier_reports.py`:

```python
import frappe
from frappe.tests import UnitTestCase
from frappe.utils import flt, getdate

from trade_import.dossier import api
from trade_import.tests.test_dossier_pricing import ITEM_B, PricingTestCase
from trade_import.tests.utils import as_user, make_user
from trade_import.trade_import.report.dossier_importation_tracking import (
	dossier_importation_tracking as tracking,
)
from trade_import.trade_import.report.landed_cost_per_item import landed_cost_per_item as per_item

READERS = {"System Manager", "Responsable Import", "Purchase Manager", "Purchase User", "Accounts User"}


class TestTrackingRules(UnitTestCase):
	def test_gap_percent(self):
		self.assertEqual(tracking.gap_percent(450, 500), 11.11)
		self.assertIsNone(tracking.gap_percent(0, 500))
		self.assertIsNone(tracking.gap_percent(450, 0))

	def test_transit_days(self):
		today = getdate("2026-11-28")
		self.assertEqual(tracking.transit_days(getdate("2026-11-01"), getdate("2026-11-15"), today), 14)
		self.assertEqual(tracking.transit_days(getdate("2026-11-20"), None, today), 8)  # still at sea
		self.assertIsNone(tracking.transit_days(None, None, today))


class TestTrackingReport(PricingTestCase):
	def shipped(self):
		"""2700 of goods, estimates 400 + 50, invoices 440 + 60, departed 1 Nov, arrived 15 Nov."""
		order = self.order()
		dossier = self.dossier()
		api.add_order_lines(dossier.name, [order.items[0].name])
		dossier.reload()
		dossier.date_depart_reelle, dossier.date_arrivee_reelle = "2026-11-01", "2026-11-15"
		dossier.append("frais", {"type_frais": "Fret international", "montant_estime": 400})
		dossier.append("frais", {"type_frais": "Assurance", "montant_estime": 50})
		dossier.save()
		self.cost_invoice(dossier, ("Fret international", 440), ("Assurance", 60))
		return dossier

	def run_report(self, **filters):
		columns, data = tracking.execute({"company": self.company, **filters})
		return columns, {row.name: row for row in data}

	def test_one_row_per_dossier_with_costs_gap_and_transit(self):
		dossier = self.shipped()
		_columns, rows = self.run_report()
		row = rows[dossier.name]
		self.assertEqual(row.status, "En dédouanement")
		self.assertEqual(
			(flt(row.total_valeur_mad), flt(row.total_frais_estime), flt(row.total_frais_reel)),
			(2700, 450, 500),
		)
		self.assertEqual((flt(row.ecart_pct), row.jours_transit), (11.11, 14))

	def test_filters(self):
		dossier = self.shipped()
		self.assertIn(dossier.name, self.run_report(status="En dédouanement")[1])
		self.assertNotIn(dossier.name, self.run_report(status="Commandé")[1])
		self.assertIn(dossier.name, self.run_report(supplier=self.supplier_a)[1])
		self.assertNotIn(dossier.name, self.run_report(supplier=self.supplier_b)[1])

	def test_the_columns_are_in_french(self):
		columns, _rows = self.run_report()
		labels = {column["fieldname"]: column["label"] for column in columns}
		self.assertEqual(
			(labels["total_frais_reel"], labels["jours_transit"]), ("Frais réels", "Jours de transit")
		)

	def test_a_company_is_required(self):
		with self.assertRaisesRegex(frappe.ValidationError, "société"):
			tracking.execute({})

	def test_an_accounts_user_sees_the_dossiers(self):
		dossier = self.shipped()
		with as_user(make_user("_test_di_accounts@example.com", "Accounts User")):
			self.assertIn(dossier.name, self.run_report()[1])

	def test_the_report_is_for_the_dossier_readers(self):
		roles = {row.role for row in frappe.get_doc("Report", "Dossier Importation Tracking").roles}
		self.assertEqual(roles, READERS)


class TestLandedCostReport(PricingTestCase):
	def test_the_actual_unit_cost_per_item_and_dossier(self):
		dossier = self.receive_groupage(self.groupage())
		self.invoice_and_voucher(dossier)
		_columns, data, _message, chart = per_item.execute(
			{"company": self.company, "item_code": self.item_code}
		)
		mine = [row for row in data if row.dossier == dossier.name]
		self.assertEqual(
			[(row.item_code, flt(row.cout_unitaire), row.source_cout) for row in mine],
			[(self.item_code, 31.47, "Réel")],
		)
		self.assertEqual(mine[0].date_reception, getdate())
		self.assertEqual(chart["type"], "line")

	def test_actual_only_leaves_out_the_estimates(self):
		estimated = self.groupage()  # nothing received
		_columns, data, _message, _chart = per_item.execute({"company": self.company, "reel_seulement": 1})
		self.assertNotIn(estimated.name, {row.dossier for row in data})
		_columns, data, _message, _chart = per_item.execute({"company": self.company, "item_code": ITEM_B})
		self.assertEqual(
			[(row.dossier, flt(row.cout_unitaire)) for row in data if row.dossier == estimated.name],
			[(estimated.name, 63.29)],
		)

	def test_the_report_is_for_the_dossier_readers(self):
		roles = {row.role for row in frappe.get_doc("Report", "Landed Cost per Item").roles}
		self.assertEqual(roles, READERS)
```

- [ ] **Step 2: Run to confirm failure**

Run `trade_import.tests.test_dossier_reports` on `generic.localhost`. Expected: ImportError (no report modules).

- [ ] **Step 3: "Suivi des dossiers d'importation"**

`dossier_importation_tracking.json`:

```json
{
 "add_total_row": 0,
 "columns": [],
 "creation": "2026-11-28 23:00:00",
 "disable_prepared_report": 0,
 "disabled": 0,
 "docstatus": 0,
 "doctype": "Report",
 "filters": [],
 "idx": 0,
 "is_standard": "Yes",
 "modified": "2026-11-28 23:00:00",
 "modified_by": "Administrator",
 "module": "Trade Import",
 "name": "Dossier Importation Tracking",
 "owner": "Administrator",
 "prepared_report": 0,
 "ref_doctype": "Dossier Importation",
 "report_name": "Dossier Importation Tracking",
 "report_type": "Script Report",
 "roles": [
  {"role": "System Manager"},
  {"role": "Responsable Import"},
  {"role": "Purchase Manager"},
  {"role": "Purchase User"},
  {"role": "Accounts User"}
 ]
}
```

`dossier_importation_tracking.py`:

```python
"""Suivi des dossiers d'importation: one row per Dossier, read-only (CHW-106)."""

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, flt, getdate

DATE_FIELDS = (
	("date_depart_prevue", _("Départ prévu")),
	("date_depart_reelle", _("Départ réel")),
	("date_arrivee_prevue", _("Arrivée prévue")),
	("date_arrivee_reelle", _("Arrivée réelle")),
	("date_dedouanement_prevue", _("Dédouanement prévu")),
	("date_dedouanement_reelle", _("Dédouanement réel")),
	("date_reception_prevue", _("Réception prévue")),
	("date_reception_reelle", _("Réception réelle")),
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.company:
		frappe.throw(_("Choisissez une société."))
	return get_columns(), get_data(filters)


def gap_percent(estimate: float, actual: float) -> float | None:
	"""(actual - estimate) / estimate in %, once both are known."""
	if not flt(estimate) or not flt(actual):
		return None
	return flt((flt(actual) - flt(estimate)) / flt(estimate) * 100, 2)


def transit_days(departed, arrived, today) -> int | None:
	"""Days from the actual departure to the actual arrival, or to today while still in transit."""
	if not departed:
		return None
	return date_diff(arrived or today, departed)


def get_columns() -> list[dict]:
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
		{"fieldname": field, "label": label, "fieldtype": "Date", "width": 105}
		for field, label in DATE_FIELDS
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
			filters={"supplier": filters.supplier, "parenttype": "Dossier Importation"},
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
		*(field for field, _label in DATE_FIELDS),
	]
	# get_list: the user's own read rights on the Dossier apply
	rows = frappe.get_list(
		"Dossier Importation",
		filters=conditions,
		fields=fields,
		order_by="creation desc",
		limit_page_length=0,
	)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	today = getdate()
	for row in rows:
		row.currency = currency
		row.ecart_pct = gap_percent(row.total_frais_estime, row.total_frais_reel)
		row.jours_transit = transit_days(row.date_depart_reelle, row.date_arrivee_reelle, today)
	return rows
```

`dossier_importation_tracking.js`:

```javascript
frappe.query_reports["Dossier Importation Tracking"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Société"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("company"),
		},
		{
			fieldname: "status",
			label: __("Statut"),
			fieldtype: "Select",
			options: "\nBrouillon\nCommandé\nEn transit\nEn dédouanement\nRéceptionné\nCoûts finalisés\nClôturé",
		},
		{ fieldname: "supplier", label: __("Fournisseur"), fieldtype: "Link", options: "Supplier" },
		{ fieldname: "port_arrivee", label: __("Port d'arrivée"), fieldtype: "Data" },
		{ fieldname: "from_date", label: __("Créé du"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("Créé au"), fieldtype: "Date" },
	],
};
```

- [ ] **Step 4: "Coût de revient par article"**

`landed_cost_per_item.json`: the same as the tracking JSON with `"name"` and `"report_name"` set to `"Landed Cost per Item"` (same roles, `ref_doctype`, `module`, timestamps).

`landed_cost_per_item.py`:

```python
"""Coût de revient par article: the landed cost per stock unit per item and Dossier, over time (CHW-106)."""

import frappe
from frappe import _

from trade_import.dossier import rules


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.company:
		frappe.throw(_("Choisissez une société."))
	data = get_data(filters)
	return get_columns(), data, None, get_chart(filters, data)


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
			"width": 140,
		},
		{"fieldname": "source_cout", "label": _("Source"), "fieldtype": "Data", "width": 80},
		{
			"fieldname": "currency",
			"label": _("Devise"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]


def get_data(filters) -> list[frappe._dict]:
	# get_list: only the Dossiers the user may read
	dossiers = {
		row.name: row.status
		for row in frappe.get_list(
			"Dossier Importation",
			filters={"company": filters.company},
			fields=["name", "status"],
			limit_page_length=0,
		)
	}
	if not dossiers:
		return []
	conditions = {
		"parenttype": "Dossier Importation",
		"parentfield": "prix",
		"parent": ("in", list(dossiers)),
	}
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
	rows = frappe.get_all(
		"Dossier Importation Prix",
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
		],
		order_by="date_reception asc, parent asc, idx asc",
	)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	for row in rows:
		row.status = dossiers.get(row.dossier)
		row.currency = currency
	return rows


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
```

If Frappe v16 refuses the `"parent as dossier"` alias in `fields`, select `"parent"` and set `row.dossier = row.parent` in the loop.

`landed_cost_per_item.js`:

```javascript
frappe.query_reports["Landed Cost per Item"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Société"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("company"),
		},
		{ fieldname: "item_code", label: __("Article"), fieldtype: "Link", options: "Item" },
		{ fieldname: "from_date", label: __("Reçu du"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("Reçu au"), fieldtype: "Date" },
		{ fieldname: "reel_seulement", label: __("Coûts réels seulement"), fieldtype: "Check", default: 0 },
	],
};
```

Both report folders get an empty `__init__.py`. Append to `translations/fr.csv`:

```
Dossier Importation Tracking,Suivi des dossiers d'importation
Landed Cost per Item,Coût de revient par article
```

- [ ] **Step 5: Migrate and run**

```bash
$BENCH 'cd frappe-bench && bench --site generic.localhost migrate'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_dossier_reports'
$BENCH 'cd frappe-bench && bench --site generic.localhost run-tests --module trade_import.tests.test_translations'
$BENCH 'cd frappe-bench && bench build --app trade_import && bench --site generic.localhost clear-cache'
```
Expected: PASS (11 report tests, 3 translation tests). Then run `test_dossier_reports` once on `TENANT_SITE` (the reports read the site's Dossiers; the tests assert on their own records only and print nothing).

- [ ] **Step 6: Commit**

```bash
cd apps/trade_import && pre-commit run --all-files
git add -A && git commit -m "feat(CHW-106): Suivi des dossiers d'importation and Coût de revient par article reports

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Verify, amend the spec, review and open the PR

**Files:**
- Modify: `docs/specs/2026-11-26-dossier-importation-design.md`

- [ ] **Step 1: Every module, one at a time, on both sites**

```bash
MODULES="test_dossier_flow test_dossier_split test_dossier_importation test_dossier_costs test_dossier_pricing test_dossier_permissions test_dossier_reports test_translations test_install test_stock_comptable test_stock_comptable_integrity test_foreign_payables"
for s in generic.localhost TENANT_SITE; do
  $BENCH "cd frappe-bench && bench --site $s migrate"
  for m in $MODULES; do
    $BENCH "cd frappe-bench && bench --site $s run-tests --module trade_import.tests.$m 2>&1 | grep -E '^(OK|Ran|FAILED)'"
  done
done
```
Expected: `OK` for every module on both sites. Record the count per module for the PR.

- [ ] **Step 2: No records left on the tenant site (counts only)**

```bash
$BENCH 'cd frappe-bench && bench --site TENANT_SITE mariadb -e "select count(*) from tabSupplier where name like \"_Test DI%\"; select count(*) from \`tabPrice List\` where name like \"_Test DI%\"; select count(*) from \`tabItem Price\` where price_list like \"_Test DI%\"; select count(*) from tabUser where name like \"_test_di_%\"; select count(*) from tabCompany where name like \"_Test DI%\""'
```
Expected: five zeros. Do not run any query that prints rows on this site.

- [ ] **Step 3: Fixtures round trip** (on `generic.localhost`, never the tenant site)

`bench --site generic.localhost export-fixtures --app trade_import`, then `git status --short` and read the diff: `role.json` holds the one Role with the same values; `custom_field.json` and `type_frais_importation.json` keep their records (formatting changes only). Keep the exported formatting and commit it with Step 5. Run `bench --site generic.localhost migrate` a second time: no new diff.

- [ ] **Step 4 (controller): Browser check in French on `generic.localhost`**

A subagent cannot do this; the controller does it with the Playwright MCP. Seed with the test helpers' figures (fictional), then restore the site:
- a closed Dossier's form is read-only (no Save, fields locked), "Rouvrir le dossier" asks for a reason, and the comment appears in the timeline;
- the "Coût de revient" tab shows the per-item rows, "Estimé" before the voucher and "Réel" after;
- "Mettre à jour la liste de prix": tick one of two rows, edit its value, check that only that Item Price exists;
- as a user with only "Responsable Import" and "Purchase User": "Finaliser les coûts" shows the "créé en brouillon" message;
- both reports open from the module with French titles and columns.

- [ ] **Step 5: Amend the spec** (`docs/specs/2026-11-26-dossier-importation-design.md`)

- Data model, header: "target margin %" becomes `taux_marge`, "Taux de marge (%)", a markup on cost; add `liste_prix` (selling price list, company currency).
- Article "Cost results": the four fields as built and the estimate and actual formulas (from this plan's formula section, without the worked example). "Pricing": moved to the new table `Dossier Importation Prix`, one row per item (Item Price is per item and unit).
- Trade Import Settings: `taux_marge_defaut`, `liste_prix_vente_defaut` (applied to a new Dossier when the list is in its company's currency).
- Status: "Clôturé" can be reopened by "Rouvrir le dossier" (Responsable Import, System Manager), with a required reason logged as a comment; the status is computed again.
- Flow 5 "Prix": the formula, the dialog (ticked rows only, editable values, the Dossier's selling list, company currency only, never on its own), who may update.
- Reports: names `Dossier Importation Tracking` / `Landed Cost per Item` with their French names; the columns and filters as built.
- Permissions: as built, including the "Responsable Import" path for finalising and prices without Custom DocPerm, submitting the voucher with ERPNext's own rights, Journal Entry rights unchanged, the role given on top of Purchase User, Purchase Manager keeping create.
- Add "Built in PR 3" (the items above, the PR 2 hardening of Task 1) with its open follow-ups; "Delivery": PR 3 as built.

- [ ] **Step 6 (controller): Reviews**

Run the `frappe-reviewer` and the `accounting-checker` subagents on `git diff main...HEAD` (the checker on the landed cost formula, reading `landed_cost_voucher_amount`, `item_tax_amount` and `amount_difference_with_purchase_invoice`, the estimate's fallbacks, the rounding of the suggested price, and the Item Price writes). Fix every finding that is a defect, rerun Step 1 for the modules touched, commit.

- [ ] **Step 7 (controller): Push and open the PR**

```bash
cd apps/trade_import
git add -A && git commit -m "docs(CHW-106): Dossier spec as built in PR 3

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push -u origin chw-106-pr3-pricing
gh pr create --repo r0b0t007/trade_import --base main --title "CHW-106: Dossier Importation, landed cost, prices, reports and role (PR 3 of 3)" --body-file <description file>
```

The description lists what changed (the PR 2 hardening, the role and permissions, landed cost per line and per item, suggested prices and the update dialog, reopening, the two reports), what was verified (test counts per module on both sites, the browser check, no leftovers, the fixtures round trip), what is not verified (CI on this branch), the decisions that differ from the spec (from this plan's decisions section), and the PR 2 follow-ups still open (cash receipt File deletion and sharing, fixtures resetting tenant cost-type values, the voucher lock and snapshot isolation, hand-built credit notes or Journal Entries without a cost type, "Montant manuel" on a second voucher, packing weights after a first voucher, the parked accountant questions). It names no tenant site or client. End it with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Wait for green CI before merging.

- [ ] **Step 8 (controller): Linear**

Update CHW-106: what PR 3 changed, how it was verified (the counts of Step 1), the PR link, and the follow-ups.

---

## Self-review

**Spec coverage (PR 3 scope, Delivery item 3).**

| Spec item | Task |
| -- | -- |
| Article "Cost results": estimated and actual cost share, landed cost per stock unit | 3 |
| "Coût de revient" tab: landed cost and pricing per item | 3, 4 |
| Flow 5 "Prix": current price, suggested price, rounding | 4 |
| "Mettre à jour la liste de prix": dialog, ticked rows only, never on its own | 4 |
| Header target margin % with a default; settings default margin and price list | 4 |
| Reports "Suivi des dossiers d'importation" and "Coût de revient par article" | 6 |
| Permissions: role, Dossier rights, Accounts User read, fixtures | 2 |
| Tests: "the price suggestion, and the price list update for the ticked rows only" | 4 |
| Owner decision 2 (reopen) | 5 |
| Owner decision 3 (PR 2 hardening) | 1 |
| Spec as built | 7 |

Not in this plan, on purpose: a dashboard page and number cards (CHW-115), the PR 2 follow-ups the owner did not pick for Task 1 (they stay listed in the PR), customs TVA and CGNC accounts (parked).

**Placeholder scan.** No TBD. Every code step shows the code; JSON edits give the exact lines and where they go. The `<description file>` in Task 7 is the controller's own file, with its content listed in the step. Where ERPNext may behave differently from what a test expects (repost of a cost centre change, a valuation charge on a receipt, a future-dated Item Price, the `parent as` alias, comment wrapping), the step says what to report or the one fallback to use.

**Type consistency.** `landed_unit_cost(value, charges, stock_qty, precision)` and `suggested_price(unit_cost, markup_percent, precision)` are called with those arguments in `pricing.py` and tested in `test_dossier_flow.py`. `current_prices` keys are `(item_code, uom)` in `set_prices` and `update_prices`, with `row.stock_uom`. `rules.SOURCE_ESTIMATE` / `SOURCE_ACTUAL` are "Estimé" / "Réel", the Select options of `source_cout`, the report filter and the tests. `access.IMPORT_MANAGER_ROLES` matches the JS `IMPORT_MANAGER_ROLES`. `make_user` / `as_user` come from `tests/utils.py` everywhere, with the same e-mail per role set. `PricingTestCase` helpers (`groupage`, `receive_groupage`, `invoice_and_voucher`) are defined in Task 3 and used in Tasks 4 and 6. The `prix` table and the field names are the same in the JSON, `pricing.py`, the JS dialog and the report.

**Known risks while executing.**
- Task 1's cost centre and project tests go through ERPNext's after-submit repost, which needs Purchase Invoice in the repost allowed types; the helper adds it inside the savepoint.
- Task 2 relies on ERPNext's Landed Cost Voucher validation not checking the user's own rights; if it does, the step says to report rather than add core rights.
- Task 3's valuation charge test depends on the test company's "Expenses Included In Valuation" account.
- Tasks 1, 4 and 5 change the form script, which no test covers: the controller's browser check in Task 7 is the proof.
