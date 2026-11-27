"""Agent memory API: the caller's own memory with one agent.

Frozen contract (docs/agents-framework-contract.md, "Endpoints"). Every endpoint returns
``{"ok": True, "data": ...}`` or throws. The caller names the agent only: the person is
always the session user, so nobody reads or changes another person's memory, the agent's
owner included. A write needs the agent to keep memory; a read or a clear does not.
"""

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, memory
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

STALE = "Your memory changed since you opened it. Reload it and try again."


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_my_memory(agent: str) -> dict:
	"""``data``: ``{agent, content, version, bytes, max_bytes}``."""
	user_agents.require_enabled()
	return _ok(agent, memory.read(agent, frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_my_memory(agent: str, content: str, base_version: str | None = None) -> dict:
	"""Compare and set on ``base_version``. ``data``: same shape as get_my_memory. A stale
	base, no base while text is stored, or text over 8,192 bytes is refused."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	if not access.may_use(agent, user):
		frappe.throw(
			_("You cannot use this agent. Ask its owner to share it with you."), frappe.PermissionError
		)
	if not cint(frappe.db.get_value(user_agents.DOCTYPE, agent, "memory_enabled")):
		frappe.throw(_("This agent does not keep memory."))
	try:
		_write_once_more(agent, user, content, base_version)
	except memory.MemoryConflict:
		frappe.throw(_(STALE))
	except memory.MemoryTooLarge as exc:
		frappe.throw(
			_("Memory can be at most {0} bytes. This text is {1}.").format(memory.MAX_BYTES, exc.size)
		)
	return _ok(agent, memory.read(agent, user))


def _write_once_more(agent: str, user: str, content: str, base_version: str | None) -> None:
	"""``memory.write``, tried a second time after a deadlock or a lock timeout (two saves
	of the same row at once), as ``remember`` does. A duplicate first insert is retried
	inside ``memory.write``. Still busy: a plain sentence."""
	for attempt in range(2):
		try:
			memory.write(agent, user, content, base_version)
			return
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			if attempt:
				frappe.throw(_("Your memory is being saved from another place. Try again in a moment."))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def clear_my_memory(agent: str) -> dict:
	"""``data``: same shape as get_my_memory, content empty."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	# A person who lost access can still wipe the memory they already have.
	if not (access.may_use(agent, user) or memory.has_row(agent, user)):
		frappe.throw(
			_("You cannot use this agent. Ask its owner to share it with you."), frappe.PermissionError
		)
	memory.clear(agent, user)
	return _ok(agent, {"content": "", "version": memory.EMPTY_VERSION})


def _ok(agent: str, state: dict) -> dict:
	return {
		"ok": True,
		"data": {
			"agent": agent,
			"content": state["content"],
			"version": state["version"],
			"bytes": len(state["content"].encode("utf-8")),
			"max_bytes": memory.MAX_BYTES,
		},
	}
