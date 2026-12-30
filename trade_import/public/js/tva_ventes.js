// TVA des ventes (trade_import.sales_tax, CHW-395).
//
// With « Toujours appliquer la TVA par défaut sur les ventes » on, a user without the role that may
// change it sees the tax template, the TVA rows (every row but the fixed amounts, « Actual ») and
// the rows' item tax templates read-only. Fixed charges stay editable. ERPNext still fills the
// default template on a new document, and the server puts the TVA back on save if needed.
// The boot says whether this user is locked (sales_tax.extend_bootinfo).
//
// Loaded by each of the four forms; the handlers are registered once for all of them.

if (!window.trade_import_tva_ventes) {
	window.trade_import_tva_ventes = true;

	const PARENTS = ["Quotation", "Sales Order", "Delivery Note", "Sales Invoice"];
	const TVA_FIELDS = ["charge_type", "account_head", "rate", "included_in_print_rate", "row_id"];
	const FIXED = "Actual";

	const lock = (frm) => {
		if (!(frappe.boot.trade_import_tva_ventes || {}).verrouillee) return;
		frm.set_df_property("taxes_and_charges", "read_only", 1);
		for (const row of frm.doc.taxes || []) {
			if (row.charge_type === FIXED) continue;
			for (const field of TVA_FIELDS) {
				frm.set_df_property("taxes", "read_only", 1, frm.docname, field, row.name);
			}
		}
		const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
		if (grid) grid.update_docfield_property("item_tax_template", "read_only", 1);
	};

	for (const parent of PARENTS) {
		frappe.ui.form.on(parent, {
			onload: lock,
			refresh: lock,
			taxes: lock,
			taxes_and_charges: lock,
		});
	}
}
