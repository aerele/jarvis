"""Jarvis Work Part: one part of a person's daily ERP work, as the document flow it follows.

Two kinds (M-160):
- ``personal``: her own facts (who does each step, approver, evidence). Only she reads it.
- ``generic``: person-free (no who, approver or evidence). A shared agent may link only these, and
  the people who may use that agent may read it.

The flow itself is the site's own Frappe Workflow, or docstatus when the DocType has none (M-157,
M-160); this row keeps only the person's overlay per transition."""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Work Part"
LINK_TABLE = "Jarvis User Agent Work Part"
AGENT = "Jarvis User Agent"


class JarvisWorkPart(NotRenamable, Document):
	def validate(self):
		self._validate_key()
		if self.kind == "generic":
			self._validate_generic()
		if self.flow_source == "workflow" and not self.workflow:
			frappe.throw(_("Say which Workflow this work part follows."))

	def on_update(self):
		"""D-9: an agent's AGENTS.md lists its linked work parts, so a change re-pushes those agents."""
		# system context: the link rows of this part; the push itself is the agents' own sync
		agents = frappe.get_all(
			LINK_TABLE, filters={"work_part": self.name, "parenttype": AGENT}, pluck="parent"
		)
		if not agents:
			return
		for agent in set(agents):
			frappe.db.set_value(AGENT, agent, "sync_status", "Pending", update_modified=False)
		from jarvis.chat import user_agent_sync

		user_agent_sync.request_sync()

	def _validate_key(self):
		taken = frappe.db.exists(
			DOCTYPE, {"person": self.person, "part_key": self.part_key, "name": ("!=", self.name or "")}
		)
		if taken:
			frappe.throw(_("You already have a work part with the key {0}.").format(self.part_key))

	def _validate_generic(self):
		"""A generic work part carries no person's facts, so a shared agent can use it."""
		if self.evidence_json and self.evidence_json not in ("{}", "null"):
			frappe.throw(_("A generic work part cannot hold activity evidence."))
		for row in self.transitions or []:
			if row.who or row.approver:
				frappe.throw(_("A generic work part cannot name who does a step or who approves it."))


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List reads: the author's own rows only, System Manager included. People a shared agent
	is shared with read its generic rows through ``has_permission`` and the agent API, never a list."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`person` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""The author: every ptype. Anyone else: read of a GENERIC row that an agent they may use links."""
	from jarvis.permissions import person_only

	user = user or frappe.session.user
	if person_only(doc.get("person"), user):
		return True
	if ptype != "read" or doc.get("kind") != "generic":
		return False
	return linked_by_usable_agent(doc.get("name"), doc.get("person"), user)


def linked_by_usable_agent(work_part: str, person: str, user: str) -> bool:
	"""Only an agent OWNED by the work part's author counts, so nobody gains read of another
	person's work part by linking it to an agent of their own."""
	from jarvis.agents import access

	# system context: the owner filter and may_use below are the gate
	agents = frappe.get_all(LINK_TABLE, filters={"work_part": work_part, "parenttype": AGENT}, pluck="parent")
	if not agents:
		return False
	owned = frappe.get_all(AGENT, filters={"name": ("in", list(set(agents))), "owner": person}, pluck="name")
	return any(access.may_use(agent, user) for agent in owned)


def on_doctype_update():
	"""One key per person. ``add_unique`` no-ops when the index is already there."""
	frappe.db.add_unique(DOCTYPE, ["person", "part_key"], constraint_name="person_key")
