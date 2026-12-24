from frappe.model.document import Document

from jarvis.permissions import NotRenamable, WrittenByServerOnly


class JarvisWhatsAppUser(WrittenByServerOnly, NotRenamable, Document):
	pass
