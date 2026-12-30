"""Jarvis Fleet Release - a Fleet sign-in this site dropped but could not yet tell
Fleet to release. Written, retried and removed only by
``jarvis.connectors.fleet_release``.

Never versioned (``track_changes: 0``): delivery state, not a business record.
"""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisFleetRelease(NotRenamable, Document):
	pass
