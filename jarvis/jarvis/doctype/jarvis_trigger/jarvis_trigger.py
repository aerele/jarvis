"""Jarvis Trigger DocType controller.

A trigger attaches an action to a doc event on a target doctype: either a
deterministic sandboxed Python script (materialized as a MANAGED, always-
disabled Server Script that ``jarvis.triggers.engine`` dispatches itself) or a
background LLM evaluation. All user-facing validation lives here so it runs on
every insert/save whether the write came from the SPA API, the Desk, chat's
doc tools, or a test — mirroring ``Jarvis Macro``.

Managed Server Script contract:
  * name = "jarvis-trigger-" + trigger row-name; linked back via
    ``server_script`` (read_only — controller-owned).
  * ALWAYS ``disabled = 1``: core's server_script_map must skip it, the
    engine calls ``execute_doc`` itself so it fires exactly once (and only
    while the trigger is enabled).
  * Deleted when the action switches Script -> LLM and on trigger trash.
"""

import hashlib

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint
from frappe.utils.safe_exec import is_safe_exec_enabled

from jarvis.intake import guards
from jarvis.intake import spec as intake_spec
from jarvis.intake.capture import clear_intake_cache
from jarvis.permissions import NotRenamable
from jarvis.tools._sandbox_attrs import capped, unsafe_attribute_errors
from jarvis.triggers.engine import (
	LLM_EVENTS,
	SCRIPT_EVENT_MAP,
	SUPPORTED_EVENTS,
	clear_cache,
	eval_context,
	split_events,
	trigger_events,
)

MAX_NAME_LEN = 140
MAX_LLM_INSTRUCTION_LEN = 4000
MAX_LLM_DAILY_CAP = 2000
DEFAULT_LLM_DAILY_CAP = 100

MANAGED_SCRIPT_PREFIX = "jarvis-trigger-"

# Doctypes a trigger may never target. Blocking or LLM-taxing these would hit
# framework plumbing that writes constantly during NORMAL usage (uploads,
# logins, notifications, the email pipeline), so a single admin mistake — a
# `validate` throw on File, say — would break a core daily workflow for every
# user. The set is: our own trigger/log/chat doctypes (self-loops + feedback
# storms), the managed-artifact doctype (Server Script), and a curated list of
# high-churn / auth-path core doctypes. frappe's own ``log_types`` are folded
# in at module load so the list tracks the framework (Version, Access Log,
# View Log, Activity Log, Notification Log, Email Queue, DocShare, … ).
_JARVIS_DENY = {
	"Jarvis Trigger",
	"Jarvis Trigger Activity",
	"Server Script",
	"Webhook Request Log",
	"Jarvis Conversation",
	"Jarvis Chat Message",
	# Private WhatsApp messages, and who is linked to which number.
	"Jarvis WhatsApp Inbound",
	"Jarvis WhatsApp User",
	# Audit rows: a trigger on them would amplify, since each fire's own reads
	# insert more Activity Event rows (and its writes more Agent Write rows).
	"Jarvis Activity Event",
	"Jarvis Activity Daily",
	"Jarvis Agent Write",
}
# High-churn / auth-path core doctypes not necessarily in log_types. File fires
# on every attachment; the User/session/notification/email doctypes fire on the
# login and notification paths that every request depends on.
_CORE_PLUMBING_DENY = {
	"File",
	"User",
	"Sessions",
	"Deleted Document",
	"Route History",
	"Notification Log",
	"Notification Settings",
	"Email Queue",
	"Email Queue Recipient",
	"Comment",
	"Communication",
	"Prepared Report",
	"Scheduled Job Log",
	"Webhook Request Log",
}


def _denylisted_doctypes() -> frozenset:
	"""Our deny set + a curated core set + frappe's canonical ``log_types``.
	Resolved lazily so the framework list is authoritative and version-tracked."""
	try:
		from frappe.model import log_types
	except Exception:
		log_types = ()
	return frozenset(_JARVIS_DENY | _CORE_PLUMBING_DENY | set(log_types))


# Materialized once at import for the common membership test; the helper above
# stays available for tests that want to assert the composition.
DENYLISTED_DOCTYPES = _denylisted_doctypes()


def _normalize(text) -> str:
	"""Strip and collapse whitespace so cosmetic condition edits still match."""
	return " ".join((text or "").split())


def _body_hash(trigger) -> str:
	"""Hash of the action body: script text for Script, instruction for LLM."""
	text = trigger.script_body if trigger.action_type == "Script" else trigger.llm_instruction
	return hashlib.sha256((text or "").strip().encode()).hexdigest()


_STATUS_FIELD_TYPES = ("Data", "Small Text")


class JarvisTrigger(NotRenamable, Document):
	def validate(self):
		self._validate_name()
		if self.action_type == "Intake":
			# Intake never fires through doc events, so none of the event, condition,
			# script or duplicate checks apply to it.
			self._validate_intake()
			self._guard_server_script_link()
			self._guard_owner_immutable()
			return
		self._validate_target_doctype()
		self._normalize_events()
		self._validate_event_action()
		self._validate_condition()
		if self.action_type == "Script":
			self._validate_script()
		else:
			self._validate_llm()
		self._guard_server_script_link()
		self._guard_owner_immutable()
		self._guard_lookup_authority()
		self.check_duplicates()

	def check_duplicates(self):
		"""Triggers are site-wide: every enabled row enters the dispatch map, so
		two identical rows fire twice (#816). Refuse a new/edited/re-enabled
		trigger when another ENABLED one has the same target, a shared event (#825:
		triggers can have several), normalized condition, action type and action
		body. A match that differs only in
		action type is allowed with an orange warning: ``msgprint`` on the
		Desk/API path and ``flags.duplicate_warning`` (surfaced as ``warning`` by
		``triggers_api.create_trigger`` / ``update_trigger``)."""
		self.flags.duplicate_warning = None
		if not cint(self.enabled):
			return
		# System context on purpose: triggers are site-wide, so a
		# permission-filtered read would miss another user's duplicate row.
		rows = frappe.get_all(
			"Jarvis Trigger",
			filters={
				"name": ["!=", self.name or ""],
				"enabled": 1,
				"target_doctype": self.target_doctype,
			},
			fields=[
				"name",
				"trigger_name",
				"doc_event",
				"doc_events",
				"condition",
				"action_type",
				"script_body",
				"llm_instruction",
			],
		)
		events = set(self.events())
		condition = _normalize(self.condition)
		body = _body_hash(self)
		cross_type = None
		for row in rows:
			if not events & set(trigger_events(row.doc_events, row.doc_event)):
				continue
			if _normalize(row.condition) != condition:
				continue
			if row.action_type != self.action_type:
				cross_type = cross_type or row
			elif _body_hash(row) == body:
				self._throw_duplicate(row)
		if cross_type:
			self._warn_cross_type(cross_type)

	def _throw_duplicate(self, row):
		if frappe.has_permission("Jarvis Trigger", "read", doc=row.name):
			msg = _(
				"An enabled trigger with the same DocType, event, condition and action already exists: "
				"'{0}'. Edit or disable it instead of creating a duplicate."
			).format(row.trigger_name)
		else:
			msg = _("An enabled trigger with the same DocType, event, condition and action already exists.")
		frappe.throw(msg, frappe.ValidationError)

	def _warn_cross_type(self, row):
		if frappe.has_permission("Jarvis Trigger", "read", doc=row.name):
			who = _("'{0}' ({1} action)").format(row.trigger_name, row.action_type)
		else:
			who = _("another trigger ({0} action)").format(row.action_type)
		msg = _(
			"Heads up: {0} already runs on the same DocType, event and condition. "
			"Both will fire on each matching save."
		).format(who)
		self.flags.duplicate_warning = msg
		frappe.msgprint(msg, indicator="orange", alert=False)

	def _guard_owner_immutable(self):
		"""``owner`` decides whose permissions lookups read with. Frappe already
		treats ``owner`` as a constant on save (CannotChangeConstantError, for
		every user); this guard is defense in depth for paths that bypass that
		check, and gives non-Administrators a clearer message. Only
		Administrator may change it after insert."""
		before = None if self.is_new() else self.get_doc_before_save()
		if before and before.owner != self.owner and frappe.session.user != "Administrator":
			frappe.throw(_("Only Administrator can change a trigger's owner."), frappe.PermissionError)

	def _guard_lookup_authority(self):
		"""Lookups read with the trigger OWNER's permissions, so only the owner
		(or Administrator) may turn them on or change what they act on. Any other
		manager editing the instruction, target, event, condition or action of a
		lookup-enabled trigger, or switching lookups on, would borrow the owner's
		access. Turning lookups off and enabling/disabling stay open to every
		manager. Covers the SPA API, Desk and the agent's tools alike."""
		if self.action_type != "LLM" or not cint(self.llm_allow_lookups):
			return
		before = None if self.is_new() else self.get_doc_before_save()
		# The STORED owner (owner changes are blocked above), never an edited value.
		owner = before.owner if before else self.owner
		if frappe.session.user in (owner, "Administrator"):
			return
		if before and cint(before.llm_allow_lookups) and before.action_type == "LLM":
			watched = (
				"llm_instruction",
				"target_doctype",
				"doc_event",
				"doc_events",
				"condition",
				"action_type",
			)
			if not any(self.has_value_changed(f) for f in watched):
				return
		frappe.throw(
			_("Only the trigger's owner can turn on or change read-only lookups."),
			frappe.PermissionError,
		)

	def _managed_script_name(self) -> str | None:
		"""The managed Server Script's name for this trigger. ``self.name`` is
		assigned by ``set_new_name`` before ``validate`` on insert, so it is
		available here for both insert and update."""
		return f"{MANAGED_SCRIPT_PREFIX}{self.name}" if self.name else None

	def _guard_server_script_link(self):
		"""``server_script`` is controller-owned: it must only ever name THIS
		trigger's managed, always-disabled Server Script.

		``read_only`` on the field is a UI-only flag — a raw REST PUT,
		``frappe.client.set_value``, or the chat ``create_doc`` tool can still
		set it server-side. Left unchecked, ``_sync_server_script`` would
		``save(ignore_permissions=True)`` over — and ``_delete_server_script``
		would ``delete_doc(ignore_permissions=True)`` — an ARBITRARY Server
		Script the author named, escalating a Jarvis Admin (who lacks Script
		Manager) into overwrite/delete of any script on the site, including
		permission-query scripts. Reject any foreign value: force it to the
		managed name (or clear it; the sync recreates it)."""
		managed = self._managed_script_name()
		if self.server_script and self.server_script != managed:
			self.server_script = None

	def on_update(self):
		self._sync_server_script()
		self._notify_changed()

	def on_trash(self):
		self._delete_server_script(clear_link=False)
		self._notify_changed()

	# ------------------------------------------------------------------ #
	# validate
	# ------------------------------------------------------------------ #
	def _validate_name(self):
		self.trigger_name = (self.trigger_name or "").strip()
		if not self.trigger_name:
			frappe.throw(_("Trigger name is required."))
		if len(self.trigger_name) > MAX_NAME_LEN:
			frappe.throw(_("Trigger name must be at most {0} characters.").format(MAX_NAME_LEN))

	def _validate_target_doctype(self):
		if not self.target_doctype:
			frappe.throw(_("The record type is missing. Pick an existing record type from the list."))
		self._check_doctype_usable(self.target_doctype)

	def _check_doctype_usable(self, doctype, intake=False):
		"""One gate for every doctype a trigger touches (event target, intake
		target, intake record): exists, not Single, not a child table, not on the
		denylist. ``intake`` only changes the wording."""
		row = frappe.db.get_value("DocType", doctype, ["issingle", "istable"], as_dict=True)
		if not row:
			frappe.throw(
				_(
					"The record type {0} does not exist in your ERP. Pick an existing record type from the list."
				).format(doctype)
			)
		if cint(row.issingle):
			frappe.throw(
				_("{0} has only one record, so a trigger cannot watch it. Pick another record type.").format(
					doctype
				)
				if not intake
				else _("{0} has only one record, so intake cannot use it. Pick another record type.").format(
					doctype
				)
			)
		if cint(row.istable):
			frappe.throw(
				_(
					"{0} is a part of another record, so a trigger cannot watch it. "
					"Pick the main record type instead."
				).format(doctype)
				if not intake
				else _(
					"{0} is a part of another record, so intake cannot use it. Pick the main record type instead."
				).format(doctype)
			)
		if doctype in DENYLISTED_DOCTYPES:
			frappe.throw(
				_(
					"{0} is used only inside the system, so a trigger cannot watch it. Pick another record type."
				).format(doctype)
				if not intake
				else _(
					"{0} is used only inside the system, so intake cannot use it. Pick another record type."
				).format(doctype)
			)
		if intake and guards.refused_doctype(doctype):
			# Drafts of config and access doctypes are live records, not drafts.
			frappe.throw(_("Intake cannot use '{0}'. It holds access or configuration.").format(doctype))

	def _normalize_events(self):
		"""A trigger can run on several doc events (#825). ``doc_events`` holds all
		of them, one per line in UI order; ``doc_event`` is kept as the first, so
		the list filter, sort and older callers still read one event.

		Callers that only know ``doc_event`` keep working: on insert a blank
		``doc_events`` becomes ``doc_event``, and a later edit of ``doc_event`` alone
		(the Desk select, an old API payload) swaps the event it replaces."""
		before = None if self.is_new() else self.get_doc_before_save()
		events = split_events(self.doc_events)
		if before and self.doc_event != before.doc_event:
			if events == split_events(before.doc_events):
				events = [self.doc_event if e == before.doc_event else e for e in events]
				if self.doc_event not in events:
					events = [self.doc_event]
		if not events and self.doc_event:
			events = [self.doc_event]
		if not events:
			frappe.throw(_("Pick at least one doc event."))
		unknown = [e for e in events if e not in SUPPORTED_EVENTS]
		if unknown:
			frappe.throw(_("Unsupported doc event: {0}").format(", ".join(unknown)))
		events = trigger_events(events)
		self.doc_events = "\n".join(events)
		self.doc_event = events[0]

	def events(self) -> list[str]:
		"""Every event this trigger runs on, in UI order."""
		return trigger_events(self.doc_events, self.doc_event)

	def _validate_event_action(self):
		if self.action_type not in ("Script", "LLM"):
			frappe.throw(_("Action type must be Script or LLM."))
		in_txn = [e for e in self.events() if e not in LLM_EVENTS]
		if self.action_type == "LLM" and in_txn:
			frappe.throw(
				_(
					"AI actions run after saving, but '{0}' happens during the save. "
					"Pick an event like After Save, or choose a script action instead."
				).format("', '".join(in_txn))
			)

	def _validate_intake(self):
		if self.intake_source not in ("Folder", "Record"):
			frappe.throw(_("Pick where the documents come from: a folder or a record."))
		if self.intake_source == "Folder":
			self._validate_intake_folder()
		else:
			self._validate_intake_record()
		if not self.intake_target_doctype:
			frappe.throw(
				_("The record type for the drafts is missing. Pick an existing record type from the list.")
			)
		self._check_doctype_usable(self.intake_target_doctype, intake=True)
		intake_spec.validate(intake_spec.load(self))
		self._check_intake_duplicates()
		if self.intake_source == "Record":
			self._check_intake_loops()

	def check_enabled_duplicates(self):
		"""The duplicate guard that fits this rule's kind, for callers that arm a
		stored row without ``validate`` (the quick enable toggle)."""
		if self.action_type == "Intake":
			self._check_intake_duplicates()
			if self.intake_source == "Record":
				self._check_intake_loops()
		else:
			self.check_duplicates()

	def _check_intake_duplicates(self):
		"""Two enabled rules reading the same source into the same DocType would
		create two drafts per upload."""
		if not cint(self.enabled):
			return
		by_source = {"Folder": "intake_folder", "Record": "intake_record_doctype"}[self.intake_source]
		# System context on purpose: rules are site-wide, so a permission-filtered
		# read would miss another user's duplicate.
		# The key is the source and the target only: "Run when" is not part of it, because a
		# "File attached" rule and an "On Submit" rule would read the same file twice.
		duplicate = frappe.get_all(
			"Jarvis Trigger",
			filters={
				"name": ["!=", self.name or ""],
				"enabled": 1,
				"action_type": "Intake",
				"intake_source": self.intake_source,
				by_source: self.get(by_source),
				"intake_target_doctype": self.intake_target_doctype,
			},
			limit=1,
			pluck="name",
		)
		if duplicate:
			frappe.throw(
				_("Another enabled intake rule already creates {0} from {1}.").format(
					self.intake_target_doctype, self.get(by_source)
				),
				frappe.ValidationError,
			)

	def _check_intake_loops(self):
		"""A draft gets the source file attached, so a draft of the watched DocType (or of
		a DocType another rule watches back) would queue the same photo again."""
		record, target = self.intake_record_doctype, self.intake_target_doctype
		if record == target:
			frappe.throw(
				_(
					"Saving a draft of {0} would start this rule again, over and over. "
					"Pick a different record type for the drafts."
				).format(record)
			)
		if not cint(self.enabled):
			return
		# System context: rules are site-wide.
		edges: dict[str, set[str]] = {}
		for rule in frappe.get_all(
			"Jarvis Trigger",
			filters={
				"name": ["!=", self.name or ""],
				"enabled": 1,
				"action_type": "Intake",
				"intake_source": "Record",
			},
			fields=["name", "intake_record_doctype", "intake_target_doctype"],
		):
			edges.setdefault(rule.intake_record_doctype, set()).add(rule.intake_target_doctype)
		# Drafts of ``target`` feed the rules watching it, and so on: reaching ``record``
		# again, directly or through any number of rules, is a loop.
		seen, queue = set(), [target]
		while queue:
			current = queue.pop()
			if current == record:
				frappe.throw(
					_("The enabled rules would feed each other: {0} leads back to {1}.").format(
						target, record
					)
				)
			if current in seen:
				continue
			seen.add(current)
			queue.extend(edges.get(current, ()))

	def _validate_intake_folder(self):
		path = (self.intake_folder or "").strip().strip("/")
		if not path or not frappe.db.exists("File", {"name": path, "is_folder": 1}):
			frappe.throw(_("Folder '{0}' does not exist in Files.").format(path))
		self.intake_folder = path

	def _validate_intake_record(self):
		doctype = self.intake_record_doctype
		if not doctype:
			frappe.throw(_("The record type is missing. Pick an existing record type from the list."))
		self._check_doctype_usable(doctype, intake=True)
		meta = frappe.get_meta(doctype)
		for fieldname in (self.intake_status_field, self.intake_link_field):
			if fieldname and not meta.has_field(fieldname):
				frappe.throw(_("Field '{0}' does not exist on {1}.").format(fieldname, doctype))
		# The write-back is a plain DB write, but the value must still fit what the field
		# is: a Select would refuse "Needs Review", a Link to another doctype a draft name.
		# A standard column (owner, name) has no field row, so it is refused here too.
		status = self.intake_status_field
		if status and getattr(meta.get_field(status), "fieldtype", None) not in _STATUS_FIELD_TYPES:
			frappe.throw(_("Status field '{0}' must be a Data or Small Text field.").format(status))
		link = self.intake_link_field
		df = meta.get_field(link) if link else None
		if link and not (
			df
			and (
				df.fieldtype in ("Data", "Dynamic Link")
				or (df.fieldtype == "Link" and df.options == self.intake_target_doctype)
			)
		):
			frappe.throw(
				_("Link field '{0}' must be a Data field, a Dynamic Link, or a Link to {1}.").format(
					self.intake_link_field, self.intake_target_doctype
				)
			)

	def _validate_condition(self):
		self.condition = (self.condition or "").strip()
		if not self.condition:
			return
		# Before the evaluation below: a short-circuiting condition never reaches
		# the blocked attribute on a blank doc, yet fails on every real fire.
		if self._unsafe_check_due("condition"):
			self.check_unsafe_attributes(("condition",))
		# Same check as frappe Webhook.validate_condition: compile + evaluate
		# against an empty doc of the target doctype with the webhook context.
		temp_doc = frappe.new_doc(self.target_doctype)
		try:
			frappe.safe_eval(self.condition, eval_locals=eval_context(temp_doc))
		except TypeError:
			# The condition COMPILES but a comparison errored on the blank doc —
			# almost always a numeric/currency field that is None on an empty
			# doc, e.g. ``doc.grand_total > 100000`` (None > int -> TypeError).
			# A real fired document always has the field populated, so this is
			# NOT an authoring error; accept it. (A genuinely broken condition
			# still fails open to a Failed activity at fire time.) SyntaxError,
			# NameError (e.g. using ``frappe``), and AttributeError (a typo'd
			# fieldname) fall through to the throw below and are still rejected.
			pass
		except Exception as e:
			frappe.throw(
				_("The condition has a mistake, so it was not saved. Fix it, then save. Details: {0}").format(
					str(e)
				)
			)

	def _unsafe_check_due(self, field: str) -> bool:
		"""Whether the sandbox-attribute check must run on ``field`` for this save.

		It runs for a new trigger, when the code or the action type changed, and
		when the trigger is being turned on. A stored body or condition that was
		saved before the check existed therefore stays editable and can be turned
		off, but it cannot be turned back on while it would fail at run time."""
		return bool(
			self.is_new()
			or self.has_value_changed(field)
			or self.has_value_changed("action_type")
			or (self.has_value_changed("enabled") and cint(self.enabled))
		)

	def check_unsafe_attributes(self, fields=("condition", "script_body")):
		"""Refuse code that reads an attribute the server-script sandbox blocks
		(for example ``"..".format(..)``), which would fail on every fire.

		One method for save (``validate``) and for the enable toggle
		(``triggers_api.set_trigger_enabled``). ``condition`` is checked for every
		action type (as an expression); ``script_body`` only for a Script action
		(as a script). A UX pre-check: the sandbox still enforces at run time."""
		for field in fields:
			if field == "condition":
				code, mode = (self.condition or "").strip(), "eval"
				lead_in, title = _("The condition has a mistake:"), _("Condition cannot run")
			elif field == "script_body":
				if self.action_type != "Script":
					continue  # leftover body of a non-Script trigger is not code
				code, mode = self.script_body or "", "exec"
				lead_in = _("The script uses an attribute that the sandbox blocks:")
				title = _("Script cannot run")
			else:
				raise ValueError(f"check_unsafe_attributes: unknown field {field!r}")
			errors = unsafe_attribute_errors(code, mode=mode) if code else []
			if not errors:
				continue
			# Never the code itself, only where the refusal came from. A debug/dev-level
			# trace: dropped at production log levels, so not an operator signal.
			try:
				frappe.logger("jarvis").info("unsafe-attr refusal doctype=%s path=%s", self.doctype, field)
			except Exception:
				pass
			frappe.throw(lead_in + " <br>" + "; <br>".join(capped(errors)), title=title)

	def _require_script_authoring_rights(self):
		"""A Script action materializes a managed Server Script that runs with full
		server-script globals on other users' saves, so authoring one must need the
		same rights as authoring a Server Script directly.

		Core gates Server Script authoring behind ``only_for("Script Manager")``
		plus the Server Script DocType create permission (System Manager). The
		managed sync writes with ``ignore_permissions`` / ``ignore_validate``, which
		would skip that gate and let a Jarvis Admin (who holds neither) run
		arbitrary server-side code, i.e. become System Manager where
		``server_script_enabled`` is on. Re-impose the gate here.

		Skipped for system / programmatic saves (``ignore_permissions``): patches,
		the scheduler and fixtures manage these rows without a user in context,
		exactly as core's own permission checks are skipped there."""
		if self.flags.ignore_permissions or frappe.session.user == "Administrator":
			return
		if "Script Manager" not in frappe.get_roles() or not frappe.has_permission(
			"Server Script", ptype="create"
		):
			frappe.throw(
				_(
					"Your role cannot create scripts, so this script action was refused. Use an AI action, "
					"or ask your workspace admin to set up the script action."
				),
				frappe.PermissionError,
			)

	def _validate_script(self):
		self._require_script_authoring_rights()
		if not (self.script_body or "").strip():
			frappe.throw(_("Script body is required for a Script action."))
		if not is_safe_exec_enabled():
			frappe.throw(
				_(
					"Scripts are turned off in your ERP. AI actions still work. Choose an AI action, "
					"or ask your workspace admin to turn on server scripts."
				)
			)
		from frappe.utils.safe_exec import FrappeTransformer
		from RestrictedPython import compile_restricted

		try:
			compile_restricted(self.script_body, policy=FrappeTransformer)
		except Exception as e:
			# Frappe core only msgprint-warns on Server Script compile errors;
			# a trigger script that cannot compile can never run, so throw.
			frappe.throw(
				_("The script has a mistake, so it was not saved. Fix it, then save. Details: {0}").format(
					str(e)
				)
			)
		if self._unsafe_check_due("script_body"):
			self.check_unsafe_attributes(("script_body",))

	def _validate_llm(self):
		instruction = (self.llm_instruction or "").strip()
		if not instruction:
			frappe.throw(
				_("An AI action needs an instruction that says what to do. Type the instruction, then save.")
			)
		if len(instruction) > MAX_LLM_INSTRUCTION_LEN:
			frappe.throw(_("LLM instruction must be at most {0} characters.").format(MAX_LLM_INSTRUCTION_LEN))
		self.llm_instruction = instruction
		cap = cint(self.llm_daily_cap) or DEFAULT_LLM_DAILY_CAP
		self.llm_daily_cap = max(1, min(cap, MAX_LLM_DAILY_CAP))

	# ------------------------------------------------------------------ #
	# managed Server Script
	# ------------------------------------------------------------------ #
	def _sync_server_script(self):
		"""Materialize/refresh the managed Server Script (action Script) or
		remove it (action switched to LLM)."""
		if self.action_type != "Script":
			self._delete_server_script()
			return
		# Only ever act on THIS trigger's managed script name (belt-and-braces
		# with _guard_server_script_link: the sync must never touch a foreign
		# Server Script even if the link were somehow repointed).
		managed = self._managed_script_name()
		existing = managed if managed and frappe.db.exists("Server Script", managed) else None
		ss = frappe.get_doc("Server Script", existing) if existing else frappe.new_doc("Server Script")
		ss.update(
			{
				"script_type": "DocType Event",
				"reference_doctype": self.target_doctype,
				# One script serves every event of the trigger (#825): the engine
				# calls execute_doc itself on each, and core never runs it (disabled),
				# so this records the first event only.
				"doctype_event": SCRIPT_EVENT_MAP[self.doc_event],
				"script": self.script_body,
				# ALWAYS disabled: core's server_script_map skips disabled scripts,
				# so only jarvis.triggers.engine dispatches it (exactly once, and
				# only while the trigger is enabled).
				"disabled": 1,
			}
		)
		# Server Script.validate() is only_for("Script Manager"). Skipping validate
		# here is safe because _validate_script() has already enforced that same
		# authoring right (_require_script_authoring_rights) and compile-checked the
		# body (throwing where core only warns), so this managed write never grants
		# a capability the author does not already hold.
		ss.flags.ignore_validate = True
		if ss.is_new():
			ss.name = f"{MANAGED_SCRIPT_PREFIX}{self.name}"
			ss.insert(ignore_permissions=True)
		else:
			ss.save(ignore_permissions=True)
		if self.server_script != ss.name:
			self.db_set("server_script", ss.name, update_modified=False)

	def _delete_server_script(self, clear_link: bool = True):
		"""Delete the managed Server Script (ignore permissions/missing). The
		trigger's own Link is cleared FIRST so delete_doc's link check cannot
		block; on_trash skips the clear (the row is going away anyway).

		Only ever deletes THIS trigger's managed name — never whatever the
		``server_script`` Link happens to hold (defense against a repointed
		link, in concert with _guard_server_script_link)."""
		name = self._managed_script_name()
		if clear_link and self.server_script:
			self.db_set("server_script", None, update_modified=False)
		if name:
			frappe.delete_doc("Server Script", name, ignore_permissions=True, ignore_missing=True, force=True)

	# ------------------------------------------------------------------ #
	# cache + realtime
	# ------------------------------------------------------------------ #
	def notify_changed(self):
		"""Bust every registry built from enabled rows and nudge open tabs. Callers
		that change a row without ``save`` (db_set) go through here, so a new action
		type cannot be missed by them."""
		self._notify_changed()

	def _notify_changed(self):
		clear_cache()
		clear_intake_cache()
		# Best-effort nudge to the actor's own open tabs; other users pick the
		# change up on list refetch (a broadcast to every jarvis user would be
		# disproportionate for a settings-style doctype).
		try:
			from jarvis.chat.events import publish_to_user

			publish_to_user(frappe.session.user, {"kind": "trigger:changed"})
		except Exception:
			pass
