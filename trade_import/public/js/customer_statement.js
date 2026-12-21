// « Relevé de compte » on the client form (trade_import.customer_statement, CHW-390): the
// client's ledger for a period as a French PDF. Only for the users who may read the General Ledger's entries.

frappe.ui.form.on("Customer", {
	refresh(frm) {
		// read or select only: a role may print statements without opening the ledger. The
		// ageing lists the Journal Entries too (customer_statement._check_permission).
		const can_list = (doctype) =>
			frappe.model.can_read(doctype) || frappe.model.can_select(doctype);
		if (frm.is_new() || !can_list("GL Entry") || !can_list("Journal Entry")) return;
		frm.add_custom_button(__("Relevé de compte"), () => {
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
						fieldname: "from_date",
						label: __("Du"),
						fieldtype: "Date",
						reqd: 1,
						default: frappe.datetime.year_start(),
					},
					{
						fieldname: "to_date",
						label: __("Au"),
						fieldtype: "Date",
						reqd: 1,
						default: frappe.datetime.get_today(),
					},
				],
				(values) => {
					const query = new URLSearchParams({ customer: frm.doc.name, ...values });
					window.open(
						`/api/method/trade_import.customer_statement.download_statement?${query}`,
						"_blank"
					);
				},
				__("Relevé de compte"),
				__("Télécharger le PDF")
			);
		});
	},
});
