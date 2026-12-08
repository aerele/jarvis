"""Jarvis Preference Evidence - child rows of ``Jarvis Preference Suggestion.evidence``:
the day, chat and quote each habit was seen in."""

from frappe.model.document import Document

from jarvis.permissions import ChangedThroughParentOnly, NotRenamable


class JarvisPreferenceEvidence(ChangedThroughParentOnly, NotRenamable, Document):
	pass
