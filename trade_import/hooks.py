app_name = "trade_import"
app_title = "Trade Import"
app_publisher = "Fake Company SARL"
app_description = "Dossier Importation, landed cost split, import reports, supplier credit limit, cash count"
app_email = "ahmedchioua@gmail.com"
app_license = "gpl-3.0"

# Apps
# ------------------

required_apps = ["erpnext"]

# Fixtures
# --------
# Every Desk customization of this app. Export with:
#   bench --site <site> export-fixtures --app trade_import
fixtures = [
	{
		"dt": "Custom Field",
		"filters": [
			[
				"name",
				"in",
				[
					"Purchase Order-dossier_importation",
					"Purchase Order Item-dossier_importation",
					"Purchase Receipt-dossier_importation",
					"Purchase Invoice-dossier_importation",
					"Item-volume_par_unite",
					"Purchase Invoice Item-type_frais_importation",
					"Landed Cost Voucher-dossier_importation",
					"Landed Cost Voucher-avoirs_frais",
					"Landed Cost Voucher-entrees_especes",
					"Journal Entry-dossier_importation",
					"Journal Entry-type_frais_importation",
					"Journal Entry-justificatif",
					"Quotation Item-prix_standard",
					"Sales Order Item-prix_standard",
					"Delivery Note Item-prix_standard",
					"Sales Invoice Item-prix_standard",
					"Customer-mode_facturation",
					"Customer-periode_facturation",
				],
			]
		],
	},
	{
		"dt": "Type Frais Importation",
		"filters": [
			[
				"name",
				"in",
				[
					"Fret international",
					"Assurance",
					"Droits de douane",
					"Transit / dédouanement",
					"Magasinage / frais de port",
					"Transport local",
					"Frais bancaires",
					"Commission",
					"Autre",
				],
			]
		],
	},
	{"dt": "Role", "filters": [["name", "in", ["Responsable Import"]]]},
	# Client prices: the full Item Price form, with the client and the dates (the quick entry has
	# only the item, unit, list and price, so a client price could not get its end date there).
	# Less noise on prices, nothing a user chooses there:
	# - Achat and Vente are read-only copies of the price list's kind;
	# - the price's currency is a read-only copy of its list's, shown only when it is not the
	#   system's default currency;
	# - the price list's countries show only once a list has some: they restrict the list to
	#   clients addressed in those countries (ERPNext refuses a sales document otherwise), so a
	#   list that has them must still show them.
	{
		"dt": "Property Setter",
		"filters": [
			[
				"name",
				"in",
				[
					"Item Price-main-quick_entry",
					"Item Price-buying-hidden",
					"Item Price-selling-hidden",
					"Item Price-currency-depends_on",
					"Price List-countries-depends_on",
				],
			]
		],
	},
]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "trade_import",
# 		"logo": "/assets/trade_import/logo.png",
# 		"title": "Trade Import",
# 		"route": "/trade_import",
# 		"has_permission": "trade_import.api.permission.has_app_permission",
# 	}
# ]

# The dock, the rail down the left of the desk, is a document rather than a hook. Author it in
# Manage Dock on a developer-mode site and press Export to App, and it is written to
# `trade_import/dock/trade_import/trade_import.json` for git to carry. An app that ships none has no
# rail: its sidebar gets a switcher in the header instead.
#
# A companion app, one that extends a host app rather than standing on its own, says so with
# `mount_on` on that same record, and its entries are appended to the host's rail. Mounting keeps
# the companion off the apps screen, so it takes precedence over any add_to_apps_screen above.

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/trade_import/css/trade_import.css"
# app_include_js = "/assets/trade_import/js/trade_import.js"

# include js, css files in header of web template
# web_include_css = "/assets/trade_import/css/trade_import.css"
# web_include_js = "/assets/trade_import/js/trade_import.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "trade_import/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# Client prices (trade_import.client_prices): « Prix standard » on the sales rows, the client's
# prices from the client form, the end date of a client price.
# Periodic invoicing (trade_import.periodic_invoicing): « Facturer les BL » on the client form and,
# for every « Périodique » client at once, on the list of sales invoices.
# Client statement (trade_import.customer_statement): « Relevé de compte » on the client form.
# TVA des ventes (trade_import.sales_tax): the tax template and rows read-only to who may not change them.
doctype_js = {
	"Quotation": ["public/js/prix_standard.js", "public/js/tva_ventes.js"],
	"Sales Order": ["public/js/prix_standard.js", "public/js/tva_ventes.js"],
	"Delivery Note": ["public/js/prix_standard.js", "public/js/tva_ventes.js"],
	# and « Update stock », which follows the delivery note rule
	"Sales Invoice": ["public/js/prix_standard.js", "public/js/tva_ventes.js", "public/js/sales_invoice.js"],
	"Customer": [
		"public/js/customer_prices.js",
		"public/js/customer_periodic_invoicing.js",
		"public/js/customer_statement.js",
	],
	"Item Price": "public/js/item_price.js",
}
# The sales invoice form reads the delivery note rule at each page load
# (stock_comptable.extend_bootinfo); the four sales forms whether the TVA is read-only to the user
# (sales_tax.extend_bootinfo).
extend_bootinfo = [
	"trade_import.stock_comptable.extend_bootinfo",
	"trade_import.sales_tax.extend_bootinfo",
]
doctype_list_js = {"Sales Invoice": "public/js/sales_invoice_list.js"}
# doctype_kanban_js = {"doctype" : "public/js/doctype_kanban.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "trade_import/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "trade_import.utils.jinja_methods",
# 	"filters": "trade_import.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "trade_import.install.before_install"
after_install = "trade_import.customer_statement.sync_print_format_html"

# Uninstallation
# ------------

# before_uninstall = "trade_import.uninstall.before_uninstall"
# after_uninstall = "trade_import.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "trade_import.utils.before_app_install"
# after_app_install = "trade_import.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "trade_import.utils.before_app_uninstall"
# after_app_uninstall = "trade_import.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "trade_import.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "trade_import.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "trade_import.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["trade_import.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# These only deny, on top of Frappe's and ERPNext's own rules, and return nothing while their
# setting is off. One dict each: a second assignment would silently replace the first. Two modules
# on one DocType: a list of both functions.
# - trade_import.cost_confidentiality (Payment Entry and buying Item Prices: only with
#   masquer_paiements_fournisseurs on)
# - trade_import.sales_controls (Trade Import Settings, section Ventes)
permission_query_conditions = {
	"Number Card": "trade_import.cost_confidentiality.number_card_query_conditions",
	"Payment Entry": [
		"trade_import.cost_confidentiality.payment_entry_query_conditions",
		"trade_import.sales_controls.payment_entry_query_conditions",
	],
	"Customer": "trade_import.sales_controls.customer_query_conditions",
	"Quotation": "trade_import.sales_controls.quotation_query_conditions",
	"Sales Order": "trade_import.sales_controls.sales_order_query_conditions",
	"Sales Invoice": "trade_import.sales_controls.sales_invoice_query_conditions",
	"Delivery Note": "trade_import.sales_controls.delivery_note_query_conditions",
	"POS Invoice": "trade_import.sales_controls.pos_invoice_query_conditions",
	"Contact": "trade_import.sales_controls.contact_query_conditions",
	"Address": "trade_import.sales_controls.address_query_conditions",
	"Item Price": [
		"trade_import.cost_confidentiality.item_price_query_conditions",
		"trade_import.sales_controls.item_price_query_conditions",
	],
}

has_permission = {
	"Number Card": "trade_import.cost_confidentiality.number_card_has_permission",
	"Payment Entry": [
		"trade_import.cost_confidentiality.payment_entry_has_permission",
		"trade_import.sales_controls.has_permission",
	],
	"Customer": "trade_import.sales_controls.has_permission",
	"Quotation": "trade_import.sales_controls.has_permission",
	"Sales Order": "trade_import.sales_controls.has_permission",
	"Sales Invoice": "trade_import.sales_controls.has_permission",
	"Delivery Note": "trade_import.sales_controls.has_permission",
	"POS Invoice": "trade_import.sales_controls.has_permission",
	"Contact": "trade_import.sales_controls.has_permission",
	"Address": "trade_import.sales_controls.has_permission",
	"Item Price": [
		"trade_import.cost_confidentiality.item_price_has_permission",
		"trade_import.sales_controls.has_permission",
	],
}

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Supplier": {
		"before_validate": "trade_import.foreign_payables.attach_party_account",
	},
	"Customer": {
		"before_insert": "trade_import.sales_controls.add_sales_person_to_new_customer",
		# a « Périodique » client has its period (trade_import.periodic_invoicing)
		"validate": "trade_import.periodic_invoicing.validate_billing_mode",
	},
	# Buying prices hidden with supplier payments; client prices: end date, length, below-standard
	# approval, standard prices kept to their role (and Stock Settings' auto prices off).
	"Item Price": {
		"validate": [
			"trade_import.cost_confidentiality.validate_buying_price",
			"trade_import.client_prices.validate_item_price",
		],
		"on_trash": "trade_import.client_prices.item_price_on_trash",
	},
	"Stock Settings": {
		"validate": "trade_import.client_prices.stock_settings_validate",
	},
	"Company": {
		"on_update": "trade_import.foreign_payables.company_on_update",
	},
	"Sales Invoice": {
		"before_validate": "trade_import.sales_tax.apply_default_sales_tax",
		"validate": [
			"trade_import.stock_comptable.validate_sales_invoice",
			"trade_import.client_prices.set_prix_standard",
			"trade_import.periodic_invoicing.warn_other_unbilled_delivery_notes",
		],
		"on_submit": "trade_import.stock_comptable.on_submit_sales_invoice",
		"on_cancel": "trade_import.stock_comptable.on_cancel_sales_invoice",
		"before_submit": "trade_import.sales_controls.check_price_list_approval",
	},
	"Delivery Note": {
		"before_validate": "trade_import.sales_tax.apply_default_sales_tax",
		"validate": "trade_import.client_prices.set_prix_standard",
		"before_cancel": "trade_import.stock_comptable.before_cancel_delivery_note",
		"on_cancel": "trade_import.stock_comptable.on_cancel_delivery_note",
	},
	"Purchase Receipt": {
		"validate": "trade_import.dossier.receipts.link_purchase_document",
		"on_submit": [
			"trade_import.stock_comptable.on_submit_stock_voucher",
			"trade_import.dossier.receipts.receipt_on_submit",
		],
		"on_cancel": [
			"trade_import.stock_comptable.on_cancel_stock_voucher",
			"trade_import.dossier.receipts.receipt_on_cancel",
		],
	},
	"Landed Cost Voucher": {
		"validate": "trade_import.dossier.costs.voucher_validate",
		"before_cancel": "trade_import.dossier.costs.voucher_before_cancel",
		"on_submit": "trade_import.dossier.costs.voucher_on_submit",
		"on_cancel": "trade_import.dossier.costs.voucher_on_cancel",
	},
	"Journal Entry": {
		"validate": "trade_import.dossier.costs.cash_entry_validate",
		"before_cancel": "trade_import.dossier.costs.cash_entry_before_cancel",
		"on_submit": "trade_import.dossier.costs.cash_entry_on_submit",
		"on_cancel": "trade_import.dossier.costs.cash_entry_on_cancel",
	},
	"Stock Entry": {
		"on_submit": "trade_import.stock_comptable.on_submit_stock_voucher",
		"on_cancel": "trade_import.stock_comptable.on_cancel_stock_voucher",
	},
	# Other vouchers that move real stock outside the Delivery Note. The mirror reads their
	# Stock Ledger Entries, so a Purchase Invoice without update stock posts nothing.
	"Purchase Invoice": {
		"validate": [
			"trade_import.dossier.receipts.link_purchase_document",
			"trade_import.dossier.costs.invoice_validate",
		],
		"before_update_after_submit": "trade_import.dossier.costs.invoice_before_update_after_submit",
		"before_cancel": "trade_import.dossier.costs.invoice_before_cancel",
		"on_submit": [
			"trade_import.stock_comptable.on_submit_stock_voucher",
			"trade_import.dossier.costs.invoice_on_submit",
			"trade_import.dossier.receipts.goods_invoice_on_change",
		],
		"on_cancel": [
			"trade_import.stock_comptable.on_cancel_stock_voucher",
			"trade_import.dossier.costs.invoice_on_cancel",
			"trade_import.dossier.receipts.goods_invoice_on_change",
		],
	},
	"Subcontracting Receipt": {
		"on_submit": "trade_import.stock_comptable.on_submit_stock_voucher",
		"on_cancel": "trade_import.stock_comptable.on_cancel_stock_voucher",
	},
	"Asset Capitalization": {
		"on_submit": "trade_import.stock_comptable.on_submit_stock_voucher",
		"on_cancel": "trade_import.stock_comptable.on_cancel_stock_voucher",
	},
	"Stock Reconciliation": {
		"on_submit": "trade_import.stock_comptable.on_submit_stock_reconciliation",
		"on_cancel": "trade_import.stock_comptable.on_cancel_stock_voucher",
	},
	# Selling below the price list: only the role set in Trade Import Settings submits.
	# TVA des ventes: the default sales tax template on quotes, orders, delivery notes and invoices.
	"Quotation": {
		"before_validate": "trade_import.sales_tax.apply_default_sales_tax",
		"validate": "trade_import.client_prices.set_prix_standard",
		"before_submit": "trade_import.sales_controls.check_price_list_approval",
	},
	"Sales Order": {
		"before_validate": "trade_import.sales_tax.apply_default_sales_tax",
		"validate": "trade_import.client_prices.set_prix_standard",
		"before_submit": "trade_import.sales_controls.check_price_list_approval",
	},
	"POS Invoice": {
		"before_submit": "trade_import.sales_controls.check_price_list_approval",
	},
}

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"trade_import.tasks.all"
# 	],
# 	"daily": [
# 		"trade_import.tasks.daily"
# 	],
# 	"hourly": [
# 		"trade_import.tasks.hourly"
# 	],
# 	"weekly": [
# 		"trade_import.tasks.weekly"
# 	],
# 	"monthly": [
# 		"trade_import.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "trade_import.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "trade_import.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# Cost confidentiality: the desk computes Number Cards, Dashboard Charts and Report Builder
# aggregates from what it sends; check the aggregated field's permlevel first, then hand over to
# Frappe. Keep in step with trade_import.cost_confidentiality.GUARDED_METHODS (tested). after_migrate
# warns when another app's override of any method below wins.
override_whitelisted_methods = {
	"frappe.desk.doctype.number_card.number_card.get_result": "trade_import.cost_confidentiality.get_number_card_result",
	"frappe.desk.doctype.number_card.number_card.get_percentage_difference": "trade_import.cost_confidentiality.get_number_card_percentage_difference",
	"frappe.desk.doctype.dashboard_chart.dashboard_chart.get": "trade_import.cost_confidentiality.get_dashboard_chart",
	"frappe.desk.reportview.get": "trade_import.cost_confidentiality.report_view_get",
	"frappe.desk.reportview.get_list": "trade_import.cost_confidentiality.report_view_get_list",
	"frappe.desk.reportview.export_query": "trade_import.cost_confidentiality.report_view_export_query",
	# Sales controls: « Mise à jour des articles » lowers rates on a submitted Quotation or Sales
	# Order without a submission; re-check the changed rows.
	"erpnext.controllers.accounts_controller.update_child_qty_rate": "trade_import.sales_controls.update_child_qty_rate",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# Client prices: the client's Item Prices in the Connexions of the client form.
override_doctype_dashboards = {
	"Customer": "trade_import.client_prices.customer_dashboard",
}

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Warn when another app's override of a guarded method takes precedence over trade_import's.
after_migrate = [
	"trade_import.cost_confidentiality.warn_if_overridden_elsewhere",
	# the statement's layout file into its Print Format record (trade_import.customer_statement)
	"trade_import.customer_statement.sync_print_format_html",
]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

ignore_links_on_delete = ["Stock Comptable Entry"]

# After the setup wizard: the foreign-currency supplier payable accounts once it has made the
# company, and Stock Settings auto insert of item prices switched off again (client prices).
setup_wizard_complete = [
	"trade_import.foreign_payables.after_setup_wizard",
	# the wizard switches on Stock Settings auto insert of item prices: off again with role_prix_standard
	"trade_import.client_prices.keep_auto_insert_off",
]

# Request Events
# ----------------
# before_request = ["trade_import.utils.before_request"]
# after_request = ["trade_import.utils.after_request"]

# Job Events
# ----------
# before_job = ["trade_import.utils.before_job"]
# after_job = ["trade_import.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"trade_import.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
