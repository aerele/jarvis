"""The closed list of personal preferences Jarvis may learn from chat.

Chat personalisation learns ONLY how a user likes Jarvis to present and phrase
things: format, length, period, layout, tone and so on. It never learns ERP,
company or transaction values (customers, prices, payment terms, warehouses,
accounts). Those come from Behavioural Learning over site data, never from chat.
That boundary is enforced here: anything whose ``pref_type`` / ``value`` is not
listed below is rejected by every writer (the mining cleaner, the API and the
DocType controller).

The text sent to the model (``phrase``) comes from this registry, never from a
stored string. So a stored row can never smuggle free text into the trusted
``[Context: ...]`` line: the worst a bad row can do is fail validation.

There is deliberately no "ask first / just do it" type: Jarvis's confirmation
step before writes must never be learned away.
"""

from __future__ import annotations

from frappe import _
from frappe.utils.translations import _lt

# pref_type -> {"label": UI label, "values": {value: (UI label, model phrase)}}
TYPES: dict[str, dict] = {
	"report_format": {
		"label": _lt("Report format"),
		"values": {
			"pdf": (_lt("PDF"), "reports and exports as PDF"),
			"excel": (_lt("Excel"), "reports and exports as Excel"),
			"csv": (_lt("CSV"), "reports and exports as CSV"),
			"inline": (_lt("Shown in chat"), "reports shown in the chat, not as a file"),
		},
	},
	"answer_length": {
		"label": _lt("Answer length"),
		"values": {
			"short": (_lt("Short"), "short answers"),
			"detailed": (_lt("Detailed"), "detailed answers"),
		},
	},
	"default_period": {
		"label": _lt("Default time period"),
		"values": {
			"today": (_lt("Today"), "default period today when none is given"),
			"this_week": (_lt("This week"), "default period this week when none is given"),
			"this_month": (_lt("This month"), "default period this month when none is given"),
			"last_month": (_lt("Last month"), "default period last month when none is given"),
			"this_quarter": (_lt("This quarter"), "default period this quarter when none is given"),
			"this_fy": (_lt("This financial year"), "default period this financial year when none is given"),
		},
	},
	"data_view": {
		"label": _lt("Chart or table"),
		"values": {
			"chart": (_lt("Chart"), "show numbers as a chart"),
			"table": (_lt("Table"), "show numbers as a table"),
			"both": (_lt("Chart and table"), "show numbers as a chart and a table"),
		},
	},
	"amount_style": {
		"label": _lt("Amount style"),
		"values": {
			"lakhs": (_lt("Lakhs / Crores"), "amounts in lakhs and crores"),
			"millions": (_lt("Thousands / Millions"), "amounts in thousands and millions"),
			"full": (_lt("Full number"), "amounts as full numbers"),
		},
	},
	"sort_order": {
		"label": _lt("Sort order"),
		"values": {
			"newest": (_lt("Newest first"), "sort lists newest first"),
			"oldest": (_lt("Oldest first"), "sort lists oldest first"),
			"amount_desc": (_lt("Highest amount first"), "sort lists by highest amount first"),
		},
	},
	"reply_language": {
		"label": _lt("Reply language"),
		"values": {
			code: (name, f"reply in {name}")
			for code, name in (
				("english", "English"),
				("tamil", "Tamil"),
				("hindi", "Hindi"),
				("telugu", "Telugu"),
				("kannada", "Kannada"),
				("malayalam", "Malayalam"),
				("marathi", "Marathi"),
				("bengali", "Bengali"),
				("gujarati", "Gujarati"),
				("punjabi", "Punjabi"),
				("urdu", "Urdu"),
				("arabic", "Arabic"),
				("french", "French"),
				("spanish", "Spanish"),
				("german", "German"),
				("portuguese", "Portuguese"),
				("indonesian", "Indonesian"),
			)
		},
	},
	"tone": {
		"label": _lt("Tone"),
		"values": {
			"formal": (_lt("Formal"), "formal tone"),
			"friendly": (_lt("Friendly"), "friendly tone"),
		},
	},
	"layout": {
		"label": _lt("Layout"),
		"values": {
			"bullets": (_lt("Bullet points"), "answers as bullet points"),
			"paragraphs": (_lt("Paragraphs"), "answers as paragraphs"),
		},
	},
	"emoji": {
		"label": _lt("Emoji"),
		"values": {
			"use": (_lt("Use emoji"), "use emoji"),
			"none": (_lt("No emoji"), "no emoji"),
		},
	},
	"answer_order": {
		"label": _lt("Answer order"),
		"values": {
			"result_first": (_lt("Result first"), "give the result first, then details"),
			"steps_first": (_lt("Steps first"), "walk through the steps, then the result"),
		},
	},
	"explanation_level": {
		"label": _lt("Explanation"),
		"values": {
			"result_only": (_lt("Just the result"), "just the result, no explanation"),
			"explain": (_lt("Explain how"), "explain how the result was found"),
		},
	},
	"list_size": {
		"label": _lt("List size"),
		"values": {n: (f"Top {n}", f"show the top {n} rows in lists") for n in ("5", "10", "20", "50")},
	},
	"record_links": {
		"label": _lt("Record links"),
		"values": {
			"always": (_lt("Always include"), "always include links to records"),
			"none": (_lt("Don't include"), "no record links"),
		},
	},
	"next_step_suggestions": {
		"label": _lt("Next-step suggestions"),
		"values": {
			"show": (_lt("Show"), "suggest next steps at the end"),
			"hide": (_lt("Hide"), "no next-step suggestions at the end"),
		},
	},
}


# Words that make a turn "about" a preference type: the in-chat card is offered
# only on a turn where the habit is relevant (jarvis.learning.preference_suggest).
# Lowercase; matched as whole words against the user's latest message. Types
# with no entry are about every answer (tone, layout...), so any turn fits.
TOPIC_WORDS: dict[str, tuple[str, ...]] = {
	"report_format": ("report", "reports", "export", "download", "pdf", "excel", "csv", "file", "summary"),
	"default_period": (
		"sales",
		"purchase",
		"purchases",
		"report",
		"summary",
		"total",
		"revenue",
		"expenses",
		"month",
		"week",
		"quarter",
		"year",
	),
	"data_view": ("chart", "graph", "table", "trend", "report", "summary", "compare", "breakdown"),
	"amount_style": (
		"amount",
		"amounts",
		"total",
		"revenue",
		"sales",
		"value",
		"balance",
		"outstanding",
		"lakh",
		"lakhs",
		"crore",
		"million",
	),
	"sort_order": ("list", "show", "invoices", "orders", "entries", "sort", "latest", "recent", "top"),
	"list_size": ("list", "top", "show", "customers", "items", "suppliers", "invoices", "orders"),
	"record_links": ("invoice", "order", "record", "entry", "document", "link", "open"),
}


def is_valid(pref_type: str | None, value: str | None) -> bool:
	spec = TYPES.get(pref_type or "")
	return bool(spec) and (value or "") in spec["values"]


# UI labels are lazily translated (_lt): str() gives the reader's language,
# ``.msg`` the English source (kept for stored text such as ``statement``).
def _source(text) -> str:
	return str(getattr(text, "msg", text))


def type_label(pref_type: str) -> str:
	"""The type's label in the reader's language."""
	spec = TYPES.get(pref_type)
	return str(spec["label"]) if spec else pref_type


def value_label(pref_type: str, value: str) -> str:
	"""The value's label in the reader's language."""
	spec = TYPES.get(pref_type)
	if not spec or value not in spec["values"]:
		return value
	return str(spec["values"][value][0])


def phrase(pref_type: str, value: str) -> str | None:
	"""The model-facing phrase, or None for anything off the list."""
	if not is_valid(pref_type, value):
		return None
	return TYPES[pref_type]["values"][value][1]


def statement(pref_type: str, value: str) -> str:
	"""Stored one-liner for lists and receipts, in English: ``Report format: PDF``."""
	spec = TYPES.get(pref_type)
	if not spec:
		return f"{pref_type}: {value}"
	label = spec["values"].get(value, (value,))[0]
	return f"{_source(spec['label'])}: {_source(label)}"


def select_options() -> str:
	"""Newline-joined pref_type keys, for the DocType Select field."""
	return "\n".join(TYPES)


# What each saved preference makes Jarvis do, in one plain sentence (My Preferences
# shows it under the item). Per-value sentences where a template would read badly.
_DESCRIBE_TYPE: dict[str, object] = {
	"report_format": _lt("Reports and exports come as {v} files."),
	"default_period": _lt("When you don't mention dates, figures are for {vl}."),
	"sort_order": _lt("Lists are sorted {vl}."),
	"reply_language": _lt("Replies are in {v}."),
	"tone": _lt("Replies use a {vl} tone."),
	"layout": _lt("Answers are laid out as {vl}."),
}
_DESCRIBE_VALUE: dict[tuple[str, str], object] = {
	("report_format", "inline"): _lt("Reports are shown right in the chat, not as a file."),
	("answer_length", "short"): _lt("Answers are kept short and to the point."),
	("answer_length", "detailed"): _lt("Answers are detailed, with the full explanation."),
	("data_view", "chart"): _lt("Numbers are shown as a chart."),
	("data_view", "table"): _lt("Numbers are shown as a table."),
	("data_view", "both"): _lt("Numbers are shown as both a chart and a table."),
	("amount_style", "lakhs"): _lt("Amounts are written in lakhs and crores (for example ₹12.5 L)."),
	("amount_style", "millions"): _lt("Amounts are written in thousands and millions (for example ₹1.25 M)."),
	("amount_style", "full"): _lt("Amounts are written in full (for example ₹1,250,000)."),
	("emoji", "use"): _lt("Replies may include emoji."),
	("emoji", "none"): _lt("Replies don't use emoji."),
	("answer_order", "result_first"): _lt("The result comes first, then the details."),
	("answer_order", "steps_first"): _lt("The steps come first, then the result."),
	("explanation_level", "result_only"): _lt("Just the result, without explaining how it was found."),
	("explanation_level", "explain"): _lt("The result, plus how it was worked out."),
	("record_links", "always"): _lt("Answers include links to the records they mention."),
	("record_links", "none"): _lt("Answers don't include links to records."),
	("next_step_suggestions", "show"): _lt("Replies end with suggested next steps."),
	("next_step_suggestions", "hide"): _lt("Replies don't end with suggested next steps."),
}


def describe(pref_type: str, value: str) -> str:
	"""One plain sentence saying what this preference makes Jarvis do."""
	if not is_valid(pref_type, value):
		return ""
	if (pref_type, value) in _DESCRIBE_VALUE:
		return str(_DESCRIBE_VALUE[(pref_type, value)])
	if pref_type == "list_size":
		return _("Lists show the top {0} rows.").format(value)
	label = value_label(pref_type, value)
	template = _DESCRIBE_TYPE.get(pref_type)
	if template:
		return str(template).format(v=label, vl=label.lower())
	return phrase(pref_type, value) or ""
