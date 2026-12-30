import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable, WrittenByServerOnly, is_system_manager


class JarvisWhatsAppInbound(WrittenByServerOnly, NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""A person lists only their own messages. System Manager may read all, for support."""
	user = user or frappe.session.user
	if is_system_manager(user):
		return ""
	return f"`tabJarvis WhatsApp Inbound`.`user` = {frappe.db.escape(user)}"


def has_permission(doc, ptype=None, user=None, **_) -> bool:
	user = user or frappe.session.user
	if ptype not in (None, "read", "select"):
		return False
	return is_system_manager(user) or doc.user == user
