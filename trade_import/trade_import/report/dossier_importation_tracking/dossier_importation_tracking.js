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
			options:
				"\nBrouillon\nCommandé\nEn transit\nEn dédouanement\nRéceptionné\nCoûts finalisés\nClôturé",
		},
		{
			fieldname: "supplier",
			label: __("Fournisseur"),
			fieldtype: "Link",
			options: "Supplier",
		},
		{ fieldname: "port_arrivee", label: __("Port d'arrivée"), fieldtype: "Data" },
		{ fieldname: "from_date", label: __("Créé du"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("Créé au"), fieldtype: "Date" },
	],
};
