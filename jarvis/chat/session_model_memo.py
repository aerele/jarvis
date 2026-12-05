"""Skip the per-turn ``sessions.patch`` when the session already runs the model this turn wants.

Prepare patches the session's model before every send (a pin, or ``None`` to reset it to
the agent's default), because the gateway keeps that choice on the session. The patch is
idempotent but not free: the gateway rewrites its session store for it, which took 1 to
3 s per turn on a busy one-CPU tenant and was one of the calls that timed out (R3). An
agent's fixed thread asks for the same model on every turn.

So prepare remembers, per session key, the model it last patched successfully, and skips
the patch while the next turn asks for the same one. It is safe because:

  * the memo is read only after the session probe found the session HEALTHY (an absent,
    restored or re-made session is patched again, and its memo is dropped);
  * a different model (the person picked another one, or the agent's model changed)
    differs from the memo, so it is patched at once;
  * the other writer of a session's model (``AgentSession.clear_session_model``, the pin
    sweep) drops the memo;
  * the memo expires after ``TTL_S``, so any other change is corrected within minutes.

A lost or cleared memo only means one more patch. Best-effort: Redis errors never fail a turn.
"""

from __future__ import annotations

import frappe

PREFIX = "jarvis:session_model_applied:"
TTL_S = 600
# ``None`` (reset to the agent's default) is a real instruction, distinct from any model name.
_RESET = "<reset-to-agent-default>"


def _key(session_key: str) -> str:
	return f"{PREFIX}{session_key}"


def _token(model_ref: str | None) -> str:
	return _RESET if model_ref is None else str(model_ref)


def already_applied(session_key: str | None, model_ref: str | None) -> bool:
	"""True when the last successful patch of ``session_key`` set ``model_ref``."""
	if not session_key:
		return False
	try:
		return frappe.cache().get_value(_key(session_key), expires=True) == _token(model_ref)
	except Exception:
		return False


def note_applied(session_key: str | None, model_ref: str | None) -> None:
	"""Remember that ``session_key`` now runs ``model_ref`` (call only after the patch returned)."""
	if not session_key:
		return
	try:
		frappe.cache().set_value(_key(session_key), _token(model_ref), expires_in_sec=TTL_S)
	except Exception:
		pass


def forget(session_key: str | None) -> None:
	"""Drop the memo: the next turn patches the session again."""
	if not session_key:
		return
	try:
		frappe.cache().delete_value(_key(session_key))
	except Exception:
		pass
