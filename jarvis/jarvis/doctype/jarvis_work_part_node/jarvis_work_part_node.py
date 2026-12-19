from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisWorkPartNode(NotRenamable, Document):
	pass
