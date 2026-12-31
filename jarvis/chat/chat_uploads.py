"""A record that uses a chat upload in a row of a child table gets a File of its own.

A file sent in a chat is attached to the chat (``jarvis.chat.api._keep_uploads_with_chat``)
and is deleted with it. For an Attach field of the record itself, Frappe's
``attach_files_to_document`` already gives the record its own File on save, and the bytes
stay on disk while any File still has them. It does not read child tables, so a record
whose row points at the upload would lose the file with the chat.
"""

from __future__ import annotations

import frappe

CONVERSATION = "Jarvis Conversation"
_ATTACH_TYPES = ("Attach", "Attach Image")


def keep_with_record(doc, method=None) -> None:
	"""``doc_events "*"`` on_update and on_update_after_submit, as Frappe's own hook.

	No query for a record without a private file in a child row. Otherwise one indexed
	read on ``tabFile`` (by ``file_url``), and a second read and the insert only when a
	url is the saver's own chat upload. Like core, a File that cannot be made is logged
	and does not stop the save."""
	urls = _private_files_in_rows(doc)
	if not urls:
		return
	# get_all, both reads: the first is limited to the saver's own Files by the filter,
	# and a File of the record that a list permission rule hid would be made twice.
	uploads = frappe.get_all(
		"File",
		filters={
			"file_url": ["in", sorted(urls)],
			"attached_to_doctype": CONVERSATION,
			"owner": frappe.session.user,
			"is_private": 1,
		},
		pluck="file_url",
	)
	if not uploads:
		return
	has_own = frappe.get_all(
		"File",
		filters={
			"file_url": ["in", sorted(set(uploads))],
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
		},
		pluck="file_url",
	)
	for url in sorted(set(uploads) - set(has_own)):
		try:
			frappe.get_doc(
				doctype="File",
				file_url=url,
				attached_to_doctype=doc.doctype,
				attached_to_name=doc.name,
				folder="Home/Attachments",
				is_private=1,
			).insert(ignore_permissions=True)
		except frappe.QueryDeadlockError:
			# The database already rolled the whole save back: it must not look saved.
			raise
		except Exception:
			frappe.log_error(
				title="chat upload: no File made for the record",
				message=f"doctype={doc.doctype} document={doc.name} file_url={url}\n{frappe.get_traceback()}",
			)


def _private_files_in_rows(doc) -> set[str]:
	urls: set[str] = set()
	for table in doc.meta.get_table_fields():
		rows = doc.get(table.fieldname)
		if not rows:
			continue
		# A plain loop: meta.get("fields", filters) is several times slower, and this runs on every save.
		for df in frappe.get_meta(table.options).fields:
			if df.fieldtype not in _ATTACH_TYPES:
				continue
			for row in rows:
				value = row.get(df.fieldname)
				if isinstance(value, str) and value.startswith("/private/files/"):
					urls.add(value)
	return urls
