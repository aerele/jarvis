from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisUserAgentWorkPart(NotRenamable, Document):
	pass
