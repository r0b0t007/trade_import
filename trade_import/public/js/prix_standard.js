// « Prix standard » beside the price on the sales rows (trade_import.client_prices, CHW-387).
//
// The server fills it on save. While a draft is edited it follows each row's item, rate and list
// price, which ERPNext sets after an item, a UOM, a client or a price list is chosen. A row whose list price
// differs from its standard price (and comes from no pricing rule) carries a client price and is
// highlighted. Display only: the server never reads this field back.
//
// Loaded by each of the four forms; the handlers are registered once for all of them.

if (!window.trade_import_prix_standard) {
	window.trade_import_prix_standard = true;

	const FIELD = "prix_standard";
	const PARENTS = ["Quotation", "Sales Order", "Delivery Note", "Sales Invoice"];
	const ROW_FIELDS = ["item_code", "uom", "stock_uom", "conversion_factor", "qty", "batch_no"];

	// the cells too: a themed desk paints each grid cell, which hides the row's background
	frappe.dom.set_style(
		".data-row.ti-prix-client, .data-row.ti-prix-client > .col { background-color: var(--bg-yellow); }"
	);

	// a pricing rule of type Rate also writes the list price: not a client price
	const is_client_price = (row) => {
		const precision = precision_of(row);
		return (
			!row.pricing_rules &&
			flt(row[FIELD]) > 0 &&
			flt(row.price_list_rate) > 0 &&
			flt(row.price_list_rate, precision) !== flt(row[FIELD], precision)
		);
	};

	const precision_of = (row) => cint(precision(FIELD, row)) || 2;

	const highlight = (frm) => {
		const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
		for (const grid_row of (grid && grid.grid_rows) || []) {
			$(grid_row.row).toggleClass("ti-prix-client", is_client_price(grid_row.doc));
		}
	};

	const refresh_prices = (frm) => {
		if (frm.doc.docstatus !== 0 || !frm.doc.selling_price_list) return;
		// one call for the burst of row events ERPNext fires while it fills an item
		clearTimeout(frm._ti_prix_standard_timer);
		frm._ti_prix_standard_timer = setTimeout(() => {
			const items = (frm.doc.items || [])
				.filter((row) => row.item_code)
				.map((row) => Object.fromEntries(["name", ...ROW_FIELDS].map((f) => [f, row[f]])));
			if (!items.length) return;
			frappe
				.xcall("trade_import.client_prices.get_prix_standard", {
					doc: {
						doctype: frm.doctype,
						selling_price_list: frm.doc.selling_price_list,
						currency: frm.doc.currency,
						transaction_date: frm.doc.transaction_date,
						posting_date: frm.doc.posting_date,
						conversion_rate: frm.doc.conversion_rate,
						plc_conversion_rate: frm.doc.plc_conversion_rate,
						items,
					},
				})
				.then((rates) => {
					for (const row of frm.doc.items || []) {
						if (!(row.name in (rates || {}))) continue;
						const rate = flt(rates[row.name], precision_of(row));
						if (flt(row[FIELD], precision_of(row)) !== rate) {
							frappe.model.set_value(row.doctype, row.name, FIELD, rate);
						}
					}
					highlight(frm);
				});
		}, 300);
	};

	for (const parent of PARENTS) {
		frappe.ui.form.on(parent, {
			refresh: highlight,
			selling_price_list: refresh_prices,
			conversion_rate: refresh_prices,
			plc_conversion_rate: refresh_prices,
		});
		frappe.ui.form.on(`${parent} Item`, {
			// ERPNext writes a fetched list price silently, then sets the rate: follow the rate too
			item_code: refresh_prices,
			rate: refresh_prices,
			price_list_rate: refresh_prices,
			uom: refresh_prices,
			conversion_factor: refresh_prices,
			qty: refresh_prices,
			// grid rows are reused after a removal: highlight again
			items_remove: (frm) => setTimeout(() => highlight(frm), 0),
		});
	}
}
