// « Facturer les BL » on the client form (trade_import.periodic_invoicing, CHW-388): one draft
// sales invoice from the client's delivery notes not invoiced yet, up to a date. Only for the
// users who may create sales invoices.

frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_create("Sales Invoice")) return;
		frm.add_custom_button(__("Facturer les BL"), () => {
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
				],
				(values) =>
					frappe
						.xcall("trade_import.periodic_invoicing.make_periodic_invoice", {
							customer: frm.doc.name,
							to_date: values.to_date,
							posting_date: values.posting_date,
							company: values.company,
						})
						.then((result) => {
							const skipped = result.skipped.map((row) =>
								row.sales_invoice
									? `${row.delivery_note} (${row.sales_invoice})`
									: row.delivery_note
							);
							if (skipped.length) {
								frappe.msgprint({
									title: __("Facturation périodique"),
									indicator: "orange",
									message: __(
										"Bons de livraison déjà sur une facture en brouillon, laissés de côté : {0}",
										[frappe.utils.escape_html(skipped.join(", "))]
									),
								});
							}
							if (!result.invoices.length) {
								if (!skipped.length) {
									frappe.msgprint(
										__("Aucun bon de livraison à facturer pour ce client.")
									);
								}
								return;
							}
							if (result.invoices.length === 1) {
								frappe.set_route("Form", "Sales Invoice", result.invoices[0]);
							} else {
								frappe.set_route("List", "Sales Invoice", {
									name: ["in", result.invoices],
								});
							}
						}),
				__("Facturer les BL"),
				__("Créer la facture")
			);
		});
	},
});
