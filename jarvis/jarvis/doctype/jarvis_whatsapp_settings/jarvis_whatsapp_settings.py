from frappe.model.document import Document

from jarvis.whatsapp import assistant_settings


class JarvisWhatsAppSettings(Document):
	def validate(self):
		self.update(
			assistant_settings.clean(
				self.assistant_enabled,
				self.assistant_name,
				self.assistant_aliases,
				self.message_retention_days,
			)
		)
