"""One person, one name per agent (w74).

A person cannot have two agents with the same name: the builder (create and rename), the template
make, the Agents page create and the card controller's own save all use ``name_taken``. Names
are compared with whitespace collapsed, Unicode compatibility folded and case folded. Only the
person's OWN agents count, so a name of someone else's agent is never told. There is no database
unique key: old data may already hold duplicates, so a save that keeps an agent's own name passes.
"""

from __future__ import annotations

import frappe
from frappe import _

TAKEN = "You already have an agent called {name}. Pick another name."


def norm(name) -> str:
	"""A name as compared: whitespace collapsed, Unicode compatibility folded, case folded."""
	import unicodedata

	return " ".join(unicodedata.normalize("NFKC", str(name or "")).split()).casefold()


def name_taken(name, user: str, exclude: str | None = None, *, lock: bool = False) -> bool:
	"""True when ``user`` already owns an agent with this name. ``exclude`` is the agent's own
	record name (an update keeps its own name). ``lock``: a locking read, for the save itself.
	The same owner only; it reads the person's own rows by owner, never another person's."""
	wanted = norm(name)
	if not wanted or not user:
		return False
	table = frappe.qb.DocType("Jarvis User Agent")
	query = frappe.qb.from_(table).select(table.name, table.agent_name).where(table.owner == user)
	if lock:
		query = query.for_update()
	return any(name_ != exclude and norm(label) == wanted for name_, label in query.run())


def taken_message(name) -> str:
	return _(TAKEN).format(name=" ".join(str(name or "").split()))


def require_free(name, user: str, exclude: str | None = None, *, lock: bool = False) -> None:
	"""Raise a plain ``frappe.ValidationError`` when ``user`` already has an agent of this name."""
	if name_taken(name, user, exclude, lock=lock):
		frappe.throw(taken_message(name), frappe.ValidationError)
