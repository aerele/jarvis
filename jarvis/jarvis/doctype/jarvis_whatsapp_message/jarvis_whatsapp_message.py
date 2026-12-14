from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisWhatsAppMessage(NotRenamable, Document):
	pass
