# Dossier Importation: design

Linear: CHW-106. App: `trade_import` (generic, ADR 0001). Approved with the owner on 2026-11-26.

## Goal

One document per shipment (one container or air consignment) that the import team works from, start to finish:

1. Pull in the goods from one or more purchase orders.
2. Track the shipment through transport and customs.
3. Collect the import costs, estimated and then actual.
4. Spread the costs over the items, each cost with its own method.
5. Post the real landed cost into stock valuation through ERPNext's Landed Cost Voucher.
6. Show the landed cost per item, and the selling price at a markup on cost.

## Decisions

| Topic | Decision |
| -- | -- |
| Cost entry | Estimated cost lines on the Dossier when ordering, replaced by the actual costs from the purchase invoices linked to the Dossier. |
| Cost split | One method per cost line: value, quantity, weight, volume, percentage, or a manual amount per item. |
| Weight and volume | Entered per line from the packing list. When empty, taken from the item card × quantity: weight from ERPNext's `weight_per_unit`, volume from a new item field. |
| Shipment content | Groupage: several suppliers and currencies in one Dossier. Each line keeps its order's currency and exchange rate. |
| Selling prices | The Dossier suggests a price at a markup on cost ("Taux de marge"). A button updates the Dossier's selling price list after review. Nothing changes on its own. |
| Valuation | ERPNext's Landed Cost Voucher with "Distribute Manually", filled with the Dossier's computed amounts. ERPNext posts the GL and stock entries and reposts. |
| Accounting choices | Standard ERPNext accounts ("Expenses Included In Valuation"). No dependency on the CGNC chart or the accountant (parked, CHW-101). |

## Data model

### Dossier Importation (DocType, not submittable)

- **Naming:** `DI-.YYYY.-.#####`.
- **Header:**
  - company, status (see below);
  - transport mode (Maritime, Aérien, Routier, Multimodal), Incoterm (ERPNext's Incoterm DocType);
  - carrier, forwarder (both Supplier), ports of loading and arrival (Data);
  - BL/AWB number, DUM number, container numbers (Small Text);
  - `taux_marge` ("Taux de marge (%)"): a markup on the landed cost, not on the selling price. The default comes from Trade Import Settings;
  - `liste_prix` ("Liste de prix de vente"): the selling price list, in the company currency. The default comes from Trade Import Settings and is applied to a new Dossier only when the list is in its company's currency;
  - remarks.
- **Dates** (expected and actual): departure, arrival at port, customs clearance, receipt.
- **Attachments:** proforma, commercial invoice, packing list, BL/AWB, DUM (Attach fields), plus the standard attachments.

### Dossier Importation Article (child table)

- **Purchase links:** purchase order, purchase order item (Data, the PO Item row), supplier, item, description.
- **Quantity:** qty, UOM, stock qty, conversion factor.
- **Value:**
  - currency, unit price (the order line's **net** price, after discounts, as ERPNext values stock), exchange rate (from the order);
  - amount in the order currency;
  - **value in MAD**: the company currency, at the order's rate until the receipt, then at the receipt's rate.
- **Packing list:** gross weight (kg) and volume (m³). When empty, filled from the item card × stock qty, with a "source" flag (Liste de colisage / Fiche article). A figure typed on a line marked "Fiche article" turns it into "Liste de colisage"; an unedited "Fiche article" line follows the item card again at every save. The item card's unit weight is used only when it is in kilograms (or has no unit).
- **Receipt:** received qty and the last receipt. A line received in several receipts shows the total and the last one; the receipts themselves are in the Reception table below.
- **Line value rule:** the value of a line is its received lots at their booked value (the receipt's rate) plus the rest at the order price.
- **Cost results** (read-only, four fields): `part_frais_estimee`, `cout_revient_estime`, `part_frais_reelle`, `cout_revient_reel`. The unit costs keep 6 decimals. The formulas are in "Landed cost per item" below.
- **Pricing** is not on this table: Item Price is per item and unit, and one item can come from two order lines. It lives in `Dossier Importation Prix`.

### Dossier Importation Prix (child table)

- One row per item, read-only, rebuilt on every save: item, stock UOM, stock qty, goods value, costs, landed cost per stock unit (`cout_unitaire`, 6 decimals), source (`source_cout`: "Estimé" or "Réel"), last receipt date, a hint (`remarque`), current price (`prix_actuel`) and suggested price (`prix_suggere`), both HT.
- The current price is the open-ended price of the stock unit in force today on the Dossier's selling list.
- The suggested price is `flt(cout_unitaire × (1 + taux_marge / 100), price precision)`, from the unit cost shown on the row.
- The table is shown on the "Coût de revient" tab.

### Dossier Importation Reception (child table)

- One row per received purchase receipt item: order line, receipt, receipt item, item, qty, stock qty, value in MAD (the booked net amount), weight (kg) and volume (m³).
- The weight and volume of an Article line are split over its receipt rows by received quantity, on every save.
- The cost splits and the voucher work on these rows, not on the Article rows.

### Dossier Importation Frais (child table)

- **Cost:** cost type (Link to "Type de frais d'importation"), description, split method.
- **Amounts:**
  - estimated amount in MAD;
  - actual amount in MAD (read-only, the sum of the linked purchase invoice lines);
  - difference;
  - the amount already posted through a voucher.
- **Manual and percentage splits:** a JSON field of purchase receipt item → percentage or amount, edited in a small dialog.

### Type de frais d'importation (DocType)

- **DocType name:** `Type Frais Importation`.
- **Fields:** name, default split method, "Autorisé en espèces" and a description.
- **Fixtures:** Fret international (poids), Assurance (valeur), Droits de douane (valeur), Transit / dédouanement (valeur), Magasinage / frais de port (volume), Transport local (poids), Frais bancaires (valeur), Commission (valeur), Autre (valeur).

### Custom Fields (exported to fixtures)

- `dossier_importation` (Link) on:
  - Purchase Order, and Purchase Order Item (one order can feed two Dossiers);
  - Purchase Receipt, Purchase Invoice, Landed Cost Voucher.
- `type_frais_importation` (Link) on Purchase Invoice Item, so each cost invoice line names its cost type.
- `volume_par_unite` (Float, m³) on Item.

### Trade Import Settings (existing, new fields)

- `taux_marge_defaut`: default "Taux de marge (%)".
- `liste_prix_vente_defaut`: default selling price list for the suggestions. It is copied to a new Dossier only when it is in the company's currency.

## Status

The steps are: Brouillon → Commandé → En transit → En dédouanement → Réceptionné → Coûts finalisés → Clôturé.

| Status | When |
| -- | -- |
| Brouillon | The Dossier has no lines yet. |
| Commandé | It has lines from submitted orders. |
| En transit | The actual departure date is set. |
| En dédouanement | The actual arrival date is set. |
| Réceptionné | Every line is fully received. |
| Coûts finalisés | Computed: every line is received, a Landed Cost Voucher is submitted, and no cost invoice is left unclaimed. |
| Clôturé | Set by the "Clôturer le dossier" button. Allowed only from "Coûts finalisés", with no linked document left in draft. |

- A "Clôturé" Dossier can be reopened with "Rouvrir le dossier" (see Permissions). A reason is required (500 characters at most) and is logged as an "Info" comment on the Dossier, a timeline entry the form offers no edit of; the status change is in the Version. The status is then computed again.
- The status is computed on save from the dates and the linked documents.
- Except for "Clôturé", the status is always computed, so nothing is moved by hand. A closed Dossier keeps its status.
- The server owns what it computes. A user save (form or REST API) takes the status, "Coûts finalisés", the Reception rows, the received figures of the Article rows, and the actual and posted amounts of the cost lines from the saved Dossier. Only the receipts, invoices, vouchers, cash entries, "Clôturer le dossier", "Rouvrir le dossier" and the price update ("Mettre à jour la liste de prix", which saves the Dossier to show the new current prices) change them. A new Article row takes its order figures (item, unit, currency, rate, exchange rate, conversion factor, supplier, item name, order) from its purchase order line, whatever the save sent. A closed Dossier refuses any user save. A cost line with an actual or posted amount, and a received Article row, cannot be removed.
- Cancelling a linked Landed Cost Voucher, or submitting a late cost invoice, sends the status back to "Réceptionné".

## Flows

### 1. Récupérer les commandes

- A dialog lists the open purchase order lines: submitted orders the user may read, not fully received, not already in another Dossier for the same quantity. Drop-ship lines, subcontracted orders, non-stock items and fixed assets are not listed: only stock items enter a Dossier (owner decision 2026-11-28), and adding another line is refused in French. Services and equipment for the company's own use are bought outside the Dossier.
- A line can be in one Dossier row only; adding it again raises that row's quantity. A row's quantity must be above zero and not below what is received.
- It filters by supplier and company.
- The chosen lines become Article rows, and the order and order lines get the Dossier link (the latest Dossier that took the line; the Article rows are the record).
- A purchase receipt, or a purchase invoice that updates stock, made outside the Dossier for a line a Dossier holds gets that Dossier's link automatically; if several Dossiers hold the lines it is refused.

### 2. Créer la réception

- One draft Purchase Receipt **per purchase order**, from the Article rows not yet received, using ERPNext's mapper from the order. Orders are not merged into one receipt: the mapper copies the last order's exchange rate, discount and taxes onto the whole receipt, which would mis-value stock.
- Each receipt carries the Dossier link, and saves as a draft for the user to check and submit.
- On submit of a receipt linked to a Dossier, a doc_event updates the received qty, the receipt references, the value in MAD at the receipt rate, and the status.

### 3. Cost invoices

- Each cost (forwarder, customs, transport, bank) is a normal Purchase Invoice with the Dossier set.
- Each invoice line names its cost type and keeps the expense account the user gives it (an Expense account; see "Built in PR 2"). A cash cost defaults to the first "Expenses Included In Valuation" account. On a submitted cost invoice, the expense account of a cost line cannot change.
- The cost lines of an invoice that is not a credit note must add up to more than zero.
- On submit or cancel of such an invoice, a doc_event recomputes each cost line's actual amount: the sum, in MAD, of the submitted invoice lines with that cost type. A cost type with no cost line on the Dossier is added as a new line, using the type's default method.
- The supplier's goods invoice can carry the Dossier link for reference. Its lines have no cost type, so it does not count as a cost.

### 4. Finaliser les coûts

**Who:** a user with write on the Dossier who is an import manager or may create a Landed Cost Voucher (see Permissions). The button shows only to them.

**Allowed when:**
- every line is received. A line may be received in several receipts. When less was shipped than ordered, the user lowers the line quantity to what was shipped first; the rest of the order line stays open for another Dossier;
- the Dossier is not closed, has no draft voucher, and has at least one submitted cost invoice not yet claimed by a voucher (or a cost entry or credit note to net).

**Steps:**
1. Group the unclaimed cost invoice lines by cost type and expense account.
2. Compute each cost type's share per received item (see Split engine), with the type's method or the one set on its cost line.
3. Create the Landed Cost Voucher:
   - its purchase receipts table lists the Dossier's receipts;
   - one item row per received receipt item;
   - the charges are grouped by expense account;
   - the vendor invoices table lists the cost invoices;
   - "Distribute Manually", with `applicable_charges` per item row set from step 2.
4. Save it as a draft linked to the Dossier and open it for review. The user submits it.

A late invoice gets its own voucher: a later run takes only the invoices not yet claimed.

### 5. Prix

- **Read-only per item (the `prix` table):**
  - landed cost per stock unit;
  - the current price on the Dossier's selling list;
  - the suggested price = landed cost per stock unit × (1 + `taux_marge` / 100), rounded to the price precision of the company currency.
- **Prices are HT.** When the default sales tax template is tax-included, the Dossier warns.
- **"Mettre à jour la liste de prix":**
  - a dialog lists the items with checkboxes and editable values; only ticked rows are written;
  - it writes to the Dossier's selling list, and only when that list is in the company currency;
  - it never runs on its own;
  - a list that holds one price for every unit of an item is refused;
  - it rewrites only the open-ended stock-unit price in force today. A promotion in force is never ended: the new price starts the day after it ends. Dated prices that win over the new one are reported in the dialog ("Prix à vérifier").
- **The dialog builds from the stored figures:** the server returns the stored `prix` rows (item, stock unit, source, unit cost, suggested price, hint), the current prices and the warnings, and the Dossier's `modified`. The update refuses when the Dossier changed since the dialog opened ("Le coût de revient a changé depuis l'ouverture : rouvrez la fenêtre."), so a price is never written from a stale costing.
- **Who:** an import manager, or a user who may create and write Item Price, updates prices. Only an import manager writes Item Price with elevated rights (`ignore_permissions`). Anyone who can read the Dossier can open the dialog's figures: the current prices are on the form already.

## Landed cost per item

All amounts are in the company currency.

**Estimate** (always computed, used until the item is complete, see below). It is the larger of two bases, so it never falls below what is already in stock and never misses a share of the Dossier's costs. The parts are the received rows and, for an Article row not fully received, the part still to receive (its order value, `valeur_mad` less the received rows, with its share of the row's weight and volume).

- **Posted basis:** each received row at its value as ERPNext holds it today, `valuation_rate` × `stock_qty` (the goods, the receipt's own valuation charges, the goods invoice difference and every submitted voucher, one made outside the Dossier included), a part still to receive at its order value; plus each part's share of what the Dossier has not posted yet: for each cost line, its best known amount (`montant_reel` when it is not zero, else `montant_estime`) less `montant_comptabilise`, below zero after a credit note not posted yet.
- **Full basis:** each received row at its goods value (the receipt's `base_net_amount` plus the goods invoice difference `amount_difference_with_purchase_invoice`), its own valuation charges (`item_tax_amount`) and what Landed Cost Vouchers made outside the Dossier put on it (`landed_cost_voucher_amount` less the `applicable_charges` of the Dossier's submitted vouchers on the row: those charges stay in stock when the Dossier's vouchers are cancelled and made again), a part still to receive at its order value; plus each part's share of every cost line at its best known amount.
- Both split as the voucher splits: the line's method over all the parts (value = the receipt's `base_net_amount`, quantity, weight, volume), a percentage or manual split included when every row is received. Any split error falls back to value, and a line that still cannot be split is skipped. An estimate never blocks a save.
- The comparison is made on sums, never row by row: per item line (`cout_revient_estime`, `part_frais_estimee`), the larger of Σ posted basis and Σ full basis over the line's parts; per item (the costing row), the larger of the two sums over all the item's parts, not the sum of the lines' figures. Comparing row by row would count twice the share a late lot takes from the rows a voucher already costed. A tie keeps the posted basis. Then Σ / Σ stock qty, 6 decimals. `part_frais_estimee` is everything above the goods value. Since the lines and the costing row each take their own larger basis, the lines of an item can add up to a little more (a few cents) than its costing row.

For rows every voucher of the Dossier covers, both bases give the same figure (the posted shares are the shares of the posted costs, and both hold the charges of a manual voucher outside the Dossier), give or take the cents of a cost line split once in the full basis and voucher by voucher in stock. For a lot received after a voucher, which missed its costs, the full basis is larger: it is what cancelling the vouchers and finalising again gives, a manual voucher's charges included. Before any voucher both bases are the receipt value, its own charges, the invoice difference and the full split of the costs. A voucher that posts the amounts not posted yet gives the same figure, now "Réel".

**Actual** (once a Landed Cost Voucher of the Dossier is submitted), per received row from its Purchase Receipt Item:

- charges = `item_tax_amount` + `landed_cost_voucher_amount`;
- goods = `valuation_rate` × `stock_qty` − charges (the receipt's `base_net_amount` plus the goods invoice difference);
- `cout_revient_reel` = Σ (goods + charges) / Σ `stock_qty`: what ERPNext posted into stock. It stays empty on an item line while a lot of it is not covered by every voucher or while any cost of the Dossier is pending.

**"Réel" only when complete:** every received row is covered by every submitted voucher, and no cost line is pending. An estimate without an invoice is pending. Otherwise the cost stays "Estimé", with a hint on the costing row when a lot missed a voucher's costs or an expected cost alone keeps the item estimated. A lot received after a voucher holds every item of the Dossier, not only its own: the redo it needs (cancel the vouchers, finalise again) spreads every cost again and moves the other items' costs too. Until then every costing row reads "Estimé" with the late-lot hint; an item whose own rows are all covered, with nothing pending, keeps the figure it has (what is in stock), only its source and hint change. Unit costs keep 6 decimals.

## Split engine

A pure Python module, `trade_import/dossier/split.py`, with no database access:

- **Input:** the Reception rows of stock items (key = purchase receipt item, value in MAD, stock qty, weight, volume), the cost amount, the method, and the manual or percentage values.
- **Output:** the amount per row key.
- **Methods:**
  - value, quantity, weight and volume are proportional to that field;
  - percentage uses the given percentages, which must add up to 100 (tolerance 0.0001);
  - manual uses the given amounts, which must add up to the cost.
- **Rounding:** the cost is rounded half-up to the currency precision, then split by the largest-remainder method: each row gets its share rounded down to the cent, and the cents left go to the rows with the largest remainders (ties to the larger basis, then the first row). The shares then add up exactly to the cost.
- **Errors (raised, with a French message for the form):**
  - the basis total is zero (for example a weight split with every weight empty);
  - percentages or manual amounts don't add up;
  - a negative basis.

## Screens

**Dossier form tabs:**
- **Expédition:** header, transport, dates and attachments.
- **Articles:** the lines and the totals (value in MAD, weight, volume).
- **Coûts:**
  - the cost lines;
  - the summary: goods value, estimated and actual costs, cost % of goods value.
- **Coût de revient:** landed cost and pricing per item (the Article cost results and the `prix` table).
- **Documents:** ERPNext's connections panel.

**Buttons** appear only when the step applies:
- Récupérer les commandes;
- Créer la réception;
- Finaliser les coûts;
- Mettre à jour la liste de prix;
- Rouvrir le dossier, on a closed Dossier only.

A closed Dossier is read-only in the form.

**List view:** coloured by status, with filters on status, supplier, port of arrival and expected arrival date.

**Reports (script reports, read-only):** named `Dossier Importation Tracking` and `Landed Cost per Item`, with French names in `fr.csv`. They read through the Dossier's permissions and are capped at 5000 rows.
- **Suivi des dossiers d'importation:** one row per Dossier.
  - Filters: Société, Statut, Fournisseur, Port d'arrivée, Créé du, Créé au.
  - Columns: Dossier, Statut, Mode de transport, Port d'arrivée, the dates, Valeur des marchandises, Frais estimés, Frais réels, Écart (%), Jours de transit (counted only while in transit), Devise.
- **Coût de revient par article:** one row per item and Dossier, over time.
  - Filters: Société, Article, Reçu du, Reçu au, Coûts réels seulement.
  - Columns: Dernière réception, Dossier, Statut, Article, Désignation, Unité de stock, Quantité, Valeur des marchandises, Frais, Coût de revient unitaire, Source, Prix suggéré (HT), Remarque, Devise.

**Not included:** a dashboard page and number cards. They belong to CHW-115, which can reuse these reports.

## Permissions

- **New role "Responsable Import":** create, read and write Dossiers; finalise costs; update prices; reopen. It is given on top of Purchase User and does not copy ERPNext's read rights (Purchase Order, Item, Supplier, Price List).
- **System Manager:** create, read and write.
- **Purchase Manager:** create, read and write. Create stays, as granted since PR 1.
- **Purchase User, Accounts User:** read.
- The role and the Dossier permissions are exported to fixtures.
- **No Custom DocPerm on ERPNext DocTypes.** The first Custom DocPerm on a DocType replaces all its standard permissions. So the server checks the role (`access.py`: "Responsable Import" or System Manager) and writes the draft voucher or the Item Price with `ignore_permissions`. A user who already had ERPNext's rights for the action keeps them: whoever may create a Landed Cost Voucher may finalise, and whoever may create and write Item Price may update prices. Finalising also needs write on the Dossier.
- **Submitting the voucher** stays with ERPNext's own rights (Stock Manager). The importer prepares it, a stock manager checks and posts it.
- **Journal Entry rights** for cash costs are unchanged: the user's existing roles decide.
- **"Rouvrir le dossier":** Responsable Import and System Manager. The server path checks the user's write right before locking the row.

## Rules and errors

- Money: `flt(value, precision)` with the field precision, and the company currency for MAD fields.
- Only one company per Dossier: every linked document must belong to it.
- A purchase order line can't be pulled into a second Dossier for more than its remaining quantity.
- "Finaliser" refuses with a clear message:
  - when a line isn't received;
  - when no cost invoice is left to claim;
  - when the split engine reports an error.
- No core edits:
  - the Custom Fields are fixtures;
  - doc_events on Purchase Receipt, Purchase Invoice and Landed Cost Voucher;
  - everything else lives in the new DocTypes.
- All user-facing text is in French, wrapped in `_()` / `__()`.

## Tests

All with fictional data, on a test company with the Standard chart and perpetual inventory.

**Split engine (unit tests):**
- each method;
- exact totals after rounding;
- the leftover cents going to the largest remainders;
- the error cases.

**Weight and volume fallback:** from the item card, and the "source" flag.

**Groupage flow (integration):**
- two suppliers, EUR and USD at different rates;
- pull the orders, create the receipts and submit them;
- three cost invoices (freight by weight, duties by value, bank fees by value), then finalise;
- check:
  - the voucher's `applicable_charges` per row;
  - the new valuation rate per item;
  - that the Dossier's actual costs equal the vouchers' total.

**Also:**
- a partial receipt;
- a late cost invoice that creates a second voucher for the difference only;
- cancelling a voucher, which brings the status back;
- the status changes;
- closing refused while a document is still a draft;
- the price suggestion, and the price list update for the ticked rows only;
- permissions per role, the two reports, and reopening.

**Sites:** `generic.localhost`, the tenant site and CI. Reviews: `frappe-reviewer` and `accounting-checker`, since this touches stock valuation.

## Built in PR 2

- **Cost lines:** only on Expense accounts, not Depreciation, Round Off or Stock Adjustment. Tax accounts are refused with the import-TVA message. One cost line per cost type.
- **Credit notes of a forwarder:** netted in the next voucher and listed in `avoirs_frais`. They cannot be cancelled while a submitted voucher covers them, and keep the account and the Dossier of the invoice they return.
- **Vouchers:** one draft at a time. Checked against the plan at save and at submit, with every charge row in company currency, and the Dossier row locked so two vouchers cannot cover the same cost. Cancelled newest first. Not created or cancelled on a closed Dossier. A negative total needs one charge account. A cancelled voucher can be amended: the copy keeps its Dossier and lists.
- **Cash costs:** a Journal Entry of type "Cash Entry" with a cost type allowed in cash ("Autorisé en espèces", shipped for Magasinage / frais de port, Transport local and Autre), a description and an uploaded receipt. One expense debit line and a credit to a Cash or Bank account, in the company currency, no future date. It cannot be reversed, and can be cancelled only after its voucher. Listed in `entrees_especes`. The user needs their own Journal Entry rights.
- **Split engine:** Decimal arithmetic, half-up rounding, largest remainder. Manual and percentage splits are keyed by purchase receipt item, over stock rows only.
- **French:** source strings are French. `translations/fr.csv` gives French names to the module, the DocTypes and the report; a test fails when a new one has none. The split engine's messages are translatable.
- **Open follow-ups:**
  - deleting a cash receipt File is not blocked;
  - a receipt File is not tied to one cost (Frappe attaches it to the entry on save, or gives the entry its own copy);
  - fixtures reset a tenant's `autorise_especes` and `methode_par_defaut` on migrate;
  - accountant questions are parked.

## Built in PR 3

- **PR 2 hardening** (owner decision 3): the follow-ups picked for Task 1, with tests.
- **Role and permissions:** "Responsable Import" as a fixture, the Dossier rights above, finalising and prices through the role.
- **Landed cost per item:** the four Article fields and the `prix` table, estimated then actual (see "Landed cost per item"). Every voucher and goods invoice refreshes the costing.
- **Suggested prices and the update dialog:** `taux_marge`, `liste_prix`, the settings defaults, "Mettre à jour la liste de prix".
- **Rouvrir le dossier**, and a read-only closed form.
- **Two reports.**
- **Decisions taken while building:**
  - "Réel" only when every received row is covered by every submitted voucher and no cost line is pending;
  - unit costs at 6 decimals, hints on costing rows;
  - a promotion in force is never ended by the update, and dated prices that win are reported;
  - lists with one price for every unit are refused;
  - prices are HT, and a tax-included default template is reported;
  - only an import manager writes Item Price with elevated rights;
  - reopening goes through the server path and checks write before the lock;
  - the reports read through the Dossier's permissions and are capped at 5000 rows;
  - the Dossier takes stock items only (PR 2 decision).
- **Open follow-ups:**
  - the PR 2 follow-ups not picked for Task 1: cash receipt File deletion and sharing, fixtures resetting tenant cost-type values, the voucher lock and snapshot isolation, hand-built credit notes or Journal Entries without a cost type, "Montant manuel" on a second voucher, packing weights after a first voucher;
  - the accountant questions stay parked;
  - the dashboard and number cards (CHW-115).

## Delivery

Three PRs, each usable on its own:

1. Dossier, Article lines, Custom Fields, Récupérer les commandes, Créer la réception, statuses.
2. Cost types, Frais lines, cost invoices and credit notes, cash costs, the split engine, Finaliser les coûts (Landed Cost Voucher), the Coûts tab. Built, see "Built in PR 2".
3. Landed cost per item, pricing, reopening, the two reports, the role and permissions. Built, see "Built in PR 3".

**Estimate:** 28 to 36 h. CHW-106's original 16 to 24 h didn't include the split engine or pricing.

## Out of scope

- Customs TVA and the TVA templates (CHW-102, parked).
- CGNC accounts (CHW-101, parked).
- Role dashboards (CHW-115).
- The forecast-vs-actual import report beyond the "Suivi" report (CHW-115).
- A Dossier for exports.
- Stock in transit warehouses.
