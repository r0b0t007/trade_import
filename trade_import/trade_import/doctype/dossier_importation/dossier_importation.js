const MANUAL_METHODS = ["Pourcentage", "Montant manuel"];
const IMPORT_MANAGER_ROLES = ["Responsable Import", "System Manager"];
const SOURCE_ESTIMATE = "Estimé";

frappe.ui.form.on("Dossier Importation", {
	setup(frm) {
		frm.set_query("liste_prix", () => ({ filters: { selling: 1, enabled: 1 } }));
	},
	onload(frm) {
		// A new Dossier shows the settings' markup. Only an unset rate takes it: a typed 0 % stays 0 %
		// (the server's before_insert applies the same rule).
		if (!frm.is_new() || frm.doc.taux_marge != null) return;
		frappe.call("trade_import.dossier.api.get_markup_default").then(({ message }) => {
			if (frm.is_new() && frm.doc.taux_marge == null) frm.set_value("taux_marge", message);
		});
	},
	refresh(frm) {
		if (frm.is_new()) return;
		const group = __("Actions");
		// Before the closed branch: a closed Dossier can still update its prices.
		add_price_button(frm, group);
		if (frm.doc.status === "Clôturé") {
			// The server refuses any user save of a closed Dossier: show it read-only.
			// set_read_only() drops write from frm.perm only; the next refresh fetches the real rights.
			frm.set_read_only();
			frm.set_intro(__("Ce dossier est clôturé : il n'est plus modifiable."), "blue");
			frm.disable_save();
			if (frappe.user.has_role(IMPORT_MANAGER_ROLES)) {
				frm.add_custom_button(__("Rouvrir le dossier"), () => reopen_dossier(frm), group);
			}
			return;
		}
		if (!frm.perm[0].write) return;
		// A late cash cost on a finalised Dossier reopens it, like a late invoice.
		if (frm.doc.status !== "Coûts finalisés") {
			frm.add_custom_button(
				__("Récupérer les commandes"),
				() => save_first(frm, () => show_order_dialog(frm)),
				group
			);
			const to_receive = (frm.doc.articles || []).some((row) => row.qty > row.received_qty);
			if (to_receive) {
				frm.add_custom_button(
					__("Créer la réception"),
					() => save_first(frm, () => create_receipts(frm)),
					group
				);
			}
		}
		frm.add_custom_button(
			__("Ajouter un frais en espèces"),
			() => save_first(frm, () => show_cash_dialog(frm)),
			group
		);
		const lines = frm.doc.frais || [];
		const articles = frm.doc.articles || [];
		// Same comparison as the server's create_voucher.
		const received =
			articles.length &&
			articles.every((row) => flt(row.received_qty, 6) >= flt(row.qty, 6));
		const has_unposted = lines.some((row) => to_post(row) !== 0);
		// A late invoice or cash cost reopens the Dossier on the server; the button does not wait for that.
		if (received && has_unposted && can_finalise()) {
			frm.add_custom_button(__("Finaliser les coûts"), () => finalise_costs(frm), group);
		}
		const needs_split = lines.some((row) => MANUAL_METHODS.includes(row.methode));
		if (needs_split && (frm.doc.status !== "Coûts finalisés" || has_unposted)) {
			frm.add_custom_button(
				__("Définir la répartition"),
				() => show_split_dialog(frm),
				group
			);
		}
		if (frm.doc.status === "Coûts finalisés") {
			frm.add_custom_button(__("Clôturer le dossier"), () => close_dossier(frm), group);
		}
	},
});

frappe.ui.form.on("Dossier Importation Article", {
	// A figure typed by hand comes from the packing list, not from the item card any more.
	poids_kg(frm, cdt, cdn) {
		frappe.model.set_value(cdt, cdn, "source_colisage", "Liste de colisage");
	},
	volume_m3(frm, cdt, cdn) {
		frappe.model.set_value(cdt, cdn, "source_colisage", "Liste de colisage");
	},
});

// The server reads the saved Dossier: save pending edits first, then carry on.
function save_first(frm, next) {
	if (frm.is_dirty()) {
		frm.save().then(next);
	} else {
		next();
	}
}

function show_cash_dialog(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Frais payé en espèces"),
		fields: [
			{
				fieldname: "type_frais",
				fieldtype: "Link",
				options: "Type Frais Importation",
				label: __("Type de frais"),
				reqd: 1,
				get_query: () => ({ filters: { autorise_especes: 1 } }),
			},
			{ fieldname: "amount", fieldtype: "Currency", label: __("Montant"), reqd: 1 },
			{
				fieldname: "posting_date",
				fieldtype: "Date",
				label: __("Date"),
				default: frappe.datetime.get_today(),
				reqd: 1,
			},
			{
				fieldname: "description",
				fieldtype: "Small Text",
				label: __("Qui a été payé, et pour quoi"),
				reqd: 1,
			},
			{
				fieldname: "justificatif",
				fieldtype: "Attach",
				label: __("Justificatif (reçu ou bon de caisse signé)"),
				reqd: 1,
			},
			{
				fieldname: "expense_account",
				fieldtype: "Link",
				options: "Account",
				label: __("Compte de charges"),
				description: __(
					"Facultatif : par défaut, le compte de charges inclus dans la valorisation."
				),
				get_query: () => ({
					filters: { company: frm.doc.company, root_type: "Expense", is_group: 0 },
				}),
			},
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

function show_order_dialog(frm) {
	frappe.call({
		method: "trade_import.dossier.api.get_open_order_lines",
		args: { company: frm.doc.company },
		callback: ({ message }) => {
			const lines = message || [];
			if (!lines.length) {
				frappe.msgprint(__("Aucune ligne de commande disponible pour cette société."));
				return;
			}
			const dialog = new frappe.ui.Dialog({
				title: __("Récupérer les commandes"),
				size: "extra-large",
				fields: [
					{
						fieldname: "lines",
						fieldtype: "Table",
						label: __("Lignes de commande"),
						cannot_add_rows: true,
						cannot_delete_rows: true,
						in_place_edit: false,
						data: lines,
						fields: [
							{
								fieldname: "purchase_order",
								fieldtype: "Link",
								options: "Purchase Order",
								label: __("Commande"),
								in_list_view: 1,
								read_only: 1,
							},
							{
								fieldname: "supplier",
								fieldtype: "Link",
								options: "Supplier",
								label: __("Fournisseur"),
								in_list_view: 1,
								read_only: 1,
							},
							{
								fieldname: "item_code",
								fieldtype: "Link",
								options: "Item",
								label: __("Article"),
								in_list_view: 1,
								read_only: 1,
							},
							{
								fieldname: "qty",
								fieldtype: "Float",
								label: __("Reste"),
								in_list_view: 1,
								read_only: 1,
							},
							{
								fieldname: "currency",
								fieldtype: "Link",
								options: "Currency",
								label: __("Devise"),
								in_list_view: 1,
								read_only: 1,
							},
						],
					},
				],
				primary_action_label: __("Ajouter"),
				primary_action() {
					const chosen = dialog.fields_dict.lines.grid.get_selected_children();
					if (!chosen.length) {
						frappe.msgprint(__("Cochez au moins une ligne."));
						return;
					}
					frappe.call({
						method: "trade_import.dossier.api.add_order_lines",
						args: {
							dossier: frm.doc.name,
							po_items: chosen.map((row) => row.purchase_order_item),
						},
						freeze: true,
						callback: () => {
							dialog.hide();
							frm.reload_doc();
						},
					});
				},
			});
			dialog.show();
		},
	});
}

function create_receipts(frm) {
	frappe.call({
		method: "trade_import.dossier.api.create_receipts",
		args: { dossier: frm.doc.name },
		freeze: true,
		callback: ({ message }) => {
			frappe.msgprint(
				__("Réceptions créées en brouillon : {0}", [
					(message || []).map((name) => frappe.utils.escape_html(name)).join(", "),
				])
			);
			frm.reload_doc();
		},
	});
}

// What is still to post on a cost line: actual minus posted, rounded to the field precision.
// A forwarder credit note makes it negative, and it still needs a voucher.
function to_post(row) {
	const df = frappe.meta.get_docfield(row.doctype, "montant_reel", row.parent);
	const precision = frappe.meta.get_field_precision(df, row);
	return flt(flt(row.montant_reel) - flt(row.montant_comptabilise), precision);
}

function finalise_costs(frm) {
	save_first(frm, () => {
		frappe.call({
			method: "trade_import.dossier.api.finalise_costs",
			args: { dossier: frm.doc.name },
			freeze: true,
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
		});
	});
}

function close_dossier(frm) {
	save_first(frm, () => {
		frappe.confirm(
			__("Clôturer ce dossier ? Seul un responsable des importations pourra le rouvrir."),
			() => {
				frappe.call({
					method: "trade_import.dossier.api.close_dossier",
					args: { dossier: frm.doc.name },
					freeze: true,
					callback: () => frm.reload_doc(),
				});
			}
		);
	});
}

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

function show_split_dialog(frm) {
	save_first(frm, () => {
		frappe.call({
			method: "trade_import.dossier.api.get_split_rows",
			args: { dossier: frm.doc.name },
			callback: ({ message }) => open_split_dialog(frm, message || []),
		});
	});
}

function open_split_dialog(frm, rows) {
	const lines = (frm.doc.frais || []).filter((row) => MANUAL_METHODS.includes(row.methode));
	if (!rows.length) {
		frappe.msgprint(__("Aucune ligne reçue : réceptionnez d'abord les marchandises."));
		return;
	}
	const find_line = (type_frais) => lines.find((row) => row.type_frais === type_frais);
	const saved_parts = (line) => {
		try {
			return line.repartition ? JSON.parse(line.repartition) : {};
		} catch (e) {
			return {};
		}
	};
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
					const line = find_line(dialog.get_value("frais"));
					if (!line) return;
					// Parts saved for a row that is no longer received are dropped; a new row starts at 0.
					const saved = saved_parts(line);
					dialog.fields_dict.parts.df.data = rows.map((r) => ({
						...r,
						part: flt(saved[r.purchase_receipt_item]),
					}));
					dialog.fields_dict.parts.grid.refresh();
					const manual = line.methode === "Montant manuel";
					dialog.set_df_property("cible", "hidden", manual ? 0 : 1);
					// A Table's label is not redrawn by set_df_property: the hint goes under the Select.
					dialog.set_df_property(
						"frais",
						"description",
						manual
							? __(
									"Saisissez un montant par ligne : le total doit égaler le montant à répartir."
							  )
							: __("Saisissez un pourcentage par ligne : le total doit faire 100.")
					);
					dialog.set_value("cible", to_post(line));
				},
			},
			{
				fieldname: "cible",
				fieldtype: "Currency",
				label: __("Montant à répartir"),
				read_only: 1,
				hidden: 1,
			},
			{
				fieldname: "parts",
				fieldtype: "Table",
				label: __("Parts par ligne reçue"),
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: true,
				data: [],
				fields: [
					{
						fieldname: "item_code",
						fieldtype: "Link",
						options: "Item",
						label: __("Article"),
						in_list_view: 1,
						read_only: 1,
					},
					{
						fieldname: "qty",
						fieldtype: "Float",
						label: __("Quantité"),
						in_list_view: 1,
						read_only: 1,
					},
					{
						fieldname: "poids_kg",
						fieldtype: "Float",
						label: __("Poids (kg)"),
						in_list_view: 1,
						read_only: 1,
					},
					{
						fieldname: "part",
						fieldtype: "Float",
						label: __("Part"),
						in_list_view: 1,
					},
					{ fieldname: "purchase_receipt_item", fieldtype: "Data", hidden: 1 },
				],
			},
		],
		primary_action_label: __("Enregistrer"),
		primary_action(values) {
			const line = find_line(values.frais);
			const manual = line.methode === "Montant manuel";
			const df = frappe.meta.get_docfield(line.doctype, "montant_reel", line.parent);
			const precision = frappe.meta.get_field_precision(df, line);
			// Same rounding as split.py: each amount half-up to the currency precision, then summed.
			const parts = {};
			let total = 0;
			(dialog.fields_dict.parts.df.data || []).forEach((r) => {
				const part = manual
					? flt(r.part, precision, null, "Commercial Rounding")
					: flt(r.part);
				parts[r.purchase_receipt_item] = part;
				total += part;
			});
			total = flt(total, manual ? precision : 4);
			if (!manual) {
				if (Object.values(parts).some((part) => part < 0)) {
					frappe.msgprint(__("Un pourcentage ne peut pas être négatif."));
					return;
				}
				// split.py _PERCENT_TOLERANCE; rounded so float noise does not refuse 99.9999.
				if (flt(Math.abs(total - 100), 6) > 0.0001) {
					frappe.msgprint(
						__("Les pourcentages doivent faire 100 au total (actuellement {0}).", [
							flt(total, 4),
						])
					);
					return;
				}
			} else {
				const target = to_post(line);
				const amounts = Object.values(parts);
				if (
					amounts.some((part) => part * target < 0) ||
					(!target && amounts.some((part) => part !== 0))
				) {
					frappe.msgprint(
						__("Chaque montant doit être du même signe que le montant à répartir.")
					);
					return;
				}
				if (total !== target) {
					// The amounts are in the company currency, as the voucher posts them.
					const currency = frappe.get_doc(":Company", frm.doc.company)?.default_currency;
					frappe.msgprint(
						__("Les montants doivent totaliser {0} (actuellement {1}).", [
							format_currency(target, currency),
							format_currency(total, currency),
						])
					);
					return;
				}
			}
			frappe.model.set_value(line.doctype, line.name, "repartition", JSON.stringify(parts));
			// Close only once saved: a refused save keeps the dialog and its figures on screen.
			frm.save().then(() => dialog.hide());
		},
	});
	dialog.show();
	dialog.fields_dict.frais.df.onchange();
}

// Same rule as the server's access.require_finalise (write on the Dossier is checked above).
function can_finalise() {
	return (
		frappe.user.has_role(IMPORT_MANAGER_ROLES) ||
		frappe.model.can_create("Landed Cost Voucher")
	);
}

// Same rule as the server's access.require_price_update (role_prix_standard comes from onload).
function can_update_prices(frm) {
	if ((frm.doc.__onload || {}).may_manage_standard_prices === false) return false;
	return (
		frappe.user.has_role(IMPORT_MANAGER_ROLES) ||
		(frappe.model.can_create("Item Price") && frappe.model.can_write("Item Price"))
	);
}

function add_price_button(frm, group) {
	const suggested = (frm.doc.prix || []).some((row) => flt(row.cout_unitaire) > 0);
	if (!frm.doc.liste_prix || !suggested || !can_update_prices(frm)) return;
	frm.add_custom_button(
		__("Mettre à jour la liste de prix"),
		() => show_price_dialog(frm),
		group
	);
}

function show_price_dialog(frm) {
	save_first(frm, () =>
		// The current prices and the warnings are read when the dialog opens, not from the last save.
		frappe
			.call({
				method: "trade_import.dossier.api.get_price_dialog",
				args: { dossier: frm.doc.name },
			})
			.then(({ message }) => open_price_dialog(frm, message || {}))
	);
}

function warnings_html(warnings) {
	const items = Object.entries(warnings || {});
	if (!items.length) return "";
	const lines = items
		.map(
			([item_code, text]) =>
				`<li>${frappe.utils.escape_html(item_code)} : ${frappe.utils.escape_html(
					text
				)}</li>`
		)
		.join("");
	return `<div class="alert alert-warning"><ul class="mb-0">${lines}</ul></div>`;
}

function tax_warning_html(text) {
	if (!text) return "";
	return `<div class="alert alert-warning">${frappe.utils.escape_html(text)}</div>`;
}

function open_price_dialog(frm, info) {
	const currency = frappe.get_doc(":Company", frm.doc.company)?.default_currency;
	const current = info.current || {};
	// The stored costing, not the form loaded here: another session may have moved it since.
	const rows = (info.rows || [])
		// A row whose suggestion rounds to 0 stays visible, with a note: the user types the price.
		.filter((row) => flt(row.cout_unitaire) > 0)
		.map((row, index) => {
			const estimated = row.source_cout === SOURCE_ESTIMATE;
			const rounded_to_zero = flt(row.prix_suggere) <= 0;
			const suggestion = format_currency(row.prix_suggere, currency);
			const notes = [];
			if (estimated) notes.push(__("(estimé)"));
			if (rounded_to_zero) notes.push(__("(arrondi à 0 : saisissez le prix)"));
			return {
				name: `prix-${index + 1}`,
				idx: index + 1,
				// An estimated cost is not final: the user ticks it knowingly.
				__checked: estimated || rounded_to_zero ? 0 : 1,
				item_code: row.item_code,
				stock_uom: row.stock_uom,
				source_cout: row.source_cout,
				cout_unitaire: row.cout_unitaire,
				prix_actuel: current[row.item_code] ?? 0,
				suggestion: [suggestion, ...notes].join(" "),
				prix: row.prix_suggere,
				// A grid Currency column reads its currency from a field of the row, not from a code.
				currency,
			};
		});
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
					"Les prix sont HT, par unité de stock de l'article. Cochez les articles à mettre à jour et corrigez le prix si besoin. Rien n'est écrit pour les lignes non cochées. Un coût estimé n'est pas définitif : ses lignes ne sont pas cochées d'office."
				)}</p>${tax_warning_html(info.tax_warning)}${warnings_html(info.warnings)}`,
			},
			{
				fieldname: "rows",
				fieldtype: "Table",
				label: __("Prix suggérés HT"),
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: true,
				data: rows,
				fields: [
					{ fieldname: "currency", fieldtype: "Link", options: "Currency", hidden: 1 },
					{
						fieldname: "item_code",
						fieldtype: "Link",
						options: "Item",
						label: __("Article"),
						in_list_view: 1,
						read_only: 1,
						columns: 2,
					},
					{
						fieldname: "stock_uom",
						fieldtype: "Link",
						options: "UOM",
						label: __("Unité de stock"),
						in_list_view: 1,
						read_only: 1,
						columns: 1,
					},
					{
						fieldname: "source_cout",
						fieldtype: "Data",
						label: __("Source"),
						in_list_view: 1,
						read_only: 1,
						columns: 1,
					},
					{
						fieldname: "cout_unitaire",
						fieldtype: "Currency",
						options: "currency",
						precision: 6,
						label: __("Coût de revient"),
						in_list_view: 1,
						read_only: 1,
						columns: 1,
					},
					{
						fieldname: "prix_actuel",
						fieldtype: "Currency",
						options: "currency",
						label: __("Prix actuel HT"),
						in_list_view: 1,
						read_only: 1,
						columns: 1,
					},
					{
						fieldname: "suggestion",
						fieldtype: "Data",
						label: __("Prix suggéré HT"),
						in_list_view: 1,
						read_only: 1,
						columns: 2,
					},
					{
						fieldname: "prix",
						fieldtype: "Currency",
						options: "currency",
						label: __("Nouveau prix HT"),
						in_list_view: 1,
						columns: 2,
					},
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
					// The server refuses the update if the Dossier changed since the dialog opened.
					modified: info.modified,
					prices: chosen.map((row) => ({
						item_code: row.item_code,
						rate: row.prix,
					})),
				},
				freeze: true,
				callback: ({ message }) => {
					const result = message || {};
					dialog.hide();
					frappe.show_alert({
						message: __("{0} prix mis à jour sur {1}", [
							(result.item_prices || []).length,
							frappe.utils.escape_html(frm.doc.liste_prix),
						]),
						indicator: "green",
					});
					const warnings = warnings_html(result.warnings);
					if (warnings) {
						frappe.msgprint({
							title: __("Prix à vérifier"),
							message: warnings,
							indicator: "orange",
						});
					}
					frm.reload_doc();
				},
			});
		},
	});
	dialog.show();
	// Show the default ticks (__checked) on the rendered rows.
	const grid = dialog.fields_dict.rows.grid;
	(grid.grid_rows || []).forEach((row) => row.refresh_check());
}
