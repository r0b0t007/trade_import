from frappe.model.document import Document

from trade_import.dossier import costs, lines, pricing


class DossierImportation(Document):
	"""One shipment: its orders, receipts and costs. The logic is in trade_import.dossier."""

	def before_insert(self):
		pricing.apply_pricing_defaults(self)

	def onload(self):
		# the price update writes standard prices: the form hides the button from other users
		from trade_import.client_prices import may_manage_standard_prices

		self.set_onload("may_manage_standard_prices", may_manage_standard_prices())

	def validate(self):
		if not self.flags.get("from_linked_document"):
			# A user save (form or REST API): what the server computes comes from the saved Dossier.
			lines.keep_server_state(self)
			costs.keep_cost_amounts(self)
			pricing.check_pricing_inputs(self)
		lines.check_lines(self)
		lines.prepare_lines(self)
		lines.set_totals(self)
		costs.prepare_costs(self)
		pricing.prepare_costing(self)
		pricing.set_prices(self)
		self.status = lines.status_of(self)
