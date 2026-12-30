// TVA des ventes (trade_import.sales_tax, CHW-395).
//
// With « Toujours appliquer la TVA par défaut sur les ventes » on, a user without the role that may
// change it sees the tax template, the tax category, the whole tax table and the rows' item tax
// templates read-only: fixed charges are refused for everyone (they are invoiced as item lines), so
// nothing is left to edit there. ERPNext still fills the default template on a new document; the
// server refuses another TVA. The boot says whether this user is locked (sales_tax.extend_bootinfo).
//
// Loaded by each of the four forms; the handlers are registered once for all of them.

if (!window.trade_import_tva_ventes) {
	window.trade_import_tva_ventes = true;

	const PARENTS = ["Quotation", "Sales Order", "Delivery Note", "Sales Invoice"];

	const lock = (frm) => {
		if (!(frappe.boot.trade_import_tva_ventes || {}).verrouillee) return;
		for (const field of ["taxes_and_charges", "tax_category", "taxes"]) {
			if (frm.fields_dict[field]) frm.set_df_property(field, "read_only", 1);
		}
		const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
		if (grid) grid.update_docfield_property("item_tax_template", "read_only", 1);
	};

	for (const parent of PARENTS) {
		frappe.ui.form.on(parent, { onload: lock, refresh: lock });
	}
}
