"""Aggregated usage analytics dashboard read model.

Computes per-turn token, cache, cost-estimate, provider, model, agent-profile,
daily, and skill breakdowns for ``Settings -> Usage``.

Permissions:
- Ordinary members (``require_jarvis_access``) only ever read their OWN turns
  and conversations (``scope="me"``).
- Admins / System Managers (``has_jarvis_admin_access``) may additionally pass
  ``scope="workspace"`` to view tenant-wide usage across all users.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import frappe

from jarvis.chat import pricing, usage
from jarvis.permissions import has_jarvis_admin_access

PERIOD_DAYS: dict[str, int] = {
	"7d": 7,
	"30d": 30,
	"90d": 90,
	"1y": 365,
}

# Canonical provider keys aligned with the frontend ProviderLogo and series palette.
_PROVIDER_ALIASES: dict[str, str] = {
	"anthropic": "anthropic",
	"claude": "anthropic",
	"openai": "openai",
	"codex": "openai",
	"google": "google",
	"gemini": "google",
	"antigravity": "google",
	"xai": "xai",
	"grok": "xai",
	"deepseek": "deepseek",
	"moonshot": "moonshot",
	"kimi": "moonshot",
	"mistral": "mistral",
	"groq": "groq",
	"openrouter": "openrouter",
	"ollama": "ollama",
	"zai": "zai",
	"zai_coding": "zai",
}

# Fallback API rates (USD per 1M input / output tokens) used ONLY when the
# admin model catalog carries no price (e.g. subscription-tier models in
# test/default catalogs) so API-equivalent cost and plan-savings estimates work.
_FALLBACK_RATES_PER_1M: tuple[tuple[str, tuple[float, float]], ...] = (
	("claude-opus-4", (15.0, 75.0)),
	("claude-sonnet-4", (3.0, 15.0)),
	("claude-3-7-sonnet", (3.0, 15.0)),
	("claude-3-5-sonnet", (3.0, 15.0)),
	("claude-3-5-haiku", (0.8, 4.0)),
	("claude-haiku-4", (1.0, 5.0)),
	("claude-", (3.0, 15.0)),
	("gpt-5.4-mini", (0.4, 1.6)),
	("gpt-5", (2.5, 10.0)),
	("gpt-4.1-mini", (0.4, 1.6)),
	("gpt-4.1", (2.0, 8.0)),
	("gpt-4o-mini", (0.15, 0.6)),
	("gpt-4o", (2.5, 10.0)),
	("o4-mini", (1.1, 4.4)),
	("o3-mini", (1.1, 4.4)),
	("o3", (2.0, 8.0)),
	("gemini-2.5-flash", (0.15, 0.6)),
	("gemini-2.5-pro", (1.25, 10.0)),
	("gemini-", (1.25, 5.0)),
	("grok-3-mini", (0.3, 0.5)),
	("grok-", (3.0, 15.0)),
	("deepseek-", (0.27, 1.1)),
)


def _normalize_provider(raw: str | None) -> str:
	key = (raw or "").strip().lower()
	return _PROVIDER_ALIASES.get(key, key or "other")


def _infer_provider(
	model_id: str, catalog_providers: dict[str, str], settings_providers: dict[str, str]
) -> str:
	if not model_id or model_id == usage.POOL_VIRTUAL_MODEL:
		return "pool"
	if model_id in catalog_providers:
		return _normalize_provider(catalog_providers[model_id])
	if model_id in settings_providers:
		return _normalize_provider(settings_providers[model_id])
	if "/" in model_id:
		prefix, _ = model_id.split("/", 1)
		norm = _normalize_provider(prefix)
		if norm != "other" and norm == _PROVIDER_ALIASES.get(prefix.lower()):
			return norm
	low = model_id.lower()
	if "claude" in low:
		return "anthropic"
	if low.startswith(("gpt-", "o1", "o3", "o4")):
		return "openai"
	if "gemini" in low:
		return "google"
	if "grok" in low:
		return "xai"
	if "deepseek" in low:
		return "deepseek"
	if "kimi" in low or "moonshot" in low:
		return "moonshot"
	if "mistral" in low or "mixtral" in low:
		return "mistral"
	return "other"


def _catalog_and_settings_context() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
	"""Best-effort metadata from model catalog & Jarvis Settings:
	- catalog_providers: {model_id: provider_id}
	- settings_providers: {model_id: provider}
	- subscription_upstreams: {provider_key: upstream} for subscription legs
	"""
	catalog_providers: dict[str, str] = {}
	try:
		from jarvis import admin_client

		for prov in admin_client.get_model_catalog() or []:
			pid = (prov or {}).get("provider_id") or ""
			for m in (prov or {}).get("models") or []:
				mid = (m or {}).get("model_id")
				if mid and pid:
					catalog_providers[mid] = pid
	except Exception:
		pass

	settings_providers: dict[str, str] = {}
	subscription_upstreams: dict[str, str] = {}
	try:
		from jarvis.jarvis.pool_serialize import _model_accounts

		settings = frappe.get_cached_doc("Jarvis Settings")
		for m in settings.get("models") or []:
			if not getattr(m, "enabled", 1):
				continue
			mid = (getattr(m, "model", "") or "").strip()
			cred = (getattr(m, "credential_type", "api_key") or "api_key").strip()
			if cred == "subscription":
				accounts = _model_accounts(m)
				upstream = ""
				if accounts:
					first = accounts[0]
					upstream = (
						first.get("upstream") if hasattr(first, "get") else getattr(first, "upstream", "")
					) or ""
				prov = _normalize_provider(upstream or getattr(m, "provider", ""))
				if mid:
					settings_providers[mid] = prov
				if prov != "other":
					subscription_upstreams[prov] = upstream or prov
			else:
				prov = _normalize_provider(getattr(m, "provider", ""))
				if mid and prov != "other":
					settings_providers[mid] = prov
	except Exception:
		pass

	return catalog_providers, settings_providers, subscription_upstreams


def _rates_for_model(model_id: str) -> tuple[float, float] | None:
	"""Return ``(input_per_1m, output_per_1m)`` or ``None`` if model is unpriced."""
	if not model_id or model_id == usage.POOL_VIRTUAL_MODEL:
		return None
	pin, pout = pricing.price_for_model(model_id)
	if pin > 0 or pout > 0:
		return (pin, pout)
	low = model_id.lower()
	# Handle "provider/model" forms
	if "/" in low:
		low = low.split("/", 1)[1]
	for prefix, rates in _FALLBACK_RATES_PER_1M:
		if low.startswith(prefix):
			return rates
	return None


def _estimate_turn_cost(
	model_id: str,
	tokens_in: int,
	tokens_out: int,
	cache_read: int,
	cache_write: int,
) -> float | None:
	rates = _rates_for_model(model_id)
	if rates is None:
		return None
	pin, pout = rates
	# Standard prompt caching ratios: cache read ~10% of input, cache creation ~125% of input.
	cost = (
		(tokens_in / 1_000_000) * pin
		+ (tokens_out / 1_000_000) * pout
		+ (cache_read / 1_000_000) * (pin * 0.1)
		+ (cache_write / 1_000_000) * (pin * 1.25)
	)
	return cost


def _agent_label(agent_id: str) -> str:
	raw = (agent_id or "").strip()
	if not raw or raw == "full":
		return "Main Assistant"
	if raw.startswith("role-"):
		parts = [
			p.upper() if p.lower() in ("hr", "crm", "erp", "ap", "ar") else p.capitalize()
			for p in raw[5:].replace("+", "_").split("_")
			if p
		]
		return " + ".join(parts) if parts else raw
	return raw


def _fallback_model_usage_rows(*, user: str, is_workspace: bool, fallback_day: str) -> list[dict]:
	"""Synthesize rows from ``Jarvis User Model Usage`` when ``Jarvis Turn Usage``
	has no rows yet in the window (e.g. legacy counters prior to turn-usage capture)."""
	try:
		month = usage.current_month_key()
		if is_workspace:
			rows = usage.tenant_wide_per_model_tokens(month)
			return [
				frappe._dict(
					{
						"day": fallback_day,
						"model": r.get("model") or "",
						"profile_agent_id": "",
						"profile_tier": "full",
						"session_key": "",
						"tokens_in": int(r.get("in_") or 0),
						"tokens_out": int(r.get("out_") or 0),
						"tokens_out_estimated": 0,
						"cache_read": 0,
						"cache_write": 0,
						"cache_reported": 0,
						"tool_calls": 0,
						"creation": None,
					}
				)
				for r in rows
				if (int(r.get("in_") or 0) + int(r.get("out_") or 0)) > 0
			]
		from jarvis.chat import user_settings_api

		rows = user_settings_api._per_model_rows(user)
		return [
			frappe._dict(
				{
					"day": fallback_day,
					"model": r.get("model") or "",
					"profile_agent_id": "",
					"profile_tier": "full",
					"session_key": "",
					"tokens_in": int(r.get("month_input_tokens") or 0),
					"tokens_out": int(r.get("month_output_tokens") or 0),
					"tokens_out_estimated": 0,
					"cache_read": 0,
					"cache_write": 0,
					"cache_reported": 0,
					"tool_calls": 0,
					"creation": None,
				}
			)
			for r in rows
			if (int(r.get("month_input_tokens") or 0) + int(r.get("month_output_tokens") or 0)) > 0
		]
	except Exception:
		return []


def _empty_bucket() -> dict:
	return {
		"uncachedInput": 0,
		"cachedInput": 0,
		"cacheCreation": 0,
		"output": 0,
		"hasCache": False,
		"estimatedCostUsd": None,
		"sessions": set(),
		"turns": 0,
		"missingUsageTurns": 0,
		"estimatedOutputTurns": 0,
		"unpricedRecords": 0,
	}


def _accumulate(bucket: dict, row: dict, cost: float | None) -> None:
	t_in = int(row.get("tokens_in") or 0)
	t_out = int(row.get("tokens_out") or 0)
	c_read = int(row.get("cache_read") or 0)
	c_write = int(row.get("cache_write") or 0)
	c_rep = bool(row.get("cache_reported"))

	bucket["uncachedInput"] += t_in
	bucket["output"] += t_out
	if c_rep:
		bucket["hasCache"] = True
		bucket["cachedInput"] += c_read
		bucket["cacheCreation"] += c_write

	bucket["turns"] += 1
	if row.get("session_key"):
		bucket["sessions"].add(row["session_key"])
	if t_in == 0 and t_out == 0:
		bucket["missingUsageTurns"] += 1
	if row.get("tokens_out_estimated"):
		bucket["estimatedOutputTurns"] += 1

	if cost is not None:
		bucket["estimatedCostUsd"] = (bucket["estimatedCostUsd"] or 0.0) + cost
	else:
		bucket["unpricedRecords"] += 1


def _finalize_bucket(bucket: dict, *, user_messages: int = 0) -> dict:
	has_cache = bucket["hasCache"]
	uncached = bucket["uncachedInput"]
	cached = bucket["cachedInput"] if has_cache else None
	cache_creation = bucket["cacheCreation"] if has_cache else None
	output = bucket["output"]
	processed = uncached + (cached or 0) + (cache_creation or 0) + output
	est_cost = round(bucket["estimatedCostUsd"], 6) if bucket["estimatedCostUsd"] is not None else None
	return {
		"uncachedInput": uncached,
		"cachedInput": cached,
		"cacheCreation": cache_creation,
		"output": output,
		"processedTokens": processed,
		"estimatedCostUsd": est_cost,
		"sessions": len(bucket["sessions"]),
		"userMessages": user_messages,
		"assistantMessages": bucket["turns"],
		"turns": bucket["turns"],
		"missingUsageTurns": bucket["missingUsageTurns"],
		"estimatedOutputTurns": bucket["estimatedOutputTurns"],
		"unpricedRecords": bucket["unpricedRecords"],
		"incompleteRecords": 0,
	}


def build_usage_dashboard(
	*,
	user: str,
	period: str = "30d",
	agent_id: str | None = None,
	scope: str = "me",
) -> dict:
	"""Build the usage analytics payload for ``user`` (or workspace)."""
	period_key = period if period in PERIOD_DAYS else "30d"
	days_count = PERIOD_DAYS[period_key]
	is_workspace = scope == "workspace" and has_jarvis_admin_access(user)
	effective_scope = "workspace" if is_workspace else "me"

	today = frappe.utils.getdate(frappe.utils.today())
	start_date = today - timedelta(days=days_count - 1)
	end_date_exclusive = today + timedelta(days=1)

	start_str = start_date.isoformat()
	end_str = today.isoformat()
	start_dt = f"{start_str} 00:00:00"
	end_dt = f"{end_date_exclusive.isoformat()} 00:00:00"

	tz = "UTC"
	try:
		tz = frappe.utils.get_system_timezone() or "UTC"
	except Exception:
		tz = "UTC"

	agent_filter = (agent_id or "").strip()
	if agent_filter == "all":
		agent_filter = ""

	where_parts = ["day >= %(start_date)s", "day <= %(end_date)s"]
	params: dict = {"start_date": start_str, "end_date": end_str}

	if is_workspace:
		where_parts.append("user != ''")
	else:
		where_parts.append("user = %(user)s")
		params["user"] = user

	if agent_filter:
		if agent_filter in ("full", "main"):
			where_parts.append("(profile_agent_id = '' OR profile_agent_id IS NULL)")
		else:
			where_parts.append("profile_agent_id = %(agent_id)s")
			params["agent_id"] = agent_filter

	where_sql = " AND ".join(where_parts)
	# Only fixed WHERE fragments are formatted in; every value stays a bound parameter.
	turn_rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
		f"""
		SELECT day, model, profile_agent_id, profile_tier, session_key,
			   tokens_in, tokens_out, tokens_out_estimated,
			   cache_read, cache_write, cache_reported, tool_calls, creation
		FROM `tabJarvis Turn Usage`
		WHERE {where_sql}
		ORDER BY day ASC, creation ASC
		""",
		params,
		as_dict=True,
	)

	# Count user messages in the same window/scope.
	if is_workspace:
		msg_rows = frappe.db.sql(
			"""
			SELECT DATE(m.creation) AS day, COUNT(*) AS cnt
			FROM `tabJarvis Chat Message` m
			WHERE m.role = 'user' AND m.creation >= %(start_dt)s AND m.creation < %(end_dt)s
			GROUP BY DATE(m.creation)
			""",
			{"start_dt": start_dt, "end_dt": end_dt},
			as_dict=True,
		)
	else:
		msg_rows = frappe.db.sql(
			"""
			SELECT DATE(m.creation) AS day, COUNT(*) AS cnt
			FROM `tabJarvis Chat Message` m
			INNER JOIN `tabJarvis Conversation` c ON c.name = m.conversation
			WHERE m.role = 'user' AND c.owner = %(user)s
			  AND m.creation >= %(start_dt)s AND m.creation < %(end_dt)s
			GROUP BY DATE(m.creation)
			""",
			{"user": user, "start_dt": start_dt, "end_dt": end_dt},
			as_dict=True,
		)

	user_msgs_by_day: dict[str, int] = {}
	total_user_msgs = 0
	for mr in msg_rows:
		d_str = mr.day.isoformat() if hasattr(mr.day, "isoformat") else str(mr.day)
		cnt = int(mr.cnt or 0)
		user_msgs_by_day[d_str] = cnt
		total_user_msgs += cnt

	catalog_providers, settings_providers, subscription_upstreams = _catalog_and_settings_context()

	totals_bucket = _empty_bucket()
	daily_buckets: dict[str, dict] = {}
	for offset in range(days_count):
		d_iso = (start_date + timedelta(days=offset)).isoformat()
		daily_buckets[d_iso] = _empty_bucket()

	provider_daily_buckets: dict[tuple[str, str], dict] = {}
	model_buckets: dict[tuple[str, str], dict] = {}
	agent_buckets: dict[str, dict] = {}

	# Distinct agents available in this scope (without the agent_filter) for the dropdown.
	agent_list_where = "user != ''" if is_workspace else "user = %(user)s"
	# Only fixed WHERE fragments are formatted in; every value stays a bound parameter.
	raw_agents = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
		f"""
		SELECT DISTINCT COALESCE(NULLIF(profile_agent_id, ''), 'full') AS agent_id
		FROM `tabJarvis Turn Usage`
		WHERE {agent_list_where} AND day >= %(start_date)s AND day <= %(end_date)s
		""",
		params,
		as_dict=True,
	)
	available_agents = [{"id": r.agent_id, "label": _agent_label(r.agent_id)} for r in raw_agents]
	available_agents.sort(key=lambda a: (0 if a["id"] == "full" else 1, a["label"]))

	# Aggregate turn rows
	first_creation: datetime | None = None
	last_creation: datetime | None = None

	if not turn_rows and not agent_filter:
		turn_rows = _fallback_model_usage_rows(
			user=user,
			is_workspace=is_workspace,
			fallback_day=end_str,
		)

	for r in turn_rows:
		d_str = r.day.isoformat() if hasattr(r.day, "isoformat") else str(r.day)
		if d_str not in daily_buckets:
			daily_buckets[d_str] = _empty_bucket()
		model_id = (r.model or "").strip() or "unknown"
		provider = _infer_provider(model_id, catalog_providers, settings_providers)
		aid = (r.profile_agent_id or "").strip() or "full"

		t_in = int(r.tokens_in or 0)
		t_out = int(r.tokens_out or 0)
		c_read = int(r.cache_read or 0) if r.cache_reported else 0
		c_write = int(r.cache_write or 0) if r.cache_reported else 0
		cost = _estimate_turn_cost(model_id, t_in, t_out, c_read, c_write)

		_accumulate(totals_bucket, r, cost)
		_accumulate(daily_buckets[d_str], r, cost)
		_accumulate(provider_daily_buckets.setdefault((d_str, provider), _empty_bucket()), r, cost)
		_accumulate(model_buckets.setdefault((provider, model_id), _empty_bucket()), r, cost)
		_accumulate(agent_buckets.setdefault(aid, _empty_bucket()), r, cost)

		if r.creation:
			dt_val = r.creation if isinstance(r.creation, datetime) else frappe.utils.get_datetime(r.creation)
			if first_creation is None or dt_val < first_creation:
				first_creation = dt_val
			if last_creation is None or dt_val > last_creation:
				last_creation = dt_val

	# Collection start/updated metadata (fallback to overall table min/max if window is empty)
	if first_creation is None or last_creation is None:
		# Only fixed WHERE fragments are formatted in; every value stays a bound parameter.
		bounds = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
			f"""
			SELECT MIN(creation) AS started, MAX(creation) AS updated
			FROM `tabJarvis Turn Usage`
			WHERE {agent_list_where}
			""",
			params,
			as_dict=True,
		)
		if bounds:
			first_creation = first_creation or bounds[0].get("started")
			last_creation = last_creation or bounds[0].get("updated")

	totals = _finalize_bucket(totals_bucket, user_messages=total_user_msgs)

	# Compute shares relative to total cost (if known) or total non-cache tokens.
	total_cost = totals["estimatedCostUsd"]
	total_non_cache = max(0, totals["processedTokens"] - (totals["cachedInput"] or 0))

	def _share(row: dict) -> float:
		if total_cost is not None and total_cost > 0 and row["estimatedCostUsd"] is not None:
			return min(1.0, max(0.0, row["estimatedCostUsd"] / total_cost))
		row_tokens = max(0, row["processedTokens"] - (row["cachedInput"] or 0))
		return min(1.0, max(0.0, row_tokens / total_non_cache)) if total_non_cache > 0 else 0.0

	daily = []
	for d_iso in sorted(daily_buckets.keys()):
		fin = _finalize_bucket(daily_buckets[d_iso], user_messages=user_msgs_by_day.get(d_iso, 0))
		fin["date"] = d_iso
		daily.append(fin)

	provider_daily = []
	for (d_iso, provider), b in sorted(provider_daily_buckets.items()):
		fin = _finalize_bucket(b)
		provider_daily.append(
			{
				"date": d_iso,
				"provider": provider,
				"processedTokens": fin["processedTokens"],
				"cachedInput": fin["cachedInput"],
				"estimatedCostUsd": fin["estimatedCostUsd"],
			}
		)

	models = []
	for (provider, model_id), b in model_buckets.items():
		fin = _finalize_bucket(b)
		fin["provider"] = provider
		fin["model"] = model_id
		fin["share"] = _share(fin)
		models.append(fin)
	models.sort(key=lambda m: (m["estimatedCostUsd"] or 0.0, m["processedTokens"]), reverse=True)

	agents = []
	for aid, b in agent_buckets.items():
		fin = _finalize_bucket(b)
		fin["agentId"] = aid
		fin["agentName"] = _agent_label(aid)
		fin["share"] = _share(fin)
		agents.append(fin)
	agents.sort(key=lambda a: (a["estimatedCostUsd"] or 0.0, a["processedTokens"]), reverse=True)

	# Optional armed-skill usage breakdown (from Jarvis Chat Message.armed_by_skill)
	skills = _skill_breakdown(
		user=user,
		is_workspace=is_workspace,
		start_dt=start_dt,
		end_dt=end_dt,
		total_turns=totals["turns"],
		total_cost=total_cost,
	)

	started_iso = (
		first_creation.isoformat()
		if hasattr(first_creation, "isoformat")
		else (str(first_creation) if first_creation else f"{start_str}T00:00:00")
	)
	updated_iso = (
		last_creation.isoformat()
		if hasattr(last_creation, "isoformat")
		else (str(last_creation) if last_creation else None)
	)

	return {
		"period": period_key,
		"scope": effective_scope,
		"canWorkspaceScope": has_jarvis_admin_access(user),
		"agentId": agent_filter or None,
		"availableAgents": available_agents,
		"subscriptionProviders": sorted(subscription_upstreams.keys()),
		"startDate": start_str,
		"endDate": end_str,
		"timeZone": tz,
		"collectionStartedAt": started_iso,
		"updatedAt": updated_iso,
		"totals": totals,
		"daily": daily,
		"providerDaily": provider_daily,
		"models": models,
		"agents": agents,
		**({"skills": skills} if skills else {}),
	}


def _skill_breakdown(
	*,
	user: str,
	is_workspace: bool,
	start_dt: str,
	end_dt: str,
	total_turns: int,
	total_cost: float | None,
) -> list[dict]:
	"""Aggregate skill loads from ``Jarvis Chat Message.armed_by_skill`` when present."""
	try:
		if not frappe.db.has_column("Jarvis Chat Message", "armed_by_skill"):
			return []
		if is_workspace:
			rows = frappe.db.sql(
				"""
				SELECT m.armed_by_skill AS skill, COUNT(*) AS loads, COUNT(DISTINCT c.owner) AS agents
				FROM `tabJarvis Chat Message` m
				INNER JOIN `tabJarvis Conversation` c ON c.name = m.conversation
				WHERE m.role = 'tool' AND COALESCE(m.armed_by_skill, '') != ''
				  AND m.creation >= %(start_dt)s AND m.creation < %(end_dt)s
				GROUP BY m.armed_by_skill
				ORDER BY loads DESC
				LIMIT 50
				""",
				{"start_dt": start_dt, "end_dt": end_dt},
				as_dict=True,
			)
		else:
			rows = frappe.db.sql(
				"""
				SELECT m.armed_by_skill AS skill, COUNT(*) AS loads, 1 AS agents
				FROM `tabJarvis Chat Message` m
				INNER JOIN `tabJarvis Conversation` c ON c.name = m.conversation
				WHERE m.role = 'tool' AND COALESCE(m.armed_by_skill, '') != ''
				  AND c.owner = %(user)s
				  AND m.creation >= %(start_dt)s AND m.creation < %(end_dt)s
				GROUP BY m.armed_by_skill
				ORDER BY loads DESC
				LIMIT 50
				""",
				{"user": user, "start_dt": start_dt, "end_dt": end_dt},
				as_dict=True,
			)
		if not rows:
			return []
		skill_titles = {
			s.name: (s.title or s.skill_name or s.name)
			for s in frappe.get_all(
				"Jarvis Custom Skill",
				filters={"name": ["in", [r.skill for r in rows]]},
				fields=["name", "title", "skill_name"],
			)
		}
		total_loads = sum(int(r.loads or 0) for r in rows) or 1
		out = []
		for r in rows:
			loads = int(r.loads or 0)
			share = loads / total_loads
			out.append(
				{
					"skill": skill_titles.get(r.skill, r.skill),
					"loads": loads,
					"tokens": 0,
					"estimatedCostUsd": None,
					"agents": int(r.agents or 1),
					"share": share,
				}
			)
		return out
	except Exception:
		return []
