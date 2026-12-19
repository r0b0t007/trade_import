// « Update stock » and the line warehouse on sales invoices (trade_import.stock_comptable, CHW-109).
//
// While a delivery note is required before invoicing, goods leave through delivery notes and come
// back through their returns, and the server refuses « Update stock » on an invoice or a credit note
// (except a credit note for an invoice that moved the stock itself): the form hides it, except where
// it is ticked, so it can be unticked or kept. On a credit note, the Stock Comptable needs each stock
// line's warehouse, which ERPNext shows only with « Update stock »: it is shown on credit notes too,
// while the serial, batch and inspection fields of that section stay with « Update stock ». A credit
// note made from an invoice takes the warehouse of the delivery note line; one made by hand needs it.
//
// The switches come with each page load (stock_comptable.extend_bootinfo).

const TI_ITEM = "Sales Invoice Item";
const TI_STOCK_SECTION = "warehouse_and_reference";
// in that section, besides the warehouse: only meaningful when the invoice moves the stock
const TI_STOCK_ONLY = [
	"quality_inspection",
	"pick_serial_and_batch",
	"serial_and_batch_bundle",
	"use_serial_batch_fields",
	"incoming_rate",
	"actual_batch_qty",
];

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
	// after ERPNext's own refresh, whose rule is kept when the field is not hidden here
	const erpnext_hidden =
		cint(frm.doc.has_subcontracted) ||
		cint(frappe.meta.get_docfield("Sales Invoice", "update_stock")?.hidden);
	frm.set_df_property(
		"update_stock",
		"hidden",
		erpnext_hidden || (flags.delivery_note_required && !cint(frm.doc.update_stock)) ? 1 : 0
	);

	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (!grid || !flags.stock_comptable) return;
	// from the doctype's own fields (a site customization included), so a refresh never stacks
	const section = frappe.meta.get_docfield(TI_ITEM, TI_STOCK_SECTION);
	grid.update_docfield_property(
		TI_STOCK_SECTION,
		"depends_on",
		`eval:(${trade_import_condition(section && section.depends_on)}) || parent.is_return`
	);
	for (const fieldname of TI_STOCK_ONLY) {
		const df = frappe.meta.get_docfield(TI_ITEM, fieldname);
		if (!df) continue;
		grid.update_docfield_property(
			fieldname,
			"depends_on",
			`eval:parent.update_stock && (${trade_import_condition(df.depends_on)})`
		);
	}
}

// a depends_on as a JavaScript condition on the row: « eval:… », a fieldname, or nothing
function trade_import_condition(depends_on) {
	if (!depends_on) return "true";
	if (depends_on.startsWith("eval:")) return depends_on.slice(5);
	return `doc.${depends_on}`;
}
