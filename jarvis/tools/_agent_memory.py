"""``recall`` and ``remember`` inside a user agent's session or routine run.

An agent keeps its own memory of each person (``jarvis.agents.memory``). In an agent
session both tools read and write THAT row for the session user and nothing else: an
agent whose memory is off, a routine run and a session whose agent cannot be found are
refused, and none of them falls back to the person's own ``Jarvis User Memory``.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint

from jarvis.agents import memory
from jarvis.chat import user_agents
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tools import _user_memory

OFF_MESSAGE = "This agent does not keep memory. Its owner can turn memory on for it."
UNKNOWN_MESSAGE = (
	"This agent session is not valid, so memory is not available. Start a new chat with the agent."
)
ROUTINE_MESSAGE = (
	"Memory is not available in a routine run, where no one is present to check what is stored. Do not retry."
)
DENIED_MESSAGE = "You cannot use this agent now, so its memory is not available."


def target() -> str | None:
	"""The agent row name whose memory this call uses, or None for an ordinary chat.
	Raises ``PermissionDeniedError`` for an agent call that may not use memory."""
	context = user_agents.agent_context()
	if context is None:
		return None
	if context.routine:
		raise PermissionDeniedError(ROUTINE_MESSAGE)
	if not context.agent:
		raise PermissionDeniedError(UNKNOWN_MESSAGE)
	if not cint(frappe.db.get_value(user_agents.DOCTYPE, context.agent, "memory_enabled")):
		raise PermissionDeniedError(OFF_MESSAGE)
	return context.agent


def recall_for() -> dict | None:
	"""The ``recall`` answer for an agent session or routine run, or None for an ordinary
	chat. An agent that keeps no memory answers an empty memory (the session-start
	warm-up asks every session); a routine run and an unknown agent are refused."""
	context = user_agents.agent_context()
	if context is None:
		return None
	if context.routine:
		raise PermissionDeniedError(ROUTINE_MESSAGE)
	if not context.agent:
		raise PermissionDeniedError(UNKNOWN_MESSAGE)
	if not cint(frappe.db.get_value(user_agents.DOCTYPE, context.agent, "memory_enabled")):
		return {"content": "", "version": memory.EMPTY_VERSION}
	return recall(context.agent)


def recall(agent: str) -> dict:
	try:
		state = memory.read(agent, frappe.session.user)
	except frappe.PermissionError as exc:
		raise PermissionDeniedError(DENIED_MESSAGE) from exc
	_user_memory.note_seen(state["version"])
	return state


def save(agent: str, content: str, base: str | None) -> dict:
	"""The ``remember`` result for an agent session (a saved receipt or a conflict)."""
	user = frappe.session.user
	try:
		version = memory.write(agent, user, content, base)["version"]
	except memory.MemoryConflict as conflict:
		_user_memory.note_seen(conflict.version)
		return {
			"saved": False,
			"conflict": True,
			"content": conflict.content,
			"version": conflict.version,
			"message": CONFLICT_MESSAGE,
		}
	except memory.MemoryTooLarge as exc:
		raise InvalidArgumentError(f"memory too large ({exc.size} bytes; max {memory.MAX_BYTES})") from exc
	except frappe.PermissionError as exc:
		raise PermissionDeniedError(DENIED_MESSAGE) from exc
	_user_memory.note_seen(version, after_commit=True)
	return {"saved": True, "bytes": len(content.encode("utf-8")), "version": version}


CONFLICT_MESSAGE = (
	"Not saved: the stored memory is not the version this save was built on (another chat "
	"may have saved since you read it). `content` is the memory as it stands now. Merge your new facts into it, keeping every "
	"line already there unless your fact replaces it. If a new fact contradicts a stored one, "
	"ask the user which holds before saving. Then call remember again with the merged blob "
	"and base_version set to `version`."
)
