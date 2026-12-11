// « Prix spéciaux » on the client form (trade_import.client_prices, CHW-387): the client's prices,
// and a new one with the client, its price list and today's date filled in. Only for the users who
// may create prices; the others see the client's prices in Connexions when they may read them.

frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_create("Item Price")) return;
		const group = __("Prix spéciaux");
		frm.add_custom_button(
			__("Voir les prix du client"),
			() => frappe.set_route("List", "Item Price", { customer: frm.doc.name }),
			group
		);
		frm.add_custom_button(
			__("Nouveau prix client"),
			() =>
				frappe
					.xcall("trade_import.client_prices.new_client_price_defaults", {
						customer: frm.doc.name,
					})
					.then((values) => frappe.new_doc("Item Price", values)),
			group
		);
	},
});
