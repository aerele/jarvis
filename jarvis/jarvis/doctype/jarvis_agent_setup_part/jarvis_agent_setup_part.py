from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAgentSetupPart(NotRenamable, Document):
	pass
