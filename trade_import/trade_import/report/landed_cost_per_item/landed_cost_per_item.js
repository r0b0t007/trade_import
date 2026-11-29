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
		{
			fieldname: "reel_seulement",
			label: __("Coûts réels seulement"),
			fieldtype: "Check",
			default: 0,
		},
	],
};
