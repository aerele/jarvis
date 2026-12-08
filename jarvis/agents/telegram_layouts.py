"""The layouts the site itself sends to Telegram: a record, a list, a routine result.

Built by the app, never by the model, as LINES: each ``Line`` holds its Telegram HTML (every
value escaped; only this module adds markup) and the same line as plain text. A message is
cut into pieces on line boundaries before any markup is joined, so a cut never lands inside a
tag, and the plain lines are what is sent when Telegram refuses the HTML (``telegram_out``).

Values follow the change card's display rules (``telegram_card_text``): empty is "(empty)", a
yes or no field is "Yes" / "No", a value that could read as layout is shown quoted.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from jarvis.agents import telegram_card_text as card_text

# The runtime's own chunk limit; Telegram's hard limit is 4096.
MAX_MESSAGE = 4000
MAX_FIELDS = 8
MAX_LIST = 10
SEP = " · "
MORE = "and {0} more"
# BASE-3: a routine message in a group is at most two lines, each cut short.
GROUP_LINES = 2
GROUP_LINE_CHARS = 200


@dataclass(frozen=True)
class Line:
	html: str
	plain: str


BLANK = Line("", "")


def text(value) -> Line:
	"""One plain line (no markup), its line breaks and control characters removed."""
	value = _one_line(value)
	return Line(_esc(value), value)


def bold(value) -> Line:
	value = _one_line(value)
	return Line(f"<b>{_esc(value)}</b>", value)


def field(label, value) -> Line:
	"""``Label: value`` with the value shown as a change card shows an old value."""
	label, shown = _one_line(label), _one_line(display(value))
	return Line(f"{_esc(label)}: {_esc(shown)}", f"{label}: {shown}")


def display(value) -> str:
	"""A value for display: the change card's rules, never a refusal (nothing runs from it)."""
	return card_text._old(card_text._DATA, value)


# --- the three layouts -------------------------------------------------------------------


def record(doctype: str, name: str, title: str | None = None, fields=()) -> list[Line]:
	"""A record: ``<b>Type Name</b>``, its title when it differs from the name, then at most
	``MAX_FIELDS`` ``Label: value`` lines (empty values left out)."""
	lines = [bold(f"{doctype} {name}")]
	if title and _one_line(title) != _one_line(name):
		lines.append(text(title))
	shown = [(label, value) for label, value in fields if value not in (None, "")]
	lines += [field(label, value) for label, value in shown[:MAX_FIELDS]]
	return lines


def listing(title: str, rows, total: int | None = None) -> list[Line]:
	"""A list: the title in bold, at most ``MAX_LIST`` lines ``name · key value``, then
	"and N more" when there are more than shown. ``rows``: ``(name, value)`` pairs."""
	rows = list(rows)
	total = len(rows) if total is None else total
	lines = [bold(title)]
	for name, value in rows[:MAX_LIST]:
		value = _one_line(value)
		lines.append(text(f"{_one_line(name)}{SEP}{value}" if value else name))
	more = total - min(len(rows), MAX_LIST)
	if more > 0:
		lines.append(text(MORE.format(more)))
	return lines


def routine_result(title: str, state: str, body=()) -> list[Line]:
	"""A routine's result: the title in bold, its state, then the report one line each."""
	lines = [bold(title), text(state)]
	body = [text(line) for line in body if _one_line(line)]
	return lines + ([BLANK, *body] if body else [])


def group_result(title: str, line: str) -> list[Line]:
	"""A routine's result for a group (``group_cut`` of it): the title in bold, then ONE line of
	fixed words and counts ("Done. 3 drafts made."). Never report text, record names or values:
	``run_reply.group_line`` builds the line, and the whole report goes only to the asker's own
	chat (owner decision OD1)."""
	return [bold(title), text(_one_line(line))]


# --- cutting and joining -----------------------------------------------------------------


def group_cut(lines: list[Line], limit: int = GROUP_LINES) -> tuple[list[Line], bool]:
	"""The first ``limit`` non-blank lines, each cut to ``GROUP_LINE_CHARS`` characters, and
	whether anything was left out (a later line, or the end of a cut line). A press in a group is
	refused, so the rest is not behind a button there: the caller sends it to the person's own
	chat (``run_reply``) or leaves it in the bell."""
	kept = [line for line in lines if line.plain.strip()]
	head = [_shorten(line) for line in kept[:limit]]
	return head, len(kept) > limit or head != kept[:limit]


def split(lines: list[Line], limit: int = MAX_MESSAGE) -> list[list[Line]]:
	"""The lines in messages of at most ``limit`` characters of HTML, cut only between
	lines. A single line longer than ``limit`` is cut as plain text and escaped again."""
	pieces: list[list[Line]] = []
	current: list[Line] = []
	size = 0
	for line in _fit(lines, limit):
		extra = len(line.html) + (1 if current else 0)
		if current and size + extra > limit:
			pieces.append(_trim(current))
			current, size = [], 0
			extra = len(line.html)
		if not current and line == BLANK:
			continue
		current.append(line)
		size += extra
	if current:
		pieces.append(_trim(current))
	return [p for p in pieces if p]


def first_and_rest(lines: list[Line], limit: int) -> tuple[list[Line], list[Line]]:
	"""The lines that fit one message of ``limit`` HTML characters, and the lines left over."""
	pieces = split(lines, limit)
	if not pieces:
		return [], []
	first = pieces[0]
	return first, [line for piece in pieces[1:] for line in piece]


def joined(lines: list[Line]) -> tuple[str, str]:
	"""``(html, plain)`` of one message."""
	return "\n".join(line.html for line in lines), "\n".join(line.plain for line in lines)


# --- internals -----------------------------------------------------------------------------


def _fit(lines: list[Line], limit: int) -> list[Line]:
	out = []
	for line in lines:
		if len(line.html) <= limit:
			out.append(line)
			continue
		plain = line.plain
		while plain:
			# An escaped character takes at most 6 characters ("&quot;"): cut short enough.
			cut = plain[: max(1, limit // 6)]
			out.append(text(cut))
			plain = plain[len(cut) :]
	return out


def _shorten(line: Line) -> Line:
	"""``line`` cut to ``GROUP_LINE_CHARS`` plain characters, with "..." at the cut; a bold
	line stays bold."""
	if len(line.plain) <= GROUP_LINE_CHARS:
		return line
	cut = line.plain[: GROUP_LINE_CHARS - 3].rstrip() + "..."
	return bold(cut) if line.html.startswith("<b>") else text(cut)


def _trim(lines: list[Line]) -> list[Line]:
	while lines and lines[-1] == BLANK:
		lines = lines[:-1]
	return lines


def _one_line(value) -> str:
	value = "" if value is None else str(value)
	value = "".join(c if c.isprintable() else " " for c in value)
	return " ".join(value.split())


def _esc(value: str) -> str:
	return html.escape(value, quote=False)
