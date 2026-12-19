// « Update stock » on sales invoices (trade_import.stock_comptable, CHW-109).
//
// While a delivery note is required before invoicing, goods leave through delivery notes and come
// back through their returns, and credit notes are made from the invoice; the server refuses
// « Update stock » on an invoice or a credit note (except a credit note for an invoice that moved
// the stock itself).
// The form hides it, except where it is ticked, so it can be unticked or kept.
//
// The switch comes with each page load (stock_comptable.extend_bootinfo).

frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		trade_import_update_stock(frm);
	},
	update_stock(frm) {
		trade_import_update_stock(frm);
	},
});

function trade_import_update_stock(frm) {
	const flags = frappe.boot.trade_import_invoice_stock || {};
	// after ERPNext's own refresh, whose rule is kept when the field is not hidden here
	const erpnext_hidden =
		cint(frm.doc.has_subcontracted) ||
		cint(frappe.meta.get_docfield("Sales Invoice", "update_stock")?.hidden);
	frm.set_df_property(
		"update_stock",
		"hidden",
		erpnext_hidden || (flags.delivery_note_required && !cint(frm.doc.update_stock)) ? 1 : 0
	);
}
