"""What one agent remembers about one person (``Jarvis Agent Memory``).

The row is keyed by (agent, person), so two people who use the same agent never share
or read each other's memory, and the agent's owner has no way to read a shared user's
row. Every read and write names the person: the callers pass the session user, never an
argument a model or a request can choose.

Write path (docs/agents-framework-contract.md, "Write paths"): the rows are written in
system context with ``frappe.db`` / ``new_doc``, only after ``access.may_use``. A write
is a compare and set on ``version`` (a short hash of the text, like ``remember``), under
a row lock, and the text is at most ``MAX_BYTES`` bytes.
"""

from __future__ import annotations

import frappe
from frappe import _

from jarvis.agents import access
from jarvis.tools._user_memory import version_of

DOCTYPE = "Jarvis Agent Memory"
MAX_BYTES = 8192
EMPTY_VERSION = version_of("")


class MemoryConflict(Exception):
	"""The stored memory is not the version the write was built on. ``content`` and
	``version`` are what is stored now."""

	def __init__(self, content: str, version: str):
		super().__init__("memory changed")
		self.content = content
		self.version = version


class MemoryTooLarge(ValueError):
	def __init__(self, size: int):
		super().__init__(f"memory too large ({size} bytes; max {MAX_BYTES})")
		self.size = size


def read(agent: str, user: str) -> dict:
	"""``{content, version}`` of ``user``'s memory with ``agent`` (empty when none yet).
	Refused for a person who may not use the agent."""
	_require_use(agent, user)
	content = frappe.db.get_value(DOCTYPE, {"agent": agent, "user": user}, "content") or ""
	return {"content": content, "version": version_of(content)}


def write(agent: str, user: str, content: str, base_version: str | None) -> dict:
	"""Replace ``user``'s memory with ``agent`` and return ``{version}``.

	``base_version`` is the version the new text was built on. A stored text with another
	version raises ``MemoryConflict``; no base counts as the empty memory, so it passes
	only while the stored text is empty. With no row at all the text is inserted. Raises ``MemoryTooLarge`` over ``MAX_BYTES``."""
	_require_use(agent, user)
	size = len((content or "").encode("utf-8"))
	if size > MAX_BYTES:
		raise MemoryTooLarge(size)
	content = content or ""
	for _attempt in range(2):
		row = frappe.db.get_value(
			DOCTYPE, {"agent": agent, "user": user}, ["name", "content"], as_dict=True, for_update=True
		)
		if row:
			return _replace(row, content, base_version)
		# No row: nothing to overwrite, so the text is inserted whatever the base was.
		if _insert(agent, user, content):
			return {"version": version_of(content)}
	raise MemoryConflict(*_current(agent, user))


def clear(agent: str, user: str) -> dict:
	"""Empty ``user``'s memory with ``agent``, whatever it held. A person who may no
	longer use the agent can still wipe their own memory, so only the row is touched."""
	frappe.db.set_value(
		DOCTYPE,
		{"agent": agent, "user": user},
		{"content": "", "version": EMPTY_VERSION},
	)
	return {"version": EMPTY_VERSION}


def has_row(agent: str, user: str) -> bool:
	return bool(frappe.db.exists(DOCTYPE, {"agent": agent, "user": user}))


def delete_for_agent(agent: str) -> None:
	"""Drop every person's memory of ``agent`` (the agent is being deleted)."""
	# System context: the owner deleting an agent removes everyone's row, none read.
	frappe.db.delete(DOCTYPE, {"agent": agent})


def _replace(row, content: str, base_version: str | None) -> dict:
	current = row.content or ""
	if (base_version or EMPTY_VERSION) != version_of(current):
		raise MemoryConflict(current, version_of(current))
	version = version_of(content)
	# System context after ``_require_use``: a plain column write, no document save.
	frappe.db.set_value(DOCTYPE, row.name, {"content": content, "version": version})
	return {"version": version}


def _insert(agent: str, user: str, content: str) -> bool:
	"""False when the unique (agent, user) index caught a concurrent first write."""
	doc = frappe.new_doc(DOCTYPE)
	doc.update({"agent": agent, "user": user, "content": content, "version": version_of(content)})
	try:
		# System context after ``_require_use``; the DocType is System Manager only.
		doc.insert(ignore_permissions=True)
	except frappe.UniqueValidationError:
		frappe.clear_messages()
		return False
	return True


def _current(agent: str, user: str) -> tuple[str, str]:
	content = frappe.db.get_value(DOCTYPE, {"agent": agent, "user": user}, "content") or ""
	return content, version_of(content)


def _require_use(agent: str, user: str) -> None:
	if not access.may_use(agent, user):
		frappe.throw(
			_("You cannot use this agent. Ask its owner to share it with you."), frappe.PermissionError
		)
