"""Web search and the page reader for user agents (step 1 of "search and read the web without
the browser").

An agent with its ``web_enabled`` switch on (on by default) gets the runtime's own page reader,
and its web search where the workspace has one, as two plain names on its allow list. Nothing
changes for a site until an operator turns on ``agents_web_enabled`` in its site config.

Search (step 2, owner decision 2026-12-01: our own machines, no paid key) is the Jarvis tool
``web_search`` (``jarvis__web_search`` in the agents plugin). It calls the host's search service
(a self-hosted SearXNG behind a bearer, fleet repo ``search/``) through
``web_search_client``; site config ``agents_web_search_url`` and ``agents_web_search_token`` say
where. Without both the agent has only the reader and its persona says so. The runtime's own
search is not used: managed Claude turns drop it under ``tools.fs.workspaceOnly``.

Every page read passes the plugin's web guard first, then ``check`` here (one signed call per
event); a search passes the same guard, then ``search`` here (the tool call itself): the person is resolved from the session key, the
agent's and the site's switches are read fresh, the per-agent daily limits are counted and one
``Jarvis Web Action`` row is written, allowed or refused. The plugin refuses on any failure.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

import frappe
from frappe.utils import add_days, add_to_date, cint, get_datetime, getdate, now_datetime

from jarvis.chat import user_agents

ACTION = "Jarvis Web Action"
FIELD = "web_enabled"
SITE_FLAG = "agents_web_enabled"
SEARCHES_CONF = "agents_web_searches_per_day"
READS_CONF = "agents_web_reads_per_day"
DEFAULT_SEARCHES = 60
DEFAULT_READS = 200
# The runtime's own names. Never prefixed, never picked, never stored in ``tools_json``.
# The runtime names on an agent's allow list. Search is a Jarvis tool (prefixed), the reader is
# the runtime's own ``web_fetch``. Never picked, never stored in ``tools_json``.
SEARCH_TOOL = "jarvis__web_search"
APP_SEARCH_TOOL = "web_search"
READ_TOOL = "web_fetch"
WEB_TOOLS = (SEARCH_TOOL, READ_TOOL)
SEARCH, READ = "search", "read"
KINDS = {SEARCH_TOOL: SEARCH, APP_SEARCH_TOOL: SEARCH, READ_TOOL: READ, SEARCH: SEARCH, READ: READ}
FRESH = ("day", "week", "month", "year")
DEFAULT_COUNT = 8
MAX_COUNT = 10
MAX_QUERY = 200
MAX_TARGET = 200
MAX_ACTIVITY = 200
_RULE_RE = re.compile(r"[a-z_]{1,32}")
_WHY_RE = re.compile(r"[a-z0-9_]{1,32}")

# Every refusal is one plain sentence the model repeats to the person.
NOT_TO_WEB = "I cannot send that to the web. Search with general words only."
WEB_OFF = "Web search is off for this agent. Its owner can switch it on in its settings."
WEB_SITE_OFF = "The web is not available on this site."
NO_SEARCH = "I can read a page when I have its address, but I cannot search the web here."
BAD_QUERY = "Give a search of 1 to 200 characters, in general words, with no word starting with !."
BAD_SITE = "Give one plain public web site name, like example.com, or leave the site out."
BAD_FRESH = "Use day, week, month or year for how recent, or leave it out."
NO_RESULTS = "No results. Try other or fewer words."
DATES_RULE = (
	"Dates: a result's date is when the page was published or updated, if the source said. "
	"For prices, rates, news or anything 'latest', search with a time range (fresh) and say the date "
	"of what you report. If a result has no date, say the date is not known; never call it latest or current."
)
SEARCH_LIMIT = "This agent has done all the web searches it may do today. Try again tomorrow."
READ_LIMIT = "This agent has read all the pages it may read today. Try again tomorrow."
NOT_THIS_AGENT = "This agent cannot use the web for this person now."
OWN_SITE = "I cannot read this workspace's own sites from the web."
# Amendments 29, slice 2 item 3: a guest in a registered Telegram group may search and read, on
# top of the agent's own daily limits, within a small budget per guest per day.
GUEST_SEARCHES_CONF, GUEST_SEARCHES = "agents_group_guest_searches_per_day", 10
GUEST_READS_CONF, GUEST_READS = "agents_group_guest_reads_per_day", 20
USE_SEARCH = "Use your web search for this, not a search site's page."
# General search engines' own pages (live 2026-12-02: a guest turn read google.com/search and
# duckduckgo html pages instead of using the search tool; they block automated reads). Refused for
# a read while the agent HAS the search tool; allowed when it has none. A small explicit list.
SEARCH_SITES = (
	"google",  # any google.<tld> or google.co.<cc>, matched by label below
	"bing.com",
	"duckduckgo.com",
	"search.yahoo.com",
	"search.brave.com",
	"yandex.com",
	"yandex.ru",
	"baidu.com",
	"startpage.com",
	"ecosia.org",
)
GUEST_SEARCH_LIMIT = "You have done all the web searches you may do here today. Try again tomorrow."
GUEST_READ_LIMIT = "You have read all the pages you may read here today. Try again tomorrow."

# Quick look: the plugin tells the site when the page reader could not read a page; the site audits
# it (so the cases can be counted) and answers which line the agent gets. Never page text.
UNREADABLE = "unreadable"
HINT_COMPUTER = "This page needs a real browser. Open your computer and read it there."
HINT_OFFER = "This page needs a real browser. Offer to switch on your computer (a card), then read it there."
HINT_NONE = "This page cannot be read here."
QUICK_LOOK_MINUTES = 5
QUICK_LOOK = "quick_look"
DUPLICATE_SECONDS = 30


# --------------------------------------------------------------------------- #
# switches
# --------------------------------------------------------------------------- #
def enabled() -> bool:
	"""The operator's switch (site config ``agents_web_enabled``, off by default), while user
	agents are on too. False on any read failure."""
	try:
		return user_agents.is_enabled() and bool(cint(frappe.conf.get(SITE_FLAG)))
	except Exception:
		return False


def search_source() -> str:
	"""``service`` when site config names the host's search service and its credential, else ""
	(no search: the reader only)."""
	from jarvis.agents import web_search_client

	return "service" if web_search_client.configured() else ""


def switch_on(row) -> bool:
	"""The agent's own switch. On by default: a row read without the field is on."""
	value = row.get(FIELD) if row is not None else None
	return True if value is None else bool(cint(value))


def search_for(row) -> bool:
	"""Whether this agent can search: the site has the search service. Any model can call it."""
	return bool(search_source())


def tools_for(row, tools: list[str] | None = None) -> list[str]:
	"""The runtime names this agent gets: ``web_fetch``, and ``jarvis__web_search`` when it can
	search.
	None while the site or the agent has the web off, or when the agent's other tools
	(``tools``, default ``effective_tools``) leave no room under ``MAX_TOOLS``."""
	if row is None or not cint(row.get("enabled", 1)) or not switch_on(row) or not enabled():
		return []
	names = [READ_TOOL] + ([SEARCH_TOOL] if search_for(row) else [])
	have = user_agents.effective_tools(row) if tools is None else tools
	if len(have) + len(names) > user_agents.MAX_TOOLS:
		return []
	return names


def mode_of(web_tools: list[str]) -> str:
	"""``search`` (search and read), ``read`` (the reader only) or "" (no web), for the persona."""
	have = set(web_tools or ())
	if SEARCH_TOOL in have:
		return SEARCH
	return READ if READ_TOOL in have else ""


def limits() -> dict[str, int]:
	"""Per agent per day: ``{search, read}``. Site config overrides the defaults; a value that
	is not a positive whole number keeps the default."""
	out = {}
	for kind, key, default in ((SEARCH, SEARCHES_CONF, DEFAULT_SEARCHES), (READ, READS_CONF, DEFAULT_READS)):
		try:
			value = cint(frappe.conf.get(key))
		except Exception:
			value = 0
		out[kind] = value if value > 0 else default
	return out


def on_site_switch_changed() -> None:
	"""Run after an operator changes ``agents_web_enabled`` or ``agents_web_search``: every
	enabled agent waits for a push again (its allow list and persona change)."""
	from jarvis.chat import user_agent_sync

	if not user_agents.is_enabled():
		return
	# System context: a site config change concerns every owner's agents.
	names = frappe.get_all(user_agents.DOCTYPE, filters={"enabled": 1}, pluck="name")
	if not names:
		return
	user_agent_sync._set(names, "Pending", "")
	user_agent_sync.request_sync()


# --------------------------------------------------------------------------- #
# the check (one signed call per event from the plugin's web guard)
# --------------------------------------------------------------------------- #
def check(
	session_key: str, kind: str, target: str, rule: str | None = None, unreadable: str | None = None
) -> dict:
	"""``{allowed, message}`` for one search or page read of a user agent, and one audit row.

	``rule`` is set when the plugin's guard already refused (the row records why; nothing is
	counted). Otherwise the agent, the person, both switches, search availability, the
	workspace's own hosts and the daily limit are checked here. ``unreadable`` is set when the
	page reader already ran and could not read the page: see ``report_unreadable``. Raises only on
	a session that is not a user agent's or does not resolve to a person (the caller answers 403)."""
	kind = KINDS.get(str(kind or "").strip().lower(), "")
	if not kind:
		frappe.throw("unknown web kind", frappe.ValidationError)
	from jarvis.agents import telegram_groups

	guest = telegram_groups.guest_context(session_key)
	if guest is not None:
		row, person = guest.row, guest.owner
		if unreadable:
			# A guest gets the plain end, never the owner's computer.
			return {"allowed": True, "message": HINT_NONE}
	else:
		row, person = _agent_and_person(session_key)
	if unreadable:
		return report_unreadable(row, person, kind, target, unreadable)
	clean = clean_target(kind, target)
	reason = _rule(rule) or _refusal(row, person, kind, target, guest=guest)
	_audit(row.name, person, kind, clean, reason, guest=guest)
	return {"allowed": not reason, "message": message_for(reason, kind) if reason else ""}


# --------------------------------------------------------------------------- #
# quick look: a page the reader could not read
# --------------------------------------------------------------------------- #
def report_unreadable(row, person: str, kind: str, target, why) -> dict:
	"""One audit row for a page the runtime's reader could not read, and the line for the
	agent: ``{allowed: True, message}``. The read itself was already audited (and counted
	against the daily limit) when it started, so this row is a second one of kind ``read``
	with reason ``unreadable``: the limit, the totals and the person's activity list leave it out.
	Raises a ValidationError for anything but a read and a short plain ``why``."""
	why = str(why or "").strip().lower()
	if kind != READ or not _WHY_RE.fullmatch(why):
		frappe.throw("unknown unreadable reason", frappe.ValidationError)
	clean = clean_target(READ, target)
	detail = f"{UNREADABLE}: {why}"
	# The plugin reports from two hooks on a runtime that runs both: the same case within seconds is
	# one row. system context: the server's own audit rows of the person's agent.
	same = {"agent": row.name, "person": person, "reason": UNREADABLE, "target": clean, "detail": detail}
	recent = add_to_date(now_datetime(), seconds=-DUPLICATE_SECONDS)
	if not frappe.db.exists(ACTION, {**same, "creation": [">=", recent]}):
		frappe.get_doc({"doctype": ACTION, "kind": READ, "allowed": 1, **same}).insert(
			ignore_permissions=True
		)
	return {"allowed": True, "message": hint_for(row)}


def hint_for(row) -> str:
	"""The one line an agent gets when the reader could not read a page: open its computer when
	it has one, offer to switch it on when it may change its own settings and the site has the
	computer, else the plain end."""
	from jarvis.agents import computer

	tools = set(user_agents.effective_tools(row))
	if set(user_agents.COMPUTER_TOOLS) <= tools:
		return HINT_COMPUTER
	if tools & set(user_agents.SETTINGS_TOOLS) and computer.available() and user_agents.computer_fits(row):
		return HINT_OFFER
	return HINT_NONE


def recent_unreadable(agent: str, person: str, host: str = "") -> bool:
	"""True when this person's agent could not read a page in the last ``QUICK_LOOK_MINUTES``
	(of ``host`` when given, a leading ``www.`` ignored): a computer page that follows is a
	"quick look"."""
	return _recent(agent, person, host, {"reason": UNREADABLE})


def recent_read(agent: str, person: str, host: str) -> bool:
	"""True when this person's agent read a page of ``host`` (allowed) in the last
	``QUICK_LOOK_MINUTES``. Needs no result text: where no hook reports the reader's result, a
	computer page of the same host right after a read is still counted as a quick look."""
	return _recent(agent, person, host, {"allowed": 1, "reason": ["!=", UNREADABLE]})


def _recent(agent: str, person: str, host: str, extra: dict) -> bool:
	since = add_to_date(now_datetime(), minutes=-QUICK_LOOK_MINUTES)
	# system context: the server's own audit rows of the person's agent.
	rows = frappe.get_all(
		ACTION,
		filters={"agent": agent, "person": person, "kind": READ, "creation": [">=", since], **extra},
		pluck="target",
		limit_page_length=50,
	)
	if not host:
		return bool(rows)
	want = _bare(host)
	return any(_bare(str(t).split("/", 1)[0]) == want for t in rows)


def _bare(host: str) -> str:
	host = str(host or "").strip().lower()
	return host[4:] if host.startswith("www.") else host


def _agent_and_person(session_key: str):
	from jarvis.chat.collaboration import legacy_session_user

	key = session_key if isinstance(session_key, str) else ""
	match = user_agents.SESSION_RE.match(key) if key == key.lower() else None
	if not match:
		frappe.throw("not a user agent session", frappe.PermissionError)
	person = legacy_session_user(key)
	row = frappe.db.get_value(
		user_agents.DOCTYPE,
		{"agent_id": match.group(1)},
		"*",
		as_dict=True,
	)
	if not person or not row:
		frappe.throw("unknown session", frappe.PermissionError)
	return row, person


def _rule(rule) -> str:
	value = str(rule or "").strip().lower()
	if not value:
		return ""
	return "guard_" + value if _RULE_RE.fullmatch(value) else "guard"


def _refusal(row, person: str, kind: str, target, guest=None) -> str:
	from jarvis.agents import access

	if not enabled():
		return "site_off"
	if not access.row_allows(row, person):
		return "not_this_agent"
	if not switch_on(row):
		return "agent_off"
	if kind == SEARCH and not search_for(row):
		return "no_search"
	if kind == READ and (problem := _address_problem(target)):
		return problem
	if kind == READ and is_search_site(target) and search_for(row) and SEARCH_TOOL in tools_for(row):
		return "use_search"
	used = _used_today(row.name, kind)
	if used >= limits()[kind]:
		return "limit"
	if guest is not None and _guest_used_today(row.name, guest.sender, kind) >= _guest_limit(kind):
		return "guest_limit"
	return ""


def _guest_limit(kind: str) -> int:
	from jarvis.agents.telegram_groups import conf_limit

	if kind == SEARCH:
		return conf_limit(GUEST_SEARCHES_CONF, GUEST_SEARCHES)
	return conf_limit(GUEST_READS_CONF, GUEST_READS)


def _guest_used_today(agent: str, sender: str, kind: str) -> int:
	"""Allowed calls of ``kind`` by this guest on this agent since midnight (server time)."""
	start = get_datetime(getdate())
	filters = {
		"agent": agent,
		"guest_sender_id": sender,
		"kind": kind,
		"allowed": 1,
		"creation": [">=", start],
	}
	return frappe.db.count(ACTION, {**filters, "reason": ["!=", UNREADABLE]})


def is_search_site(target) -> bool:
	"""True for a page of a general search engine (``SEARCH_SITES``): any ``google.<tld>`` or
	``google.co.<cc>`` host (``www.`` and other subdomains too), and the others with their
	subdomains (``html.duckduckgo.com``, ``lite.duckduckgo.com``)."""
	try:
		host = (urlsplit(str(target or "")).hostname or "").lower().rstrip(".")
	except ValueError:
		return False
	if not host:
		return False
	labels = host.split(".")
	# google.com, www.google.co.in, news.google.de: a "google" label followed only by a TLD part.
	if "google" in labels:
		tail = labels[labels.index("google") + 1 :]
		if 1 <= len(tail) <= 2 and all(len(t) <= 3 for t in tail):
			return True
	return any(host == site or host.endswith("." + site) for site in SEARCH_SITES if site != "google")


_MESSAGES = {
	"site_off": WEB_SITE_OFF,
	"not_this_agent": NOT_THIS_AGENT,
	"agent_off": WEB_OFF,
	"no_search": NO_SEARCH,
	"own_site": OWN_SITE,
	"use_search": USE_SEARCH,
}


def message_for(reason: str, kind: str) -> str:
	if reason == "guest_limit":
		return GUEST_SEARCH_LIMIT if kind == SEARCH else GUEST_READ_LIMIT
	if reason == "limit":
		return SEARCH_LIMIT if kind == SEARCH else READ_LIMIT
	return _MESSAGES.get(reason, NOT_TO_WEB)


def _used_today(agent: str, kind: str) -> int:
	"""Allowed calls of ``kind`` by the agent since midnight (server time), every person."""
	start = get_datetime(getdate())
	# An unreadable-page row is a second row of a read that already counted.
	filters = {"agent": agent, "kind": kind, "allowed": 1, "creation": [">=", start]}
	return frappe.db.count(ACTION, {**filters, "reason": ["!=", UNREADABLE]})


def _audit(
	agent: str, person: str, kind: str, target: str, reason: str, detail: str = "", guest=None
) -> None:
	# system context: the audit row of the person's own agent call, written by the server.
	values = {
		"doctype": ACTION,
		"agent": agent,
		"person": person,
		"kind": kind,
		"target": target,
		"allowed": 0 if reason else 1,
		"reason": reason,
		"detail": detail[:500],
	}
	if guest is not None:
		# A guest in a Telegram group: the owner pays, the row says who asked and where.
		values.update(guest=1, guest_sender_id=guest.sender, guest_name=guest.name, group=guest.group)
	frappe.get_doc(values).insert(ignore_permissions=True)


# --------------------------------------------------------------------------- #
# the search tool (step 2)
# --------------------------------------------------------------------------- #
def search(query=None, count=None, site=None, fresh=None) -> dict:
	"""The ``web_search`` tool of a user agent: ``{done: True, query, results: [{title, url,
	snippet}]}``, or ``{done: False, message}`` in plain words. The person, both
	switches, the service and the daily limit are checked, the search service is asked and one
	audit row is written (the engines that answered and those that did not go into its ``detail``,
	never to the model). Raises a PermissionError outside a user agent's session or routine."""
	ctx = user_agents.agent_context()
	if not ctx or not ctx.agent:
		frappe.throw(NOT_THIS_AGENT, frappe.PermissionError)
	row = frappe.db.get_value(user_agents.DOCTYPE, ctx.agent, "*", as_dict=True)
	return _search(row, frappe.session.user, query, count, site, fresh)


def guest_search(guest, args) -> dict:
	"""The search tool for a guest in a registered Telegram group (``call_tool``'s guest path):
	the same checks, service and audit as ``search``, with the agent's owner as the person, the
	guest's own daily budget on top, and the guest on the audit row. Never an ERP read."""
	args = args if isinstance(args, dict) else {}
	if not search_for(guest.row) or SEARCH_TOOL not in tools_for(guest.row):
		_audit(
			guest.row.name,
			guest.owner,
			SEARCH,
			clean_target(SEARCH, args.get("query")),
			"no_search",
			guest=guest,
		)
		return _failed(NO_SEARCH)
	return _search(
		guest.row,
		guest.owner,
		args.get("query"),
		args.get("count"),
		args.get("site"),
		args.get("fresh"),
		guest=guest,
	)


def _search(row, person: str, query, count, site, fresh, guest=None) -> dict:
	from jarvis.agents import web_search_client

	q = " ".join(str(query or "").split())
	if problem := _argument_problem(q, site, fresh):
		# Refused before the service, and recorded like every other refusal.
		_audit(row.name, person, SEARCH, clean_target(SEARCH, q), "bad_args", guest=guest)
		return _failed(problem)
	raw_site = str(site or "").strip().lower()
	host = public_host(raw_site) if raw_site else ""
	n = max(1, min(MAX_COUNT, cint(count) or DEFAULT_COUNT))
	target = clean_target(SEARCH, f"{q} site:{host}" if host else q)
	if reason := _refusal(row, person, SEARCH, q, guest=guest):
		_audit(row.name, person, SEARCH, target, reason, guest=guest)
		return _failed(message_for(reason, SEARCH))
	try:
		out = web_search_client.query(q, n, host or None, fresh or None)
	except web_search_client.SearchBusy:
		# The service's own ceiling: not a fault, so no "down" row and no alert.
		_audit(row.name, person, SEARCH, target, "service_busy", guest=guest)
		return _failed(web_search_client.BUSY)
	except web_search_client.SearchUnavailable:
		_audit(row.name, person, SEARCH, target, "service_down", guest=guest)
		check_search_health()
		return _failed(web_search_client.NOT_ANSWERING)
	down = out.get("unresponsive_engines") or []
	degraded = out.get("degraded") is True
	answered = sorted({r["engine"] for r in out["results"] if r.get("engine")})
	detail = f"results {len(out['results'])}"
	detail += DEGRADED_MARK if degraded else ""
	detail += f"; answered: {', '.join(answered)}" if answered else ""
	detail += f"; engines down: {', '.join(down)}" if down else ""
	_audit(row.name, person, SEARCH, target, "", detail, guest=guest)
	if degraded:
		check_search_health()
	if not out["results"]:
		return {"done": True, "query": q, "results": [], "message": NO_RESULTS}
	# The engine names are for the operator's audit row: the model gets the list without them.
	results = [{k: v for k, v in hit.items() if k != "engine"} for hit in out["results"]]
	answer = {"done": True, "query": q, "results": results}
	notes = [web_search_client.LIMITED] if degraded else []
	if attribution := out.get("attribution"):
		answer["attribution"] = attribution
		notes.append(
			f'Results {attribution[0].lower()}{attribution[1:]}. Show the words "{attribution}" under these results.'
		)
	answer["message"] = " ".join([*notes, DATES_RULE])
	return answer


# Search that stays degraded or down this long writes one Error Log row (at most one an hour).
DEGRADED_MARK = "; degraded"
ALERT_TITLE = "Web search degraded"
ALERT_AFTER_MINUTES = 30
ALERT_GAP_MINUTES = 60


def check_search_health() -> bool:
	"""Called after a degraded or failed search. True when it wrote the "Web search degraded"
	Error Log row: the searches have been degraded or down since more than ``ALERT_AFTER_MINUTES``
	(from the audit rows: every search since the last good one), and no such row was written in
	the last ``ALERT_GAP_MINUTES``. Never raises: a search must not fail on its own alarm. State
	is read from the audit and Error Log rows, not the cache (the watchdog's clear_cache wipes
	cache keys every few minutes)."""
	try:
		now = now_datetime()
		# system context: the server's own audit rows.
		good = frappe.get_all(
			ACTION,
			filters={
				"kind": SEARCH,
				"allowed": 1,
				"creation": [">=", add_days(now, -2)],
				"detail": ["not like", f"%{DEGRADED_MARK}%"],
			},
			fields=["creation"],
			order_by="creation desc",
			limit_page_length=1,
		)
		since = good[0].creation if good else add_days(now, -2)
		bad = frappe.get_all(
			ACTION,
			or_filters=[
				{"reason": "service_down"},
				{"allowed": 1, "detail": ["like", f"%{DEGRADED_MARK}%"]},
			],
			filters={"kind": SEARCH, "creation": [">", since]},
			fields=["creation"],
			order_by="creation asc",
			limit_page_length=1,
		)
		if not bad or get_datetime(bad[0].creation) > add_to_date(now, minutes=-ALERT_AFTER_MINUTES):
			return False
		if frappe.db.exists(
			"Error Log",
			{"method": ALERT_TITLE, "creation": [">", add_to_date(now, minutes=-ALERT_GAP_MINUTES)]},
		):
			return False
		frappe.log_error(
			title=ALERT_TITLE,
			message=(
				f"Web searches have been degraded or down since {bad[0].creation}. Read the search "
				"service's /v1/health for which engines are blocked and web_stats for the counts "
				"(operator note: docs/search-service.md in the fleet repo)."
			),
		)
		return True
	except Exception:
		return False


def _argument_problem(q: str, site, fresh) -> str:
	"""The plain sentence for a search the tool cannot send, or "". A word that starts with ``!``
	is a search engine command (an engine choice, or a jump to an outside site): refused."""
	if not q or len(q) > MAX_QUERY or re.search(r"(^|\s)!", q):
		return BAD_QUERY
	if site not in (None, ""):
		raw = str(site).strip().lower()
		if re.search(r"[/:@\s]", raw) or not public_host(raw):
			return BAD_SITE
	if fresh not in (None, "") and fresh not in FRESH:
		return BAD_FRESH
	return ""


def _failed(message: str) -> dict:
	return {"done": False, "message": message}


def search_refusal(row) -> str | None:
	"""Why this agent may not call the search tool now, or None (``tool_refusal``)."""
	if not enabled():
		return WEB_SITE_OFF
	if not switch_on(row):
		return WEB_OFF
	if not search_for(row):
		return NO_SEARCH
	if SEARCH_TOOL not in tools_for(row):
		return user_agents.NOT_SET_UP
	return None


# --------------------------------------------------------------------------- #
# what is stored, and the workspace's own hosts
# --------------------------------------------------------------------------- #
# A long run without a separator (a token, a key): hidden. ``/`` and ``.`` split it, so a path stays.
_OPAQUE_RE = re.compile(r"[A-Za-z0-9_\-+=%]{24,}")


def clean_target(kind: str, target) -> str:
	"""What the audit keeps: for a read the host and path (never the query string or a user
	name), for a search the words. Long opaque strings are hidden. At most 200 characters."""
	text = str(target or "").strip()
	if kind == READ:
		try:
			parts = urlsplit(text)
			host = (parts.hostname or "").lower()
			text = f"{host}{parts.path}" if host else ""
		except ValueError:
			text = ""
	text = _OPAQUE_RE.sub("[hidden]", " ".join(text.split()))
	return text[:MAX_TARGET]


def own_hosts() -> set[str]:
	"""The host names of this workspace: the site, its public address and the control plane."""
	hosts = {str(getattr(frappe.local, "site", "") or "").lower()}
	for url in (_safe(frappe.utils.get_url), _safe(_admin_url)):
		try:
			hosts.add((urlsplit(url or "").hostname or "").lower())
		except ValueError:
			pass
	host_name = frappe.conf.get("host_name") if hasattr(frappe, "conf") else None
	if host_name:
		hosts.add((urlsplit(str(host_name)).hostname or str(host_name)).lower())
	hosts.discard("")
	return hosts


def _admin_url() -> str:
	from jarvis import admin_client

	return admin_client._admin_url(frappe.get_cached_doc(user_agents.SETTINGS))


def _safe(fn) -> str:
	try:
		return fn() or ""
	except Exception:
		return ""


# Names that never reach a public website (the same list as the plugin's web guard).
RESERVED_SUFFIXES = ("localhost", "local", "internal", "home.arpa")
_NUMERIC_LABEL_RE = re.compile(r"(0x[0-9a-f]*|[0-9]+)")


def _address_problem(target) -> str:
	"""``bad_address`` for an address that is not a plain public host name, ``own_site`` for
	this workspace's own hosts, else "". Defence in depth and the audit's reason: the runtime's
	fetcher is the enforcement point (it blocks private, loopback, link-local and metadata
	addresses, pins DNS and re-checks redirects). The plugin's guard applies the same rules first
	(shared vectors: ``tests/web_host_vectors.json``)."""
	text = str(target or "")
	try:
		parts = urlsplit(text)
	except ValueError:
		return "bad_address"
	if parts.scheme not in ("http", "https") or "\\" in text or "@" in parts.netloc:
		return "bad_address"
	host = public_host(parts.hostname or "", bracketed=parts.netloc.startswith("["))
	if not host:
		return "bad_address"
	return "own_site" if any(host == h or host.endswith("." + h) for h in own_hosts()) else ""


def public_host(raw: str, *, bracketed: bool = False) -> str:
	"""The host as a fetcher sees it (lower case, one trailing dot gone, IDNA), or "" when it
	is not a plain public host name: an IPv6 address, anything ``inet_aton`` reads as IPv4
	(``2130706433``, ``0x7f.1``, ``127.1``), all-number or hex labels only, a single label
	(``localhost``, ``intranet``), or a reserved suffix (``.local``, ``.internal``, ...)."""
	import socket

	host = str(raw or "").strip().lower()
	if bracketed or ":" in host or not host:
		return ""
	if host.endswith("."):
		host = host[:-1]
	try:
		host = host.encode("idna").decode("ascii")
	except (UnicodeError, ValueError):
		return ""
	if not host or "." not in host:
		return ""
	try:
		socket.inet_aton(host)
		return ""
	except (OSError, ValueError):
		pass
	try:
		ipaddress.ip_address(host)
		return ""
	except ValueError:
		pass
	if all(_NUMERIC_LABEL_RE.fullmatch(label) for label in host.split(".")):
		return ""
	if any(host == s or host.endswith("." + s) for s in RESERVED_SUFFIXES):
		return ""
	return host


# --------------------------------------------------------------------------- #
# the person's own activity, for the agent's panel
# --------------------------------------------------------------------------- #
def activity(agent: str, person: str, limit=None) -> list[dict]:
	"""The person's own recent searches and page reads with an agent, newest first:
	``[{at, kind: search | read, target, allowed}]``."""
	n = max(1, min(MAX_ACTIVITY, cint(limit) or 50))
	# system context: the role row is System Manager only (server state); the filter is the
	# session's person, so only their own rows are read.
	rows = frappe.get_all(
		ACTION,
		filters={"agent": agent, "person": person, "reason": ["!=", UNREADABLE]},
		fields=["creation", "kind", "target", "allowed"],
		order_by="creation desc",
		limit_page_length=n,
	)
	return [
		{"at": str(r.creation), "kind": r.kind, "target": r.target or "", "allowed": bool(cint(r.allowed))}
		for r in rows
	]


# --------------------------------------------------------------------------- #
# the numbers (for operators): read with ``bench --site <site> execute jarvis.agents.web.web_stats``
# --------------------------------------------------------------------------- #
MAX_STATS_DAYS = 90
_ZERO_RESULTS = re.compile(r"results 0(;|$)")
_TOP_HOSTS = 10


def web_stats(days=7) -> dict:
	"""How the web is used, to decide about a render service or a paid search key. System
	context, no UI: ``bench --site <site> execute jarvis.agents.web.web_stats --kwargs '{"days": 7}'``.

	Per day and in total (the last ``days`` days, today included, at most 90): ``searches``
	(``total`` allowed, ``zero_results``, ``engines_down`` = answered with at least one engine
	down, ``degraded`` = answered while fewer than two engines were up, ``service_down``, ``busy`` =
	the service's global ceiling, ``refused``), ``reads`` (``total`` the reads that started,
	``unreadable`` the ones the page reader could not read, ``refused``), ``quick_looks``
	(``total`` computer pages opened within ``QUICK_LOOK_MINUTES`` of an unreadable read,
	``failed`` of those, ``no_box`` computer opens that failed after one: the pool was busy, out
	of reach or not allowed). The computer has no queue: a busy pool answers at once, so "had to
	wait" and "could not get a box" are the same count (``no_box``). Also the ``why`` of the
	unreadable reads and the ``hosts`` seen most."""
	days = max(1, min(MAX_STATS_DAYS, cint(days) or 7))
	first = getdate(add_days(getdate(), -(days - 1)))
	since = get_datetime(first)
	day_keys = [str(add_days(first, i)) for i in range(days)]
	per_day = {d: _empty_day() for d in day_keys}
	why: dict[str, int] = {}
	hosts: dict[str, int] = {}
	# system context: operator numbers over the server's own audit rows.
	web_rows = frappe.get_all(
		ACTION,
		filters={"creation": [">=", since]},
		fields=["creation", "kind", "allowed", "reason", "detail", "target", "agent", "person"],
		limit_page_length=0,
	)
	for r in web_rows:
		day = per_day.get(str(r.creation)[:10])
		if day is not None:
			_count_web_row(day, r, why, hosts)
	computer_rows = frappe.get_all(
		"Jarvis Computer Action",
		filters={"creation": [">=", since], "detail": ["like", f"{QUICK_LOOK}%"]},
		fields=["creation", "action", "ok", "detail", "agent", "person", "target"],
		limit_page_length=0,
	)
	for r in computer_rows:
		day = per_day.get(str(r.creation)[:10])
		if day is not None:
			_count_computer_row(day, r)
	_count_followed(per_day, web_rows, computer_rows)
	total = _empty_day()
	for day in per_day.values():
		for group, counts in day.items():
			for key, n in counts.items():
				total[group][key] += n
	top = sorted(hosts.items(), key=lambda kv: (-kv[1], kv[0]))[:_TOP_HOSTS]
	return {
		"days": days,
		"from": day_keys[0],
		"to": day_keys[-1],
		"total": total,
		"per_day": per_day,
		"unreadable_why": dict(sorted(why.items())),
		"unreadable_hosts": [{"host": h, "count": n} for h, n in top],
	}


def _empty_day() -> dict:
	return {
		"searches": {
			"total": 0,
			"zero_results": 0,
			"engines_down": 0,
			"degraded": 0,
			"service_down": 0,
			"busy": 0,
			"refused": 0,
		},
		"reads": {"total": 0, "unreadable": 0, "refused": 0, "followed_by_computer": 0},
		"quick_looks": {"total": 0, "confirmed": 0, "failed": 0, "no_box": 0},
	}


def _count_web_row(day: dict, r, why: dict, hosts: dict) -> None:
	detail = str(r.detail or "")
	if r.kind == SEARCH:
		counts = day["searches"]
		if not cint(r.allowed):
			counts["refused"] += 1
			counts["service_down"] += 1 if r.reason == "service_down" else 0
			counts["busy"] += 1 if r.reason == "service_busy" else 0
			return
		counts["total"] += 1
		counts["zero_results"] += 1 if _ZERO_RESULTS.match(detail) else 0
		counts["engines_down"] += 1 if "engines down:" in detail else 0
		counts["degraded"] += 1 if DEGRADED_MARK in detail else 0
	elif r.kind == READ:
		counts = day["reads"]
		if r.reason == UNREADABLE:
			counts["unreadable"] += 1
			reason = detail.partition(": ")[2] or "unknown"
			why[reason] = why.get(reason, 0) + 1
			host = _bare(str(r.target or "").split("/", 1)[0])
			if host:
				hosts[host] = hosts.get(host, 0) + 1
		elif cint(r.allowed):
			counts["total"] += 1
		else:
			counts["refused"] += 1


def _count_computer_row(day: dict, r) -> None:
	counts = day["quick_looks"]
	if r.action == "browse":
		counts["total"] += 1
		counts["confirmed"] += 1 if r.detail == QUICK_LOOK else 0
		counts["failed"] += 0 if cint(r.ok) else 1
	elif r.action == "open" and not cint(r.ok):
		counts["no_box"] += 1


def _count_followed(per_day: dict, web_rows, computer_rows) -> None:
	"""``reads.followed_by_computer``: reads (not the second, unreadable row) of a host that the
	same person's same agent opened on its computer within ``QUICK_LOOK_MINUTES`` after. Needs no
	result text, so it counts where no hook reports the reader's result."""
	window = QUICK_LOOK_MINUTES * 60
	looks: dict[tuple, list] = {}
	for c in computer_rows:
		if c.action == "browse":
			looks.setdefault((c.agent, c.person, _bare(str(c.target or ""))), []).append(
				get_datetime(c.creation)
			)
	for r in web_rows:
		if r.kind != READ or r.reason == UNREADABLE or not cint(r.allowed):
			continue
		day = per_day.get(str(r.creation)[:10])
		if day is None:
			continue
		key = (r.agent, r.person, _bare(str(r.target or "").split("/", 1)[0]))
		started = get_datetime(r.creation)
		if any(0 <= (t - started).total_seconds() <= window for t in looks.get(key, ())):
			day["reads"]["followed_by_computer"] += 1
