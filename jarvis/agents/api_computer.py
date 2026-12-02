"""The person's own computer with an agent, for the SPA (Amendments 17).

Every endpoint names the agent only: the person is always the session user, so nobody
sees, takes or closes another person's computer, the agent's owner included. The same
access rule as a chat applies (``access.may_use``), except that a person may always
close their own computer. Each returns ``{"ok": True, "data": ...}`` or throws.
"""

import frappe
from frappe import _

from jarvis.agents import access, computer, site_logins
from jarvis.chat import user_agents
from jarvis.exceptions import JarvisError
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

_FIELDS = ["name", "agent_id", "owner", "enabled", "visibility", "computer"]
LOGINS_OFF_SAVE = "Saved logins are not switched on for this workspace."
_NOT_FOUND = "This agent was not found, or it is not shared with you."
_OFF = {
	"available": False,
	"enabled": False,
	"state": "off",
	"control": "agent",
	"url": "",
	"title": "",
	"can_watch": False,
	"logins_available": False,
	"browser": "",
	"keeps_work": False,
}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_computer(name: str) -> dict:
	"""``data``: ``{available, enabled, state: off | closed | ready, control: agent | person,
	url, title, can_watch, logins_available, browser}``. ``off`` while the site or the agent has no computer.
	``can_watch``: the caller's own computer is open, so ``watch`` and ``get_preview`` work.
	``browser``: ``open`` or ``closed`` (the person closed the window: normal, the agent's next
	page action opens it again), "" when the computer is not ready."""
	if not user_agents.is_enabled():
		return _ok(dict(_OFF))
	return _ok(computer.view(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def take_control(name: str) -> dict:
	"""``data``: ``{view_url, expires_at, control: "person"}``. The agent's computer actions
	wait until ``hand_back``. ``view_url`` opens once, within a minute."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(computer.take_control(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def watch(name: str) -> dict:
	"""RC20. ``data``: ``{view_url, expires_at, control: agent | person}``: a view only link
	that opens once, within a minute. Who is in control does not change."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(computer.watch(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_preview(name: str) -> dict:
	"""RC22. ``data``: ``{image: "data:image/png;base64,...", at, masked}``, a small picture of
	the caller's own open computer. Polling is fine: the server asks the computer at most once
	every 2 seconds per person and agent. A computer that is closed (or just closed) answers
	``{image: null, at: null, closed: true}``: a late request is not an error."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(computer.preview(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def hand_back(name: str) -> dict:
	"""``data``: the ``get_computer`` shape after the agent has the computer again."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(computer.hand_back(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def close_computer(name: str) -> dict:
	"""``data``: the ``get_computer`` shape after the computer is destroyed. A person who
	lost the share can still close their own computer."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	row = frappe.db.get_value(user_agents.DOCTYPE, name, _FIELDS, as_dict=True) if name else None
	user = frappe.session.user
	# Without the share, only a person who has an open computer with the agent gets past.
	if not row or not (access.row_allows(row, user) or computer.has_live(row.name, user)):
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	return _ok(computer.close_for(row, user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_computer_activity(name: str, limit: int | None = 50) -> dict:
	"""``data``: ``[{at, kind, target, ok}]``, the caller's own recent computer actions with
	this agent, newest first (at most 200). ``kind``: open, close, browse, look, act, login,
	shell, file or save (a picture of the screen reads as look). ``target``: the website for
	browse and login, else empty (never a command, path or typed text). A person who lost
	the share still sees their own past actions."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	row = frappe.db.get_value(user_agents.DOCTYPE, name, _FIELDS, as_dict=True) if name else None
	user = frappe.session.user
	if not row or not (
		access.row_allows(row, user) or frappe.db.exists(computer.ACTION, {"agent": row.name, "person": user})
	):
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	return _ok(computer.activity(row.name, user, limit))


# --------------------------------------------------------------------------- #
# RC23: the person's saved logins (never the password)
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_site_logins() -> dict:
	"""``data``: ``[{name, host, username, label, last_used}]``, the caller's own saved
	logins. Never the password. An empty list while the operator has saved logins off."""
	refuse_in_tool_dispatch()
	if not computer.logins_enabled():
		return _ok([])
	return _ok(site_logins.list_for(frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_site_login(
	host: str | None = None,
	username: str | None = None,
	password: str | None = None,
	label: str | None = None,
	card: str | None = None,
	conversation: str | None = None,
) -> dict:
	"""Save the caller's login for a website (https only), or replace its password.
	``data``: ``{name, host, username, label, last_used, continued}``.

	With ``card`` (the token of the caller's own waiting ``login_request`` card) the website
	is the card's sealed one: a ``host`` that differs is refused, and so is a card of
	another person, of another chat (``conversation``), or one already answered. Then the
	card is answered and the agent's turn continues ("Sign in now"); ``continued`` says so.
	Without ``card`` (the settings form) the person's ``host`` is checked like a browser
	address. The password is never returned or logged: Frappe hides a request value named
	``password`` in its error records, and this app logs no request values."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	if not computer.available():
		frappe.throw(_(computer.SITE_OFF), computer.ComputerUnavailable)
	if not computer.logins_enabled():
		frappe.throw(_(LOGINS_OFF_SAVE), frappe.PermissionError)
	user = frappe.session.user
	request = _login_request(card, user, conversation) if card else None
	try:
		if request and host not in (None, "") and site_logins.login_host(host) != request.host:
			frappe.throw(_("This login is for another website than the one asking."), frappe.PermissionError)
		saved = site_logins.save(user, request.host if request else host, username, password, label)
	except JarvisError as exc:
		frappe.throw(_(str(exc)))
	finally:
		password = None
	continued = False
	if request:
		from jarvis.chat.actions_api import _confirm_core

		frappe.flags.jarvis_login_card_save = card
		try:
			answer = _confirm_core(card, request.conversation)
		finally:
			frappe.flags.jarvis_login_card_save = None
		continued = bool(isinstance(answer, dict) and answer.get("ok"))
	return _ok({**saved, "continued": continued})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_site_login(name: str) -> dict:
	"""Delete one of the caller's saved logins. ``data``: ``{"name": name}``."""
	refuse_in_tool_dispatch()
	site_logins.delete(frappe.session.user, name)
	return _ok({"name": name})


def _login_request(card, user: str, conversation) -> frappe._dict:
	"""The caller's own waiting sign-in request card: ``{host, conversation}`` as sealed at
	park, or a refusal."""
	from jarvis.chat import pending_confirm

	record = pending_confirm.peek(card) if isinstance(card, str) else None
	preview = (record or {}).get("preview") or {}
	shown = preview.get("card") if isinstance(preview, dict) else None
	if (
		not record
		or record.get("owner") != user
		or record.get("tool") != "computer_act"
		or not isinstance(shown, dict)
		or shown.get("kind") != "login_request"
		or not shown.get("host")
		or (conversation and conversation != record.get("conversation"))
	):
		frappe.throw(_("This sign-in request is no longer open."), frappe.PermissionError)
	return frappe._dict(host=str(shown["host"]), conversation=record.get("conversation") or None)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_saved_files(name: str) -> dict:
	"""Amendments 30. ``data``: ``{files: [{name, path, size, saved_at}], count, bytes}``: the
	caller's own kept work folder with the agent, newest first (no computer needed)."""
	from jarvis.agents import computer_keep

	row = _usable(name)
	return _ok(computer_keep.saved_files(row.name, frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_saved_file(name: str, file: str) -> dict:
	"""Delete one file of the caller's own kept work folder with the agent. ``data``: the
	list as ``list_saved_files``. Another person's file is not found."""
	from jarvis.agents import computer_keep

	refuse_in_tool_dispatch()
	row = _usable(name)
	return _ok(computer_keep.delete_saved(row.name, frappe.session.user, file))


def _usable(name: str) -> frappe._dict:
	"""The agent row when the caller may use it, else a PermissionError."""
	row = frappe.db.get_value(user_agents.DOCTYPE, name, _FIELDS, as_dict=True) if name else None
	if not row or not access.row_allows(row, frappe.session.user):
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	return row


def _ok(data) -> dict:
	return {"ok": True, "data": data}
