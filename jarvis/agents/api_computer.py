"""The person's own computer with an agent, for the SPA (Amendments 17).

Every endpoint names the agent only: the person is always the session user, so nobody
sees, takes or closes another person's computer, the agent's owner included. The same
access rule as a chat applies (``access.may_use``), except that a person may always
close their own computer. Each returns ``{"ok": True, "data": ...}`` or throws.
"""

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, computer, site_logins
from jarvis.chat import user_agents
from jarvis.exceptions import JarvisError
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

_FIELDS = ["name", "agent_id", "owner", "enabled", "visibility", "computer"]
LOGINS_OFF_SAVE = "Saved logins are not switched on for this workspace."
NOT_YOURSELF = "Only the person themselves can do this, not someone acting as them."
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
def list_site_logins(name: str | None = None) -> dict:
	"""``data``: ``[{name, host, username, label, last_used, created}]``, the caller's own saved
	logins. With ``name`` (an agent the caller may use) each row also has ``allowed`` (that
	agent may use it) and ``no_ask`` (it signs in there without asking). Never the password.
	An empty list while the operator has saved logins off."""
	refuse_in_tool_dispatch()
	if not computer.logins_enabled():
		return _ok([])
	agent = _usable(name).name if name else None
	return _ok(site_logins.list_for(frappe.session.user, agent))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_site_login(
	host: str | None = None,
	username: str | None = None,
	password: str | None = None,
	label: str | None = None,
	card: str | None = None,
	conversation: str | None = None,
	agent: str | None = None,
) -> dict:
	"""Save the caller's login for a website (https only), or replace its password.
	``data``: ``{name, host, username, label, last_used, created, allowed, no_ask, continued}``.
	The login is allowed for ONE agent: the card's agent, or ``agent`` (the Logins tab of an
	agent the caller may use; required without ``card``).

	With ``card`` (the token of the caller's own waiting ``login_request`` card) the website
	is the card's sealed one: a ``host`` that differs is refused, and so is a card of
	another person, of another chat (``conversation``), or one already answered. Then the
	card is answered and the agent's turn continues ("Sign in now"); ``continued`` says so.
	Without ``card`` (the settings form) the person's ``host`` is checked like a browser
	address. The password is never returned or logged: Frappe hides a request value named
	``password`` in its error records, and this app logs no request values."""
	refuse_in_tool_dispatch()
	_refuse_impersonated()
	user_agents.require_enabled()
	if not computer.available():
		frappe.throw(_(computer.SITE_OFF), computer.ComputerUnavailable)
	if not computer.logins_enabled():
		frappe.throw(_(LOGINS_OFF_SAVE), frappe.PermissionError)
	user = frappe.session.user
	request = _login_request(card, user, conversation, "login_request") if card else None
	allowed_for = request.agent if request else (_usable(agent).name if agent else None)
	if not allowed_for:
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	try:
		if request and host not in (None, "") and site_logins.login_host(host) != request.host:
			frappe.throw(_("This login is for another website than the one asking."), frappe.PermissionError)
		saved = site_logins.save(
			user, request.host if request else host, username, password, label, agent=allowed_for
		)
	except JarvisError as exc:
		frappe.throw(_(str(exc)))
	finally:
		password = None
	continued = False
	if request:
		from jarvis.chat.actions_api import _confirm_core

		frappe.flags.jarvis_login_card_save = card
		# The login this answer saved: "Save and sign in" types exactly this one (computer.login_saved).
		frappe.flags.jarvis_login_saved_name = saved.get("name")
		try:
			answer = _confirm_core(card, request.conversation)
		finally:
			frappe.flags.jarvis_login_card_save = None
			frappe.flags.jarvis_login_saved_name = None
		continued = bool(isinstance(answer, dict) and answer.get("ok"))
	return _ok({**saved, "continued": continued})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_site_login(name: str) -> dict:
	"""Delete one of the caller's saved logins. ``data``: ``{"name": name}``."""
	refuse_in_tool_dispatch()
	site_logins.delete(frappe.session.user, name)
	return _ok({"name": name})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def allow_site_login(name: str, login: str) -> dict:
	"""The caller lets the agent ``name`` use their saved login ``login`` ("Use my saved
	login for <site>" in that agent's Logins tab). Each sign-in still asks first.
	``data``: the login as ``list_site_logins(name)`` shows it."""
	refuse_in_tool_dispatch()
	_refuse_impersonated()
	user_agents.require_enabled()
	if not computer.logins_enabled():
		frappe.throw(_(LOGINS_OFF_SAVE), frappe.PermissionError)
	agent = _usable(name).name
	user = frappe.session.user
	site_logins.allow(user, login, agent)
	return _ok(next(r for r in site_logins.list_for(user, agent) if r["name"] == login))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def ask_before_sign_in(name: str, login: str) -> dict:
	"""The agent ``name`` asks the caller again before each sign-in with ``login`` (undoes
	"Do not ask again"). ``data``: the login as ``list_site_logins(name)`` shows it."""
	refuse_in_tool_dispatch()
	agent = _usable(name).name
	user = frappe.session.user
	site_logins.set_no_ask(user, login, agent, False)
	return _ok(next(r for r in site_logins.list_for(user, agent) if r["name"] == login))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def confirm_site_login(card: str, conversation: str | None = None, remember: int = 0) -> dict:
	"""The caller says yes on their own waiting sign-in card (``login_consent``): the saved
	login is typed on that page now. ``remember`` = "Do not ask again for this site and this
	agent". Only the person the card is for, from the app (never from a tool call or the
	chat). ``data``: ``{continued}``."""
	refuse_in_tool_dispatch()
	_refuse_impersonated()
	user_agents.require_enabled()
	if not computer.logins_enabled():
		frappe.throw(_(LOGINS_OFF_SAVE), frappe.PermissionError)
	request = _login_request(card, frappe.session.user, conversation, "login_consent")
	from jarvis.chat.actions_api import _confirm_core

	frappe.flags.jarvis_login_card_save = card
	frappe.flags.jarvis_login_remember = bool(cint(remember))
	try:
		answer = _confirm_core(card, request.conversation)
	finally:
		frappe.flags.jarvis_login_card_save = None
		frappe.flags.jarvis_login_remember = None
	return _ok({"continued": bool(isinstance(answer, dict) and answer.get("ok"))})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def signed_in_by_hand(card: str, conversation: str | None = None) -> dict:
	"""The caller signed in by hand on the computer: their own waiting sign-in card
	(``login_request`` or ``login_consent``) is closed. Nothing is typed and no agent turn
	starts; the agent's next turn is told to look at the page. Returns the discard result."""
	refuse_in_tool_dispatch()
	_refuse_impersonated()
	user_agents.require_enabled()
	request = _login_request(card, frappe.session.user, conversation, ("login_request", "login_consent"))
	from jarvis.chat import agent_notes
	from jarvis.chat.actions_api import _dismiss_core

	# typed=True: no "the user declined" note, the one below is true instead.
	result = _dismiss_core(card, request.conversation, typed=True)
	if request.conversation and result.get("ok") and result.get("reason_code") != "already_handled":
		try:
			agent_notes.append(
				request.conversation,
				f"the person says they signed in to {request.host} by hand in the computer, so the "
				"sign-in card was closed. Look at the page before you go on. Ask for this sign-in "
				"again only if the page still shows a sign-in form.",
			)
		except Exception:
			frappe.log_error(title="signed_in_by_hand note failed", message=frappe.get_traceback())
	return result


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def confirm_pay(card: str, conversation: str | None = None) -> dict:
	"""The caller presses Pay on their own waiting "Approve payment" card (``pay_approval``):
	the sealed pay click is made now, once, if the box, the page host and the card's age still
	match. Only the person the card is for, from the app (never from a tool call or the chat).
	``data``: ``{continued}``."""
	refuse_in_tool_dispatch()
	_refuse_impersonated()
	user_agents.require_enabled()
	if not computer.available():
		frappe.throw(_(computer.SITE_OFF), computer.ComputerUnavailable)
	request = _login_request(card, frappe.session.user, conversation, "pay_approval")
	from jarvis.chat.actions_api import _confirm_core

	frappe.flags.jarvis_login_card_save = card
	try:
		answer = _confirm_core(card, request.conversation)
	finally:
		frappe.flags.jarvis_login_card_save = None
	return _ok({"continued": bool(isinstance(answer, dict) and answer.get("ok"))})


def _login_request(card, user: str, conversation, kind: str | tuple) -> frappe._dict:
	"""The caller's own waiting sign-in card of ``kind`` (or of one of several kinds):
	``{host, agent, conversation}`` as sealed at park, or a refusal."""
	from jarvis.chat import pending_confirm

	record = pending_confirm.peek(card) if isinstance(card, str) else None
	preview = (record or {}).get("preview") or {}
	shown = preview.get("card") if isinstance(preview, dict) else None
	if (
		not record
		or record.get("owner") != user
		or record.get("tool") != "computer_act"
		or not isinstance(shown, dict)
		or shown.get("kind") not in ((kind,) if isinstance(kind, str) else kind)
		or not shown.get("host")
		or (conversation and conversation != record.get("conversation"))
	):
		gone = (
			"This payment request is no longer open."
			if kind == "pay_approval"
			else "This sign-in request is no longer open."
		)
		frappe.throw(_(gone), frappe.PermissionError)
	return frappe._dict(
		host=str(shown["host"]),
		agent=str(shown.get("agent") or ""),
		conversation=record.get("conversation") or None,
	)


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


def _refuse_impersonated() -> None:
	"""S7 of the saved logins review: an admin acting as the person (Frappe's impersonation)
	can neither save, allow nor say yes to a sign-in with the person's saved logins."""
	data = getattr(frappe.session, "data", None) or {}
	if data.get("impersonated_by"):
		frappe.throw(_(NOT_YOURSELF), frappe.PermissionError)


def _ok(data) -> dict:
	return {"ok": True, "data": data}
