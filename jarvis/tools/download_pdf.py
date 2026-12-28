"""Generate a PDF for a Frappe document via a print format and stash
it in the customer's File DocType so the chat surface can hand the
customer a download link.

The bundled Frappe handler (``frappe.utils.print_format.download_pdf``)
writes to ``frappe.local.response`` for an HTTP download cycle; that
shape doesn't compose with a JSON tool envelope. We call the underlying
``frappe.get_print(..., as_pdf=True)`` instead, then save the bytes via
``file_manager.save_file`` so the result is auth-gated through the same
File doctype the Desk attachments UI uses.

Permission contract: the user must have **read** permission on the
record (``frappe.has_permission(doctype, name, "read")``) AND **print**
permission on the doctype (Frappe's ``validate_print_permission``,
invoked inside ``get_print``). A user who can't read the record can't
PDF it; a user who can read but can't print (e.g. a Print Role gate)
gets a clean InvalidArgumentError instead of a stack trace.

The PDF is stored as a **private, unattached** File owned by the
requester, so only that user can open the returned URL. It is NOT
attached to the record: the PDF is rendered with the requester's
field-level (permlevel) access, and anyone who can read a record can read
its attachments, so an attached copy would hand hidden fields (e.g. a
permlevel-2 rate) to every reader of the record. Attaching is also a
write, which this read-only tool must not perform. ``attach_to_doc`` is
the explicit, write-gated step for that. The agent hands back
``file_url`` plus ``filename`` + ``size_bytes`` + a stable ``name``
(File doc id) so a follow-up call can attach the same file without
regenerating.
"""

import frappe

from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tools import require_doctype_and_name
from jarvis.tools._secret_guard import refuse_printed_secrets, refuse_secret_doctype


def download_pdf(
	doctype: str,
	name: str,
	print_format: str | None = None,
	letterhead: str | None = None,
	no_letterhead: bool = False,
	language: str | None = None,
) -> dict:
	"""Render ``doctype/name`` as a PDF via the named print format and
	store the bytes in a private, unattached File doc owned by the caller.

	Returns ``{file_url, filename, mime_type, size_bytes, name}`` where
	``name`` is the File doc id (so a follow-up attach_to_doc can reuse
	it instead of re-rendering).

	``doctype`` "File" (Amendments 31): no print; ``name`` is an existing File the caller may
	read (one attached to a record, or a file they keep), handed back in the same shape so a
	channel can send it as it is.
	"""
	if doctype == "File":
		return _existing_file(name)
	require_doctype_and_name(doctype, name)
	refuse_secret_doctype(doctype)

	if not frappe.db.exists(doctype, name):
		raise InvalidArgumentError(f"unknown {doctype}: {name}")

	if not frappe.has_permission(doctype, ptype="read", doc=name):
		raise PermissionDeniedError(f"no read permission on {doctype} {name}")
	refuse_printed_secrets(doctype)

	if print_format and not frappe.db.exists("Print Format", print_format):
		raise InvalidArgumentError(f"unknown Print Format: {print_format}")

	# frappe.get_print handles print permission internally + applies the
	# named language for translation-aware print formats.
	from frappe.utils.file_manager import save_file
	from frappe.utils.print_format import print_language

	with print_language(language):
		pdf_bytes = frappe.get_print(
			doctype,
			name,
			print_format=print_format,
			as_pdf=True,
			letterhead=letterhead,
			no_letterhead=bool(no_letterhead),
		)

	if not pdf_bytes:
		raise InvalidArgumentError(
			f"PDF generation for {doctype} {name} produced no content",
		)

	safe_name = name.replace(" ", "-").replace("/", "-")
	filename = f"{safe_name}.pdf"

	# Unattached (dt/dn None): owner-only, see the module docstring.
	file_doc = save_file(
		fname=filename,
		content=pdf_bytes,
		dt=None,
		dn=None,
		is_private=1,
	)

	return {
		"file_url": file_doc.file_url,
		"filename": file_doc.file_name,
		"title": name,  # clean title for the chat artifact card (no hash suffix)
		"mime_type": "application/pdf",
		"size_bytes": int(file_doc.file_size or len(pdf_bytes)),
		"name": file_doc.name,
	}


def _existing_file(file_id) -> dict:
	"""An existing File the caller may read, in ``download_pdf``'s shape. Never a folder, a
	prepared report's stored output (those are read with query_report), or a file of Jarvis's
	own records."""
	import mimetypes

	from jarvis.tools._file_source import MISSING, prepared_handoff, require_file_read, resolve_file

	if not isinstance(file_id, str) or not file_id.strip():
		raise InvalidArgumentError("name must be the File id of the file to send")
	doc = resolve_file(file_id=file_id.strip())
	if doc.is_folder or prepared_handoff(doc) is not None:
		raise PermissionDeniedError(MISSING)
	if str(doc.attached_to_doctype or "").startswith("Jarvis "):
		raise PermissionDeniedError(MISSING)
	require_file_read(doc)
	return {
		"file_url": doc.file_url,
		"filename": doc.file_name,
		"title": doc.file_name,
		"mime_type": mimetypes.guess_type(doc.file_name or "")[0] or "application/octet-stream",
		"size_bytes": int(doc.file_size or 0),
		"name": doc.name,
	}
