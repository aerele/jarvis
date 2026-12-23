"""Index (streaming, recovering) on Jarvis Chat Message.

``admission._legacy_streaming_count`` runs on every Send while the shard lock is held. Without
this index it grouped every assistant row: about 1 s at 2M messages, 10 s on sites without
``role_conv_seq``, while the pump waited on the lock.
Upgraded sites get the index here; fresh installs get it from ``on_doctype_update``.
``add_index`` is a no-op when the index exists. ADD INDEX runs in place but waits on a
metadata lock, so a long open transaction on a big message table can stall chat during migrate.
"""

import frappe

from jarvis.jarvis.doctype.jarvis_chat_message.jarvis_chat_message import on_doctype_update


def execute():
	if not frappe.db.table_exists("Jarvis Chat Message"):
		return
	on_doctype_update()
