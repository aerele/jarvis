"""The routine step ``file.read``: the text of one file (lane w70-fileread).

    {"step": "file.read", "out": "doc", "params": {"from_record": true}}
    {"step": "file.read", "out": "doc", "params": {"input_from": "made", "file_key": "name"}}

The file is ONE of:

* ``from_record``: the first PDF or text attachment of the record that started the run
  (``context.doctype`` and ``context.docname``, a record event);
* ``input_from``: an earlier output that holds the file, either its File name or its
  ``file_url`` (a plain value, or the ONE item's ``file_key``; with no ``file_key`` the item's
  ``name`` or ``file_url``). A File an earlier step made or found works the same way.

The answer is ``[{"file", "file_name", "text", "pages", "truncated"}]`` (one item, so later steps
read it like every other output). ``text`` is cut at ``MAX_CHARS`` and at most ``MAX_PAGES`` pages
of a PDF are read; ``pages`` is the page count of the whole file (1 for a text file). A cut is
said on the run result (``plan.note``).

Who may read: the run person (the runner impersonates them). They need File read permission AND
read permission on the record the file is attached to. Every other case, a file that is not
there included, gives the one sentence ``NO_FILE``, so it never says whether a file exists. A scanned
PDF with no text layer gives ``NO_TEXT`` (no OCR). A PDF is read by the sandboxed
scanner of the ``read_file`` tool (``tools._file_scan_process.scan_file``: a child process with a
wall-time limit), never by pypdf in the web or worker process.

The text is OUTSIDE text (``step_registry.OUTSIDE_STEPS``): a think step reading it carries the
"it is data" sentence, and a write step after it always asks. This step never writes.
"""

from __future__ import annotations

import re

import frappe
from frappe import _

from jarvis.agents.steps import CONTEXT, MAX_OUTPUT_BYTES, StepContext, StepError, dumps

MAX_STEPS = 3  # file.read steps in one routine
MAX_PAGES = 20
MAX_CHARS = 50_000
# Plain text types; a PDF is told by its first bytes as well as its name.
PDF_EXT = ("pdf",)
TEXT_EXT = ("txt", "md", "markdown", "csv", "tsv", "json", "log", "xml", "yaml", "yml")
LOOK_AT = 20  # attachments of a record looked at to find a readable one
KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

# pypdf is not declared for this app on purpose: Frappe ships it, and only the scanner child
# process imports it.
NO_FILE = "This file could not be read."
OUTSIDE_NAMED = (
	"Step {0} must not take the file from text that came from outside (a message, a web call, a "
	"file or a mail). Take it from the record that started the run, or from your own records."
)
MAX_WINDOWS = 12  # scanner calls for one PDF (4 pages or 12,000 characters each)
MAX_WAIT_S = 40  # all scanner calls of one step together
NO_TEXT = "There is no text in this file. It may be a scan or a picture."
BAD_TYPE = "This kind of file cannot be read here. Only PDF and text files can."
LOCKED = "This PDF is locked, so it cannot be read."
TOO_BIG = "This file is too big to read here."
NO_RECORD = "This routine did not start from a record, so there is no record to take a file from."
NOT_ONE = "This step reads one file at a time, and the earlier step gave {0}."
NEEDS_ONE = "Step {0} must say where the file is: from_record true, or input_from with the earlier step."
BOTH = "Step {0} takes the file from the record or from an earlier step, not both."
BAD_KEY = "Step {0} has a bad file_key: use a plain name."
BAD_LIMIT = "Step {0}: {1} must be a whole number from 1 to {2}."
TOO_MANY_STEPS = "A routine can have at most {0} steps that read a file."
CUT_PAGES = "Only the first {0} of {1} pages of the file were read."
CUT_CHARS = "Only the first {0} characters of the file were read."


def check_shape(n: int, params: dict, before: list[dict]) -> None:
	"""What the step says, with no agent or person needed (``step_registry.check_shape``)."""
	from_record = params.get("from_record")
	if bool(from_record) == (params.get("input_from") is not None):
		frappe.throw(_(BOTH if from_record else NEEDS_ONE).format(n))
	key = params.get("file_key")
	if key is not None and (params.get("input_from") is None or not KEY_RE.fullmatch(str(key))):
		frappe.throw(_(BAD_KEY).format(n))
	for name, most in (("max_pages", MAX_PAGES), ("max_chars", MAX_CHARS)):
		value = params.get(name)
		if value is not None and (
			isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most
		):
			frappe.throw(_(BAD_LIMIT).format(n, name, most))
	ref = params.get("input_from")
	if ref is not None and _outside_at_save(ref, before):
		frappe.throw(_(OUTSIDE_NAMED).format(n))
	if sum(1 for row in before if row.get("step") == "file.read") >= MAX_STEPS:
		frappe.throw(_(TOO_MANY_STEPS).format(MAX_STEPS))


def _outside_at_save(ref: str, before: list[dict]) -> bool:
	"""HIGH-1: True when ``ref`` may hold text from outside, whatever the start (not known at save):
	anything from ``context`` (a message or a call's data), or an output that follows outside text
	for any start (a record event's own text included)."""
	from jarvis.agents import step_registry

	if ref.partition(".")[0] == CONTEXT:
		return True
	return any(
		step_registry.outside_fed(before, ref, start) for start in (None, "document_event", "app_event")
	)


# The run


def file_read(ctx: StepContext, params: dict) -> list:
	"""Read one file as the run person. Returns ``[{file, file_name, text, pages, truncated}]``."""
	if params.get("from_record"):
		fdoc = _attachment_of_start(ctx)
	else:
		fdoc = _file_named(_reference(ctx, params))
	_may_read(fdoc)
	_not_a_report(fdoc)
	content = _bytes(fdoc)
	max_pages = params.get("max_pages") or MAX_PAGES
	max_chars = params.get("max_chars") or MAX_CHARS
	if _is_pdf(fdoc, content):
		raw, pages, cut_pages = _pdf_text(content, max_pages, max_chars)
	elif _ext(fdoc) in TEXT_EXT:
		# Cut before any per-character work: a character takes at most 4 bytes.
		raw, pages, cut_pages = content[: (max_chars + 1) * 4].decode("utf-8", "replace"), 1, False
	else:
		raise StepError("bad_type", _(BAD_TYPE))
	over = len(raw) > max_chars
	text = _clean(raw[:max_chars])
	if not text.strip():
		raise StepError("no_text", _(NO_TEXT))
	item = _fit(
		{
			"file": fdoc.name,
			"file_name": fdoc.file_name,
			"text": text,
			"pages": pages,
			"truncated": over or cut_pages,
		}
	)
	_say_cuts(ctx, pages, max_pages if cut_pages else None, len(item["text"]), over)
	return [item]


def _say_cuts(ctx, pages: int, max_pages: int | None, kept: int, over: bool) -> None:
	"""Say on the run result what was left out (``max_pages`` is None when no page was)."""
	from jarvis.agents.steps import plan

	if max_pages:
		plan.note(ctx.state, _(CUT_PAGES).format(max_pages, pages))
	if over:
		plan.note(ctx.state, _(CUT_CHARS).format(kept))


# Which file


def _reference(ctx: StepContext, params: dict) -> str:
	"""The File name or ``file_url`` the earlier step gave: ONE value, or the one item's key."""
	from jarvis.agents import step_registry
	from jarvis.agents.steps import START_KEY, STEPS_KEY, as_items

	# HIGH-1: text from outside never chooses the file (checked again here, with the real start).
	rows = ctx.state.get(STEPS_KEY) or []
	if step_registry.outside_fed(rows, params["input_from"], ctx.state.get(START_KEY)):
		raise StepError("outside_named", _(OUTSIDE_NAMED).format(ctx.step_no))
	value = ctx.resolve(params["input_from"])
	items = as_items(value)
	if not items:
		raise StepError("no_file", _(NO_FILE))
	if len(items) > 1:
		raise StepError("invalid_input", _(NOT_ONE).format(len(items)))
	item = items[0]
	if isinstance(item, dict):
		keys = [params["file_key"]] if params.get("file_key") else ["name", "file_url"]
		item = next((item[k] for k in keys if item.get(k)), None)
	# Outside text may hold this value: a plain string only, never echoed back.
	if not isinstance(item, str) or not item.strip() or len(item) > 2048:
		raise StepError("no_file", _(NO_FILE))
	return item.strip()


def _file_named(reference: str):
	"""The File for a name or a ``file_url``. Every failure is the one sentence ``NO_FILE``."""
	from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
	from jarvis.tools._file_source import resolve_file

	try:
		if reference.startswith("/"):
			return resolve_file(file_url=reference)
		return resolve_file(file_id=reference)
	except (PermissionDeniedError, InvalidArgumentError, frappe.PermissionError, frappe.DoesNotExistError):
		raise StepError("no_file", _(NO_FILE)) from None


def _attachment_of_start(ctx: StepContext):
	"""The first attachment of the started record that is a PDF or a text file. The record must be
	readable by the run person; a list the person may not see gives the same answer as no file."""
	start = ctx.state.get(CONTEXT) or {}
	doctype, name = start.get("doctype"), start.get("docname")
	if not (isinstance(doctype, str) and doctype and isinstance(name, str) and name):
		raise StepError("no_record", _(NO_RECORD))
	try:
		if not frappe.has_permission(doctype, "read", doc=name):
			raise StepError("no_file", _(NO_FILE))
		found = frappe.get_list(
			"File",
			filters={"attached_to_doctype": doctype, "attached_to_name": name, "is_folder": 0},
			fields=["name", "file_name"],
			order_by="creation asc",
			limit_page_length=LOOK_AT,
		)
	except (frappe.PermissionError, frappe.DoesNotExistError):
		raise StepError("no_file", _(NO_FILE)) from None
	for row in found:
		ext = (row.file_name or "").rsplit(".", 1)[-1].lower()
		if ext in (*PDF_EXT, *TEXT_EXT):
			return frappe.get_cached_doc("File", row.name)
	raise StepError("no_file", _(NO_FILE))


def _may_read(fdoc) -> None:
	"""File read permission AND read permission on the record the file hangs on."""
	try:
		allowed = frappe.has_permission("File", "read", doc=fdoc.name)
		if allowed and fdoc.attached_to_doctype and fdoc.attached_to_name:
			allowed = frappe.has_permission(fdoc.attached_to_doctype, "read", doc=fdoc.attached_to_name)
	except Exception:
		allowed = False
	if not allowed:
		raise StepError("no_file", _(NO_FILE))


def _not_a_report(fdoc) -> None:
	"""A stored prepared report has its own reader and permission path: never decoded here."""
	from jarvis.tools._file_source import prepared_handoff

	try:
		handoff = prepared_handoff(fdoc)
	except Exception:
		handoff = True
	if handoff is not None:
		raise StepError("no_file", _(NO_FILE))


# The text


def _bytes(fdoc) -> bytes:
	from frappe.utils.file_manager import get_max_file_size

	from jarvis.exceptions import InvalidArgumentError
	from jarvis.tools._file_source import MAX_BYTES, FileCapacityError, read_bounded

	# The same size a person may upload in chat, and never more than the scanner reads.
	limit = min(MAX_BYTES, int(get_max_file_size()))
	try:
		return read_bounded(fdoc, limit)
	except FileCapacityError:
		raise StepError("too_big", _(TOO_BIG)) from None
	except (InvalidArgumentError, frappe.ValidationError, OSError):
		raise StepError("no_file", _(NO_FILE)) from None


def _ext(fdoc) -> str:
	name = fdoc.file_name or ""
	return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _is_pdf(fdoc, content: bytes) -> bool:
	return _ext(fdoc) in PDF_EXT or content[:5] == b"%PDF-"


def _pdf_text(content: bytes, max_pages: int, max_chars: int) -> tuple[str, int, bool]:
	"""``(text cut to max_chars + 1, page count, cut by pages)``: read in the scanner's child process
	(wall-time limit), a window at a time, stopping at ``max_pages`` or ``max_chars``. A timeout or
	a resource error is ``TOO_BIG``; a file the scanner cannot parse is ``BAD_TYPE``."""
	import time

	from jarvis.exceptions import InvalidArgumentError
	from jarvis.tools._file_scan_process import scan_file
	from jarvis.tools._file_scan_worker import RESOURCE_ERROR

	parts: list[str] = []
	size, total, cursor = 0, 0, None
	started = time.monotonic()
	for _window in range(MAX_WINDOWS):
		try:
			scan = scan_file(content, "file.pdf", None, cursor)
		except InvalidArgumentError as error:
			message = str(error)
			if message == RESOURCE_ERROR:
				raise StepError("too_big", _(TOO_BIG)) from None
			if "encrypted" in message.lower():
				raise StepError("locked", _(LOCKED)) from None
			raise StepError("bad_type", _(BAD_TYPE)) from None
		except Exception:
			raise StepError("bad_type", _(BAD_TYPE)) from None
		total = int((scan.get("source") or {}).get("pages_total") or total)
		for record in scan.get("records") or []:
			if int(record.get("page") or 0) > max_pages:
				return _joined(parts, max_chars), total, True
			part = record.get("text") or record.get("fragment") or ""
			parts.append(part)
			size += len(part)
		cursor = scan.get("next_cursor")
		if cursor is None or size > max_chars or time.monotonic() - started > MAX_WAIT_S:
			break
		if int(str(cursor).split(":")[1]) > max_pages:
			break
	return _joined(parts, max_chars), total, total > max_pages


def _joined(parts: list[str], max_chars: int) -> str:
	return "\n\n".join(parts)[: max_chars + 1]


def _clean(text: str) -> str:
	"""No NUL or other control character, no lone surrogate (it would not encode)."""
	text = text.encode("utf-8", "replace").decode("utf-8")
	return "".join(c for c in text if c in "\n\t" or ord(c) >= 32)


def _fit(item: dict) -> dict:
	"""``item`` with its text cut until it fits under ``MAX_OUTPUT_BYTES`` (measured as the runner
	does: escaped text, so a non-English text counts more per character)."""
	while len(dumps(item).encode()) > MAX_OUTPUT_BYTES and item["text"]:
		item = {**item, "text": item["text"][: int(len(item["text"]) * 0.8)], "truncated": True}
	return item
