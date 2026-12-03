"""The site's client of the host's web search service (step 2 of the web).

The service (fleet repo, ``search/`` and ``jarvis_fleet_agent.search_service``) is a thin
authenticated front over a self-hosted SearXNG. Site config holds its address and bearer:
``agents_web_search_url`` and ``agents_web_search_token`` (edited in ``site_config.json`` by hand,
never with ``bench set-config``, which would echo the token into the shell history).

``query`` asks once with a 10 s timeout (the front may spend 8 s on SearXNG plus the paid
fallback) and once more on a network error, a 5xx or an unreadable answer; a refusal (4xx) and a
timeout are not retried (the front is still working, and a retry would repeat a paid call). What comes back is cleaned here: tracking
parameters stripped, the same page once, titles and snippets capped, and every result whose
address fails the page reader's own host rules (``web.public_host`` and the workspace's own
hosts) dropped. ``unresponsive_engines`` is for the operator's audit row, never for the model.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import frappe
import requests

URL_CONF = "agents_web_search_url"
TOKEN_CONF = "agents_web_search_token"
TIMEOUT_S = 10
MAX_TITLE = 150
MAX_SNIPPET = 300
MAX_RESULTS = 10
NOT_ANSWERING = "Search is not answering. Try again or open the site directly."
BUSY = "Search is busy. Try again in a moment."
LIMITED = "Search is limited right now, so these results may be fewer or less complete."
SOURCES = frozenset({"searxng", "brave", "tavily"})
MAX_ATTRIBUTION = 40
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
# Query parameters that only follow the click (never part of the page).
_TRACKING = frozenset(
	{
		"gclid",
		"fbclid",
		"msclkid",
		"dclid",
		"yclid",
		"igshid",
		"mc_eid",
		"mc_cid",
		"_hsenc",
		"_hsmi",
		"ref_src",
	}
)
_RETRY_STATUSES = frozenset({0, 500, 502, 503, 504})


LANG_RE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?\Z")


def site_language() -> str:
	"""The site's language and region for the search (``en-IN``): System Settings' language and
	its country's code. Without them a search is answered from the search server's own country
	(a French host gave French shops for a search in Tirupur). ``en`` when unreadable."""
	try:
		lang = str(frappe.db.get_single_value("System Settings", "language") or "en").strip()[:2].lower()
		country = frappe.db.get_single_value("System Settings", "country")
		code = frappe.db.get_value("Country", country, "code") if country else None
	except Exception:
		return "en"
	if not LANG_RE.fullmatch(lang):
		lang = "en"
	hint = f"{lang}-{str(code).strip().upper()}" if code else lang
	return hint if LANG_RE.fullmatch(hint) else lang


class SearchUnavailable(Exception):
	"""The service did not answer usefully. The tool says ``NOT_ANSWERING``."""


class SearchBusy(SearchUnavailable):
	"""The service's global ceiling is reached (``search_busy``). The tool says ``BUSY``: not a
	fault, so it is not counted as the service being down."""


def settings() -> tuple[str, str]:
	"""``(url, token)`` from site config, ``("", "")`` when either is missing."""
	try:
		url = str(frappe.conf.get(URL_CONF) or "").strip().rstrip("/")
		token = str(frappe.conf.get(TOKEN_CONF) or "").strip()
	except Exception:
		return "", ""
	return (url, token) if url and token else ("", "")


def configured() -> bool:
	return bool(settings()[0])


def _transport(url: str, body: dict, headers: dict, timeout: float) -> tuple[int, object]:
	"""One POST: ``(status, parsed JSON or None)``. Tests replace this function."""
	resp = requests.post(url, json=body, headers=headers, timeout=timeout, allow_redirects=False)
	try:
		return resp.status_code, resp.json()
	except ValueError:
		return resp.status_code, None


def query(q: str, count: int = 8, site: str | None = None, fresh: str | None = None) -> dict:
	"""``{results: [{title, url, snippet, engine, date?}], unresponsive_engines: [name], degraded: bool}``
	(``degraded``: fewer than two engines answered; false from a service that does not say), plus
	``source`` (``searxng``, ``tavily`` or ``brave``) and ``attribution`` (up to 40 characters, a paid source's
	credit line) when the service sends a valid one.
	Raises ``SearchUnavailable``, or ``SearchBusy`` when the service's global ceiling is reached."""
	url, token = settings()
	if not url:
		raise SearchUnavailable("not configured")
	body = {"query": q, "count": count, "site": site, "fresh": fresh, "language": site_language()}
	headers = {
		"Authorization": f"Bearer {token}",
		"X-Jarvis-Site": str(getattr(frappe.local, "site", "") or ""),
		"Content-Type": "application/json",
	}
	answer = None
	for _attempt in range(2):
		try:
			status, data = _transport(f"{url}/v1/search", body, headers, TIMEOUT_S)
		except (TimeoutError, requests.exceptions.ReadTimeout):
			break
		except Exception:
			status, data = 0, None
		if status == 200 and isinstance(data, dict) and isinstance(data.get("results"), list):
			answer = data
			break
		if status == 429 and isinstance(data, dict) and data.get("error") == "search_busy":
			raise SearchBusy("busy")
		if status not in _RETRY_STATUSES and status != 200:
			break
	if answer is None:
		raise SearchUnavailable("no usable answer")
	down = [str(e)[:40] for e in answer.get("unresponsive_engines") or [] if isinstance(e, str)]
	out = {
		"results": clean(answer["results"], count),
		"unresponsive_engines": down[:20],
		"degraded": answer.get("degraded") is True,
	}
	return {**out, **_provenance(answer)}


def _provenance(answer: dict) -> dict:
	"""``source`` and ``attribution`` from the service when valid, else left out."""
	out = {}
	if answer.get("source") in SOURCES:
		out["source"] = answer["source"]
	attribution = answer.get("attribution")
	if isinstance(attribution, str) and 0 < len(attribution.strip()) <= MAX_ATTRIBUTION:
		out["attribution"] = " ".join(attribution.split())
	return out


def clean(items: list, count: int) -> list[dict]:
	from jarvis.agents import web

	own = web.own_hosts()
	seen: set[str] = set()
	out: list[dict] = []
	for item in items:
		if not isinstance(item, dict) or not isinstance(item.get("url"), str):
			continue
		link = strip_tracking(item["url"].strip())
		if web._address_problem(link) or not link:
			continue
		host = (urlsplit(link).hostname or "").lower().rstrip(".")
		if any(host == h or host.endswith("." + h) for h in own):
			continue
		key = link.rstrip("/").lower()
		if key in seen:
			continue
		seen.add(key)
		entry = {
			"title": _text(item.get("title"), MAX_TITLE),
			"url": link,
			"snippet": _text(item.get("snippet"), MAX_SNIPPET),
			"engine": _text(item.get("engine"), 40),
		}
		# The service's own day (YYYY-MM-DD, UTC); anything else is dropped, never guessed.
		if isinstance(item.get("date"), str) and DATE_RE.match(item["date"]):
			entry["date"] = item["date"]
		out.append(entry)
		if len(out) >= min(count, MAX_RESULTS):
			break
	return out


def strip_tracking(link: str) -> str:
	"""The address without ``utm_*`` and the click-id parameters, and without the fragment."""
	try:
		parts = urlsplit(link)
	except ValueError:
		return ""
	kept = [
		(k, v)
		for k, v in parse_qsl(parts.query, keep_blank_values=True)
		if not k.lower().startswith("utm_") and k.lower() not in _TRACKING
	]
	return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), ""))


def _text(value, limit: int) -> str:
	return " ".join(str(value or "").split())[:limit]
