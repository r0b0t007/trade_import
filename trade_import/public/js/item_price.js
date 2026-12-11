// The end date of a client price is mandatory when Trade Import Settings say so
// (trade_import.client_prices, CHW-387). The server refuses it anyway; this marks the field.

frappe.ui.form.on("Item Price", {
	setup(frm) {
		frappe.xcall("trade_import.client_prices.client_price_settings").then((settings) => {
			frm._ti_date_fin_obligatoire = settings.date_fin_obligatoire;
			frm.trigger("ti_toggle_date_fin");
		});
	},
	refresh(frm) {
		frm.trigger("ti_toggle_date_fin");
	},
	customer(frm) {
		frm.trigger("ti_toggle_date_fin");
	},
	selling(frm) {
		frm.trigger("ti_toggle_date_fin");
	},
	ti_toggle_date_fin(frm) {
		frm.toggle_reqd(
			"valid_upto",
			Boolean(frm._ti_date_fin_obligatoire && frm.doc.customer && frm.doc.selling)
		);
	},
});
