// « Facturer les BL des clients périodiques » on the list of sales invoices
// (trade_import.periodic_invoicing, CHW-388): one draft invoice per « Périodique » client from its
// delivery notes not invoiced yet. Added to ERPNext's own list settings, which stay as they are.

(() => {
	const settings = (frappe.listview_settings["Sales Invoice"] =
		frappe.listview_settings["Sales Invoice"] || {});
	const erpnext_onload = settings.onload;

	const show_result = (results) => {
		if (!results.length) {
			frappe.msgprint(__("Aucun bon de livraison à facturer."));
			return;
		}
		const escape = frappe.utils.escape_html;
		const rows = results.map((result) => {
			const invoices = result.invoices
				.map((name) =>
					frappe.utils.get_form_link("Sales Invoice", name, true, escape(name))
				)
				.join(", ");
			const skipped = result.skipped.map((row) => escape(row.delivery_note)).join(", ");
			const notes = [
				skipped ? __("Déjà sur un brouillon : {0}", [skipped]) : "",
				result.error ? escape(result.error) : "",
			]
				.filter(Boolean)
				.join("<br>");
			return `<tr><td>${escape(
				result.customer
			)}</td><td>${invoices}</td><td>${notes}</td></tr>`;
		});
		frappe.msgprint({
			title: __("Facturation périodique"),
			wide: true,
			message: `<table class="table table-bordered"><thead><tr><th>${__(
				"Client"
			)}</th><th>${__("Factures en brouillon")}</th><th>${__(
				"À vérifier"
			)}</th></tr></thead><tbody>${rows.join("")}</tbody></table>`,
		});
	};

	settings.onload = function (listview) {
		if (erpnext_onload) erpnext_onload.call(this, listview);
		if (!frappe.model.can_create("Sales Invoice")) return;
		listview.page.add_menu_item(__("Facturer les BL des clients périodiques"), () => {
			frappe.prompt(
				[
					{
						fieldname: "company",
						label: __("Société"),
						fieldtype: "Link",
						options: "Company",
						reqd: 1,
						default: frappe.defaults.get_user_default("company"),
					},
					{
						fieldname: "to_date",
						label: __("Bons de livraison jusqu'au"),
						fieldtype: "Date",
						reqd: 1,
						default: frappe.datetime.get_today(),
					},
					{
						fieldname: "posting_date",
						label: __("Date de la facture"),
						fieldtype: "Date",
						reqd: 1,
						default: frappe.datetime.get_today(),
					},
					{
						fieldname: "periode",
						label: __("Période de facturation"),
						fieldtype: "Select",
						options: ["", "Hebdomadaire", "Mensuelle"],
						description: __("Vide : tous les clients en facturation périodique."),
					},
				],
				(values) =>
					frappe
						.xcall("trade_import.periodic_invoicing.make_periodic_invoices", values)
						.then((results) => {
							show_result(results);
							listview.refresh();
						}),
				__("Facturer les BL des clients périodiques"),
				__("Créer les factures")
			);
		});
	};
})();
