"""Keep this site in step with admin: connection status, templates, delivery events and
incoming messages.

Admin holds every Meta secret and the webhook. This site pulls its own events when admin says
that a message waits (`nudge`), and by cron, but only while a number is connected, so sites
without WhatsApp cost nothing.
Events are applied and the cursor saved BEFORE the ack, so a crash in between replays
events (harmless: statuses only move forward) and never loses one.
"""

import json

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from jarvis._redis_lock import redis_lock
from jarvis.exceptions import JarvisError
from jarvis.whatsapp import client, inbound, install, mapping, queue, senders
from jarvis.whatsapp.db import committed
from jarvis.whatsapp.times import local_time

SETTINGS_DT = "Jarvis WhatsApp Settings"
MESSAGE_DT = "Jarvis WhatsApp Message"
TEMPLATE_DT = "Jarvis WhatsApp Template"
MAX_PAGES = 10
_RANK = {"Queued": 0, "Sent": 1, "Delivered": 2, "Read": 3}
_ORPHAN_TTL_S = 3600
_NUDGED = "pull"
_NUDGES_KEY = "jarvis:whatsapp:nudges"
MAX_NUDGES_PER_MIN = 30
NUDGE_WAIT_S = 30
_MESSAGE_SAVEPOINT = "whatsapp_message"
STATUS_EVERY_MIN = 60
# A number that stays on the Business app has 24 hours from its sign-in to finish setup, and the
# sign-in comes a little after Connect is pressed.
PENDING_FOR_H = 26
# Not a status of Meta's: the list of a newly connected account could not be read yet.
NOT_CHECKED = "NOT_CHECKED"
_TEMPLATE_KINDS = ("template_status", "template_category")
_MALFORMED = (KeyError, TypeError, ValueError, AttributeError)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def nudge() -> dict:
	"""Admin says that a message waits. It carries no data and is not signed: this only queues
	the pull that the cron also does, from this site's own admin with its own login. So a forged
	call can bring a pull forward and nothing else, and every caller gets the same answer."""
	try:
		if frappe.db.get_single_value(SETTINGS_DT, "connected") and not _too_many_nudges():
			queue.enqueue_once(_NUDGED, "jarvis.whatsapp.sync.pull_now", queue="short")
	except Exception:
		# The cron pulls anyway.
		frappe.logger("jarvis.whatsapp").warning("whatsapp nudge not queued", exc_info=True)
	return {"ok": True}


def pull_now() -> None:
	"""The nudge's job."""
	# nosemgrep: frappe-setuser -- queued by a guest call; it does the cron's work, as the cron's user
	frappe.set_user("Administrator")
	pull_if_connected(wait_s=NUDGE_WAIT_S, waited=_wait_is_over)


def _wait_is_over() -> None:
	queue.started(_NUDGED)
	# This job has written nothing yet. Without a new transaction it would still see the cursor
	# from before the wait, and take the page that the other pull has just stored.
	frappe.db.rollback()


def pull_if_connected(wait_s: int = 0, waited=None) -> None:
	"""Cron entry, every minute."""
	if not frappe.db.get_single_value(SETTINGS_DT, "connected"):
		if waited:
			waited()
		return
	pull(wait_s, waited)
	from jarvis.whatsapp.assistant import intake

	intake.queue_waiting()  # also what an earlier pull or a dead job left behind


def pull(wait_s: int = 0, waited=None) -> int:
	"""Fetch, apply and ack pending events. Returns how many events were applied. A pull that is
	already running may have read before the newest event: ``wait_s`` waits for it, then looks.

	``waited`` runs when that wait is over, before the first read. A nudge gives its mark back
	there: earlier, each new nudge would queue one more job that also waits."""
	applied = 0
	try:
		with redis_lock(_lock_name(), timeout_s=120, blocking_timeout_s=wait_s) as got:
			if waited:
				waited()
			if not got:
				return 0  # another worker is already pulling
			for _ in range(MAX_PAGES):
				page = client.pull_events(_cursor())
				applied += _apply_page(page)
				if not page.get("has_more"):
					break
		_note(error="")
	except Exception as exc:
		# A page half applied must not be committed by _note without its cursor. Its events
		# come again on the next pull.
		frappe.db.rollback()
		_note(error=f"{type(exc).__name__}: {exc}"[:300])
	return applied


def refresh_status() -> dict:
	"""Ask admin for the numbers' status and remember whether any is Active."""
	data = client.get_status()
	active = next((a for a in data.get("accounts") or [] if a.get("status") == "Active"), None)
	if active:
		install.ensure_opt_in_field()
	changes = {"connected": 1 if active else 0, "status_checked_at": now_datetime()}
	if active:
		changes["connect_pending_since"] = None
		# People send their code to this number, and most of them may not ask admin for it.
		changes["business_number"] = active.get("display_phone_number") or ""
		old = frappe.db.get_singles_dict(SETTINGS_DT)
		# Admin drops the list with a customer's last number. After a quick reconnect `connected`
		# was never seen off, so a pending connect counts as a new connection too.
		if old.senders_pushed_hash and (old.connect_pending_since or not cint(old.connected)):
			changes["senders_pushed_hash"] = senders.UNKNOWN
	frappe.db.set_single_value(SETTINGS_DT, changes)
	if active:
		_follow_templates(active.get("phone_number_id") or "")
	return data


def _follow_templates(number_id: str) -> None:
	"""Templates belong to the WhatsApp account of the number. After another number is connected,
	the old list would offer templates that WhatsApp refuses, so fetch the new one."""
	had = frappe.db.get_single_value(SETTINGS_DT, "templates_number_id")
	if not number_id or number_id == had:
		return
	try:
		refresh_templates()
	except JarvisError as exc:
		if had:  # a list that was never tied to a number may still be the right one
			frappe.db.set_value(TEMPLATE_DT, {"status": "APPROVED"}, "status", NOT_CHECKED)
		# The status cron looks again on its next run, not in an hour.
		frappe.db.set_single_value(SETTINGS_DT, "status_checked_at", None)
		frappe.logger("jarvis.whatsapp").warning(f"whatsapp templates not fetched: {type(exc).__name__}")
		return
	frappe.db.set_single_value(SETTINGS_DT, "templates_number_id", number_id)


def refresh_status_if_due() -> None:
	"""Cron entry, every 5 minutes. Keeps `connected` true to admin when nobody opens the pane:
	a number that turns Active after the pane closed, or one Meta disconnected.

	Asks admin only while a connect is pending (every run, for PENDING_FOR_H), or while connected
	(every STATUS_EVERY_MIN). A site that never started a connect makes no call.
	"""
	row = frappe.db.get_singles_dict(SETTINGS_DT)
	now = now_datetime()
	pending = row.connect_pending_since and get_datetime(row.connect_pending_since) > add_to_date(
		now, hours=-PENDING_FOR_H
	)
	checked = row.status_checked_at and get_datetime(row.status_checked_at) > add_to_date(
		now, minutes=-STATUS_EVERY_MIN
	)
	if not pending and row.connect_pending_since:
		frappe.db.set_single_value(SETTINGS_DT, "connect_pending_since", None)  # gave up waiting
	if not (pending or (cint(row.connected) and not checked)):
		return
	try:
		refresh_status()
	except JarvisError as exc:
		# Admin is down or refused: try again on the next run.
		frappe.db.set_single_value(SETTINGS_DT, "last_error", f"{type(exc).__name__}: {exc}"[:300])


def refresh_templates() -> int:
	"""Replace the template cache with admin's current list."""
	return _store_templates(_listed_templates())


def _listed_templates() -> list[dict]:
	return client.list_templates().get("templates") or []


def _store_templates(rows: list[dict]) -> int:
	keep = set()
	for row in rows:
		key = f"{row['name']}:{row['language']}"
		keep.add(key)
		_upsert_template(key, row)
	# The whole cache is replaced, whoever asked: permissions do not apply to it.
	for name in frappe.get_all(TEMPLATE_DT, pluck="name"):
		if name not in keep:
			frappe.delete_doc(TEMPLATE_DT, name, force=True, ignore_permissions=True)
	return len(rows)


def apply_orphan(wamid: str) -> None:
	"""A status can arrive before the send call returns its wamid. Apply it once known."""
	item = frappe.cache().get_value(_orphan_key(wamid), expires=True)
	if item:
		_apply_status(item)


# -- applying ------------------------------------------------------------------------------


def _apply_page(page: dict) -> int:
	items = page.get("items") or []
	# Asked before a row is written: a slow answer must not keep the people's rows locked.
	listed = _list_for_unknown() if any(_is_unknown_template(item) for item in items) else None
	for item in items:
		_apply_or_skip(item)
	if listed is not None:
		_store_templates(listed)
	before, after = _cursor(), int(page.get("next_seq") or 0)
	if after <= before:
		return len(items)  # nothing new: no write and no ack, which an idle minute would repeat
	# The cursor and the page's changes must be saved before admin is told to drop the events.
	with committed():
		frappe.db.set_single_value(SETTINGS_DT, "cursor", after)
	_tell_missed(items)
	client.ack_events(after)
	return len(items)


def _tell_missed(items: list) -> None:
	from jarvis.whatsapp.assistant import notices

	notices.missed(items)


def _is_unknown_template(item) -> bool:
	if not isinstance(item, dict) or item.get("kind") not in _TEMPLATE_KINDS:
		return False
	name, language = item.get("name"), item.get("language")
	return bool(name and language) and not frappe.db.exists(TEMPLATE_DT, f"{name}:{language}")


def _list_for_unknown() -> list[dict] | None:
	"""A template made in Meta's own tools: fetch its full definition.

	If admin refuses (no number after a disconnect, a token Meta revoked, Meta down) those
	template events are skipped and the page still moves on. Otherwise one refusal would
	hold back every delivery status behind it. The next Refresh in the pane fetches them.
	"""
	try:
		return _listed_templates()
	except JarvisError:
		frappe.log_error(title="whatsapp sync: template refresh refused, events skipped")
		return None


def _apply_or_skip(item: dict) -> None:
	"""A malformed event is logged and skipped, or it would hold back every event after it
	on every pull. Nothing is written before its keys are read. Database errors still undo
	the whole page, because skipping those would lose good events."""
	try:
		_apply(item)
	except _MALFORMED:
		frappe.log_error(title="whatsapp sync: malformed event skipped")


def _apply(item: dict) -> None:
	kind = item.get("kind")
	if kind == "status":
		_apply_status(item)
	elif kind in _TEMPLATE_KINDS:
		_apply_template(item)
	elif kind == "message":
		_apply_message(item)


def _apply_message(item: dict) -> None:
	"""One message that cannot be stored must not hold back the page. The log gets no
	traceback, because Frappe adds local variables to it: the text or a code."""
	frappe.db.savepoint(_MESSAGE_SAVEPOINT)
	try:
		inbound.record(item)
	except (*_MALFORMED, frappe.ValidationError, frappe.db.DataError) as exc:
		frappe.db.rollback(save_point=_MESSAGE_SAVEPOINT)
		frappe.log_error(
			title="whatsapp sync: message skipped", message=f"{type(exc).__name__}, event {item.get('seq')}"
		)


def _apply_status(item: dict) -> None:
	name = frappe.db.get_value(MESSAGE_DT, {"wamid": item["wamid"]})
	if not name:
		frappe.cache().set_value(_orphan_key(item["wamid"]), item, expires_in_sec=_ORPHAN_TTL_S)
		return
	current = frappe.db.get_value(MESSAGE_DT, name, "status")
	status = str(item["status"]).capitalize()
	if status != "Failed" and _RANK.get(status, -1) <= _RANK.get(current, 0):
		return  # statuses arrive out of order and never move backwards
	changes = {"status": status, "status_at": local_time(item.get("timestamp"))}
	if status == "Failed":
		changes.update(error_code=item.get("error_code") or "", error_message=item.get("error_message") or "")
	frappe.db.set_value(MESSAGE_DT, name, changes)
	if status == "Failed" and current != "Failed":
		from jarvis.whatsapp.assistant import reply

		reply.report_later(name)


def _apply_template(item: dict) -> None:
	"""One this site has not seen yet comes with the full list (``_list_for_unknown``)."""
	key = f"{item['name']}:{item['language']}"
	if not frappe.db.exists(TEMPLATE_DT, key):
		return
	field, value = (
		("status", item["value"]) if item["kind"] == "template_status" else ("category", item["value"])
	)
	changes = {field: value}
	if item.get("reason") and item["reason"] != "NONE":
		changes["reason"] = item["reason"]
	frappe.db.set_value(TEMPLATE_DT, key, changes)


def _upsert_template(key: str, row: dict) -> None:
	values = {
		"template_key": key,
		"template_name": row["name"],
		"language": row["language"],
		"category": row.get("category") or "",
		"status": row.get("status") or "",
		"reason": _reason(row.get("rejected_reason")),
		"components": json.dumps(row.get("components") or []),
	}
	if not frappe.db.exists(TEMPLATE_DT, key):
		frappe.get_doc({"doctype": TEMPLATE_DT, **values, **_guessed(row)}).insert(ignore_permissions=True)
		return
	values.update(_mapping_update(key, row))
	frappe.db.set_value(TEMPLATE_DT, key, values)


def _mapping_update(key: str, row: dict) -> dict:
	"""A saved mapping survives every sync. A template never mapped (NULL fills) gets the
	guess. One whose text no longer has the same number of {{n}} gets new fills, and keeps
	the purpose the user chose."""
	use_for, stored = frappe.db.get_value(TEMPLATE_DT, key, ["use_for", "fills"])
	if stored is None:
		return _guessed(row)
	if mapping.is_ready(mapping.stored_fills(stored), row.get("components") or []):
		return {}
	return {"fills": _guessed(row, use_for or "")["fills"]}


def _guessed(row: dict, use_for: str | None = None) -> dict:
	guess = mapping.guess(row["name"], row.get("components") or [], use_for)
	return {"use_for": guess["use_for"], "fills": json.dumps(guess["fills"])}


# -- small helpers -------------------------------------------------------------------------


def _reason(raw) -> str:
	return "" if not raw or raw == "NONE" else str(raw)[:300]


def _lock_name() -> str:
	return f"jarvis_whatsapp_pull:{frappe.local.site}"  # a lock key has no site of its own


def _too_many_nudges() -> bool:
	"""Anyone can call the nudge, so this bounds the jobs a flood can queue. Over it, or without
	Redis, the cron does the work."""
	key = frappe.cache().make_key(_NUDGES_KEY)
	pipe = frappe.cache().pipeline()
	pipe.incr(key)
	pipe.ttl(key)
	count, ttl = pipe.execute()
	if ttl < 0:
		frappe.cache().expire(key, 60)
	return int(count) > MAX_NUDGES_PER_MIN


def _cursor() -> int:
	return int(frappe.db.get_single_value(SETTINGS_DT, "cursor") or 0)


def _note(error: str) -> None:
	frappe.db.set_single_value(SETTINGS_DT, {"last_pull_at": now_datetime(), "last_error": error})


def _orphan_key(wamid: str) -> str:
	return f"jarvis:whatsapp:orphan:{wamid}"
