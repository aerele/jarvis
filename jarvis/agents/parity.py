"""What a person can do for an agent on its screens, and whether the agent can do it from its chat.

One table (Amendments 24). The persona's "you can" phrases for the agent's own surface and its
"only they can" list are read from it (``agent_persona``), and the tests hold the tools to it, so
the three cannot drift. ``how``: ``chat`` (the agent does it, no card), ``card`` (the agent does
it, the owner confirms a card), ``both`` (some actions at once, some with a card), ``person`` (only
the person, on the screen). ``when`` names the switch that makes the row real for an agent:
``always``, ``routines``, ``apps``, ``telegram``, ``computer``, ``web``. ``say`` is the phrase the persona
uses ("" when the persona does not name it: the tool or another section says it).
"""

from __future__ import annotations

CHAT, CARD, BOTH, PERSON = "chat", "card", "both", "person"

# (key, what, how, tool and actions, when, say)
TABLE = (
	(
		"routines_read",
		"List routines, read runs and results",
		CHAT,
		"propose_routine list, runs",
		"routines",
		"",
	),
	("routine_run", "Run a routine now", CHAT, "save_routine run", "routines", ""),
	(
		"routine_off_stop",
		"Switch a routine off, stop its run",
		CHAT,
		"save_routine off, stop",
		"routines",
		"",
	),
	(
		"routine_on",
		"Switch a routine on, reschedule, delete",
		CARD,
		"save_routine on, schedule, delete",
		"routines",
		"",
	),
	("routine_new", "Create a routine", CARD, "save_routine save", "routines", ""),
	(
		"routine_ask_first",
		"Make a routine ask before its changes",
		CHAT,
		"save_routine ask_first",
		"routines",
		"",
	),
	(
		"routine_by_itself",
		"Let a routine make its changes by itself",
		CARD,
		"save_routine by_itself",
		"routines",
		"",
	),
	(
		"routine_apps_by_itself",
		"Let a routine change things from outside text with no question",
		CARD,
		"save_routine apps_by_itself",
		"routines",
		"",
	),
	("routine_approve", "Approve a routine's changes", PERSON, "", "routines", "approve routine changes"),
	("settings_read", "Read its own settings", CHAT, "my_settings show", "always", ""),
	(
		"extras_off",
		"Switch off an extra (routines, memory, computer, web)",
		CHAT,
		"my_settings off",
		"always",
		"",
	),
	("extras_on", "Switch on an extra", CARD, "my_settings on", "always", ""),
	("sites", "Websites the computer may open", BOTH, "my_settings sites", "always", ""),
	("name_job_model", "Name, instructions, model", CARD, "my_settings change", "always", ""),
	(
		"apps_read",
		"See connected apps and the link to connect one",
		CHAT,
		"my_settings apps, connect",
		"always",
		"",
	),
	("app_disconnect", "Sign out of a connected app", CHAT, "my_settings disconnect", "always", ""),
	# Amendments 34: the agent's own app list, one app at a time.
	(
		"app_add",
		"Let the agent use one of the person's connected apps",
		CARD,
		"my_settings on apps",
		"always",
		"",
	),
	("app_remove", "Take an app off the agent's list", CHAT, "my_settings off apps", "always", ""),
	("app_connect", "Connect an app (its sign-in)", PERSON, "", "apps", "connect their own apps"),
	("app_actions", "Pick app actions for a custom agent", PERSON, "", "never", ""),
	("memory", "Read, change and clear its memory of the person", CHAT, "recall, remember", "always", ""),
	# Step 1 of the web: the runtime's own search (where the workspace has one) and page reader.
	("web", "Search the web and read public pages", CHAT, "web_search, web_fetch", "web", ""),
	(
		"telegram_link",
		"Link or unlink their Telegram",
		PERSON,
		"",
		"telegram",
		"link their Telegram (Link Telegram in your panel)",
	),
	("telegram_bot", "Telegram switch and bot token", PERSON, "", "never", ""),
	(
		"computer_control",
		"Take control of the computer, enter a card number or a code",
		PERSON,
		"",
		"never",
		"",
	),
	("site_logins", "Saved logins for websites", PERSON, "", "never", ""),
	(
		"share_delete",
		"Share, unshare, delete the agent; switch it off; start the chat over",
		PERSON,
		"",
		"always",
		"share, delete or switch you off (owner only)",
	),
	("look", "Avatar shape and colour", PERSON, "", "never", ""),
	("agent_schedule", "The agent's own daily prompt schedule", PERSON, "", "never", ""),
)


def rows(how: str | None = None) -> list[dict]:
	keys = ("key", "what", "how", "tool", "when", "say")
	return [dict(zip(keys, r, strict=True)) for r in TABLE if how is None or r[2] == how]


def person_only(on: dict) -> list[str]:
	"""The persona's "only they can" phrases for an agent whose switches are ``on``."""
	return [r["say"] for r in rows(PERSON) if r["say"] and on.get(r["when"], False)]
