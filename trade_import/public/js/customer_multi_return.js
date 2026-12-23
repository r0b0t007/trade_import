// « Retour multi-BL » on the client form (trade_import.multi_return, CHW-393): the client brings
// back products from several delivery notes at once. One return per delivery note is made for the
// quantities entered, all in one go: drafts for the storekeeper to check, unless « Valider les
// retours tout de suite » is ticked. Only for the users who may create delivery notes.

frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_create("Delivery Note")) return;
		frm.add_custom_button(__("Retour multi-BL"), () => open_multi_return(frm));
	},
});

function open_multi_return(frm) {
	let request = 0;
	let filters = {};
	let reverting = false;

	const dialog = new frappe.ui.Dialog({
		title: __("Retour multi-BL"),
		size: "extra-large",
		fields: [
			{
				fieldname: "company",
				label: __("Société"),
				fieldtype: "Link",
				options: "Company",
				reqd: 1,
				default: frappe.defaults.get_user_default("company"),
				onchange: () => filters_changed(),
			},
			{ fieldtype: "Column Break" },
			{
				fieldname: "from_date",
				label: __("Bons de livraison depuis le"),
				fieldtype: "Date",
				reqd: 1,
				default: frappe.datetime.add_months(frappe.datetime.get_today(), -6),
				onchange: () => filters_changed(),
			},
			{ fieldtype: "Column Break" },
			{
				fieldname: "to_date",
				label: __("jusqu'au"),
				fieldtype: "Date",
				reqd: 1,
				default: frappe.datetime.get_today(),
				onchange: () => filters_changed(),
			},
			{ fieldtype: "Section Break" },
			{
				fieldname: "help",
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"Mettez la quantité qui revient sur chaque ligne, dans l'unité de la ligne ; laissez 0 sur les autres. Un retour est fait par bon de livraison. Les articles suivis par lot ou numéro de série, et les ensembles, se retournent depuis leur bon de livraison."
				)}</p><p class="text-warning small multi-return-more" style="display: none"></p>`,
			},
			{
				fieldname: "lines",
				fieldtype: "Table",
				label: __("Lignes livrées"),
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: true,
				data: [],
				fields: [
					{
						fieldname: "delivery_note",
						label: __("Bon de livraison"),
						fieldtype: "Link",
						options: "Delivery Note",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldname: "posting_date",
						label: __("Date"),
						fieldtype: "Date",
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldname: "item_code",
						label: __("Article"),
						fieldtype: "Link",
						options: "Item",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldname: "item_name",
						label: __("Désignation"),
						fieldtype: "Data",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldname: "uom",
						label: __("Unité"),
						fieldtype: "Data",
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldname: "returnable",
						label: __("Peut revenir"),
						fieldtype: "Float",
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldname: "qty",
						label: __("Qté qui revient"),
						fieldtype: "Float",
						in_list_view: 1,
						columns: 1,
					},
					{ fieldname: "dn_detail", fieldtype: "Data", hidden: 1 },
				],
			},
			{
				fieldname: "submit",
				label: __("Valider les retours tout de suite"),
				fieldtype: "Check",
				default: 0,
				// a workflow validates delivery notes its own way: drafts only
				hidden:
					frappe.model.can_submit("Delivery Note") &&
					!frappe.model.has_workflow("Delivery Note")
						? 0
						: 1,
				description: __(
					"Sinon les retours restent en brouillon : le magasinier les vérifie, puis les valide."
				),
			},
		],
		primary_action_label: __("Créer les retours"),
		primary_action(values) {
			const rows = values.lines || [];
			const lines = rows
				.filter((row) => flt(row.qty) > 0)
				.map((row) => ({ dn_detail: row.dn_detail, qty: flt(row.qty) }));
			if (!lines.length) {
				frappe.msgprint(__("Indiquez la quantité qui revient sur au moins une ligne."));
				return;
			}
			const too_many = rows.find((row) => flt(row.qty) > flt(row.returnable));
			if (too_many) {
				frappe.msgprint(
					__("{0} sur {1} : {2} seulement peut encore revenir.", [
						frappe.utils.escape_html(too_many.item_code),
						frappe.utils.escape_html(too_many.delivery_note),
						too_many.returnable,
					])
				);
				return;
			}
			dialog.disable_primary_action();
			frappe
				.xcall("trade_import.multi_return.make_returns", {
					customer: frm.doc.name,
					company: values.company,
					lines,
					submit: values.submit ? 1 : 0,
				})
				.then((result) => {
					dialog.hide();
					frappe.show_alert({
						indicator: "green",
						message: result.submitted
							? __("{0} retour(s) créé(s) et validé(s).", [result.returns.length])
							: __("{0} retour(s) créé(s) en brouillon, à valider.", [
									result.returns.length,
							  ]),
					});
					if (result.returns.length === 1) {
						frappe.set_route("Form", "Delivery Note", result.returns[0]);
					} else {
						frappe.set_route("List", "Delivery Note", {
							name: ["in", result.returns],
						});
					}
				})
				.finally(() => dialog.enable_primary_action());
		},
	});

	function entered() {
		return (dialog.fields_dict.lines.df.data || []).some((row) => flt(row.qty) > 0);
	}

	const FILTERS = ["company", "from_date", "to_date"];

	function filters_changed() {
		if (reverting) return;
		const values = dialog.get_values(true) || {};
		if (FILTERS.every((field) => values[field] === filters[field])) return;
		if (!entered()) {
			load_lines();
			return;
		}
		frappe.confirm(
			__("Les quantités déjà saisies seront effacées. Continuer ?"),
			() => load_lines(),
			() => {
				// put the filters back without asking again
				reverting = true;
				Promise.all(
					FILTERS.map((field) => dialog.set_value(field, filters[field]))
				).finally(() => (reverting = false));
			}
		);
	}

	function load_lines() {
		const { company, from_date, to_date } = dialog.get_values(true) || {};
		if (!company || !from_date || !to_date) return;
		filters = { company, from_date, to_date };
		const current = ++request;
		frappe
			.xcall("trade_import.multi_return.get_returnable_lines", {
				customer: frm.doc.name,
				company,
				from_date,
				to_date,
			})
			.then((result) => {
				// a later change of the filters already asked again
				if (current !== request) return;
				const field = dialog.fields_dict.lines;
				field.df.data = result.lines.map((line) => ({ ...line, qty: 0 }));
				field.grid.refresh();
				dialog.fields_dict.help.$wrapper
					.find(".multi-return-more")
					.text(
						__(
							"Seuls les {0} bons de livraison les plus récents de la période sont affichés : mettez une date de fin plus ancienne pour voir les autres.",
							[result.max_notes]
						)
					)
					.toggle(!!result.more);
				if (!result.lines.length) {
					frappe.show_alert({
						indicator: "orange",
						message: __("Aucune ligne à retourner pour ce client sur cette période."),
					});
				}
			});
	}

	dialog.show();
	load_lines();
}
