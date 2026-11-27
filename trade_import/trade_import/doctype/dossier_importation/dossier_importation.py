from frappe.model.document import Document

from trade_import.dossier import lines


class DossierImportation(Document):
	"""One shipment: its orders, receipts and costs. The logic is in trade_import.dossier."""

	def validate(self):
		lines.check_lines(self)
		lines.prepare_lines(self)
		lines.set_totals(self)
		self.status = lines.status_of(self)
