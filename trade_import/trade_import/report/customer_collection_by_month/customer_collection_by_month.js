// Recouvrement clients (CHW-389): the state of each month's invoices as a colour, and the client's
// ledger one click away.

frappe.query_reports["Customer Collection By Month"] = {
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
			fieldname: "year",
			label: __("Année"),
			fieldtype: "Int",
			reqd: 1,
			default: new Date().getFullYear(),
		},
		{
			fieldname: "customer_group",
			label: __("Groupe de clients"),
			fieldtype: "Link",
			options: "Customer Group",
		},
		{
			fieldname: "sales_person",
			label: __("Commercial"),
			fieldtype: "Link",
			options: "Sales Person",
		},
		{
			fieldname: "only_with_balance",
			label: __("Seulement avec un encours"),
			fieldtype: "Check",
			default: 1,
		},
	],

	formatter(value, row, column, data, default_formatter) {
		const formatted = default_formatter(value, row, column, data);
		if (!data || !column.fieldname) return formatted;
		const colours = { paid: "green", partly_paid: "orange", unpaid: "red" };
		const state = data[`${column.fieldname}_state`];
		if (state) {
			const titles = {
				paid: __("Réglé"),
				partly_paid: __("Partiellement réglé"),
				unpaid: __("Non réglé"),
			};
			return `<span class="indicator-pill ${colours[state]}" title="${titles[state]}">${formatted}</span>`;
		}
		// the ledger is for the accounting roles: no link that would end on a refusal
		const reads_ledger = frappe.user.has_role([
			"Accounts User",
			"Accounts Manager",
			"Auditor",
		]);
		if (column.fieldname === "total" && data.customer && reads_ledger) {
			return `<a href="#" class="tic-ledger" data-customer="${encodeURIComponent(
				data.customer
			)}">${formatted}</a>`;
		}
		return formatted;
	},

	onload(report) {
		// « Total encours » opens the client's ledger from the start of the year to today, where
		// the closing balance is the total. Bound once: the page is shared by every report.
		report.page.wrapper
			.off("click.tic_ledger")
			.on("click.tic_ledger", "a.tic-ledger", (event) => {
				event.preventDefault();
				frappe.set_route("query-report", "General Ledger", {
					company: report.get_filter_value("company"),
					party_type: "Customer",
					party: [decodeURIComponent(event.currentTarget.dataset.customer)],
					from_date: `${report.get_filter_value("year")}-01-01`,
					to_date: frappe.datetime.get_today(),
				});
			});
	},
};
