"""Jarvis Tool Write: the write ledger of agent tool calls.

One row per tracked write tool call, named from ``(conversation, tool_call_id)`` so a
second request with the same id collides instead of running again. Every change goes
through ``jarvis.chat.tool_write_ledger`` (insert, then fenced updates); there is no
desk create or edit.
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisToolWrite(NotRenamable, Document):
	pass


def on_doctype_update():
	"""The gate reads a chat's running rows; add_index no-ops when it exists."""
	frappe.db.add_index("Jarvis Tool Write", ["conversation", "status"])
