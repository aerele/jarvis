from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAgentAsk(NotRenamable, Document):
	pass
