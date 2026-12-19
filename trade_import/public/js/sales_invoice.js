// « Update stock » and the line warehouse on sales invoices (trade_import.stock_comptable, CHW-109).
//
// While a delivery note is required before invoicing, goods leave through delivery notes and come
// back through their returns, and the server refuses « Update stock » on an invoice or a credit note:
// the form hides it, except on an older document where it is ticked, so it can be unticked. On a
// credit note, the Stock Comptable needs each stock line's warehouse, which ERPNext shows only with
// « Update stock »: it is shown on credit notes too. A credit note made from an invoice takes the
// warehouse of the delivery note line; one made by hand needs it typed.
//
// The switches come from the session (stock_comptable.boot_session): a change reaches the form at
// the next page load.

frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		trade_import_invoice_stock(frm);
	},
	is_return(frm) {
		trade_import_invoice_stock(frm);
	},
	update_stock(frm) {
		trade_import_invoice_stock(frm);
	},
});

function trade_import_invoice_stock(frm) {
	const flags = frappe.boot.trade_import_invoice_stock || {};
	// after ERPNext's own refresh, which sets the field from its Customize Form value
	if (flags.delivery_note_required && !cint(frm.doc.update_stock)) {
		frm.set_df_property("update_stock", "hidden", 1);
	}
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (grid && flags.stock_comptable) {
		// read when a line is opened
		grid.update_docfield_property(
			"warehouse_and_reference",
			"depends_on",
			"eval:parent.update_stock || parent.is_return"
		);
	}
}
