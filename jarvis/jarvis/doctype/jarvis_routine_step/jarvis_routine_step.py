"""Jarvis Routine Step: child row of Jarvis Routine, one step of the stored flow."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisRoutineStep(NotRenamable, Document):
	pass
