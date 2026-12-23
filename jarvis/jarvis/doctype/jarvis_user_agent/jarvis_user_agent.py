"""Jarvis User Agent: an agent one Jarvis user builds for their own work.

Every save surface (the Agents page, Desk, REST, a data import) goes through these
checks. The agent's tools never do: an agent must not widen its own tools or turn
on its own shell, so a write from inside a tool call is refused outright.
"""

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html

from jarvis.agents import card, contract, own_skills
from jarvis.chat import user_agents
from jarvis.permissions import NotRenamable

MAX_NAME = 140
MAX_DESCRIPTION = 1000
MAX_INSTRUCTIONS = 12000
MAX_PROMPT = 4000
VISIBILITY_PRIVATE = "Private"
VISIBILITY_SHARED = "Shared"
# Never a share target: these reach every user, or no real person.
_NEVER_SHARE = frozenset({"Guest", "All", "Administrator"})
# The site template stamp (templates design 2c): a display stamp only, written once when the
# builder makes the agent from a template (``flags.template_stamp`` on the insert), never after.
TEMPLATE_STAMP_FIELDS = ("template_id", "template_version")

# A change to one of these changes what the runtime holds, so it is pushed again.
SYNC_FIELDS = (
	"agent_name",
	"description",
	"instructions",
	"company_notes",
	"tools_json",
	"ability_level",
	"allow_shell",
	"enabled",
	"allow_browser",
	"browser_mode",
	"browser_sites",
	# Teamwork: whether the agent gets ask_agent follows these two.
	"teammates_mode",
	"teammates_json",
	"model_ref",
	"memory_enabled",
	"routines_enabled",
	"apps_enabled",
	"files_enabled",
	"web_enabled",
	"email_enabled",
	"telegram_enabled",
	"telegram_bot_token",
	"computer",
	"computer_in_routines",
	"computer_sites_mode",
)
ASKABLE_FIELDS = ("is_draft", "can_be_asked")
_SCHEDULE_FIELDS = (
	"enabled",
	"schedule_enabled",
	"schedule_frequency",
	"schedule_weekday",
	"schedule_day_of_month",
	"schedule_time",
)


class JarvisUserAgent(NotRenamable, Document):
	def before_insert(self):
		self.agent_id = user_agents.new_agent_id()
		self.sync_status = "Pending"

	def validate(self):
		self._refuse_tool_write()
		user_agents.require_enabled()
		self._validate_owner()
		self._validate_draft()
		self._validate_caps()
		self._validate_text()
		self._validate_name_unique()
		self._settle_level()
		self._validate_apps()
		self._validate_work_parts()
		self._validate_tools()
		self._validate_browser()
		self._validate_routines()
		self._validate_teammates()
		self._validate_computer()
		self._validate_runnable()
		self._validate_card()
		self._validate_telegram()
		self._validate_tests()
		self._validate_schedule()
		self._keep_server_fields()
		self._mark_pending()
		self._recompute_next_run()

	def _validate_work_parts(self):
		"""M-160: an agent links only its owner's own work parts (a template's generic parts are
		copied into the owner's store first), and a shared agent only generic ones. A name that does
		not exist is refused, never skipped."""
		names = {row.work_part for row in self.get("work_parts") or [] if row.work_part}
		if not names:
			return
		# system context: the owner and kind rules below decide
		rows = frappe.get_all(
			"Jarvis Work Part",
			filters={"name": ("in", list(names))},
			fields=["name", "person", "kind", "title"],
		)
		if len(rows) != len(names):
			frappe.throw(_("A work part on this agent does not exist."))
		for row in rows:
			if row.person != self.owner:
				frappe.throw(_("You can only add your own work parts."))
			if self.visibility == "Shared" and row.kind != "generic":
				frappe.throw(
					_("A shared agent can only use generic work parts. {0} is personal.").format(row.title)
				)

	def on_update(self):
		# Going live or "Can be asked" changes who the owner's OTHER agents may ask, and so whether
		# they get ask_agent: the whole set is pushed again, this row itself is not marked.
		if self._sync_changed() or any(self._changed(f) for f in ASKABLE_FIELDS):
			from jarvis.chat import user_agent_sync

			user_agent_sync.request_sync()
		from jarvis.agents import computer, computer_keep

		computer.safely(self._close_computers)
		# Amendments 30: a person who lost the agent loses their kept work folder with it,
		# whether or not a computer is open now.
		computer.safely(lambda: computer_keep.purge_unreachable(self.name))

	def _close_computers(self):
		"""Amendments 17: the computer, the agent switched off, or a share taken away ends
		the open computers of the people it concerns, at once."""
		before = self.get_doc_before_save()
		if not before or not frappe.db.exists(
			"Jarvis Computer Session", {"agent": self.name, "state": "ready"}
		):
			return
		from jarvis.agents import computer

		row = frappe._dict(name=self.name, owner=self.owner, enabled=self.enabled, visibility=self.visibility)
		# First the people who may no longer use the agent (unshared, or the agent switched off):
		# their computers close WITHOUT a final save (Amendments 30); the keep=True closes below
		# then only reach people who still may use it.
		computer.release_unreachable(row, "the agent is no longer shared with the person")
		if not cint(self.computer) or not cint(self.enabled):
			# The work folders are kept (final save): switching it back on brings them back.
			computer.close_all_for_agent(self.name, "the agent or its computer was switched off", keep=True)
			return
		if self._changed("computer_sites") or self._changed("computer_sites_mode"):
			# A computer holds the sites it was opened with: the next open gets the new ones.
			computer.close_all_for_agent(self.name, "the agent's list of sites changed", keep=True)

	def on_trash(self):
		self._refuse_tool_write()
		if frappe.session.user != self.owner and "System Manager" not in frappe.get_roles():
			frappe.throw(_("Only this agent's owner can delete it."), frappe.PermissionError)
		from jarvis.agents import memory

		# Everyone's memory of this agent goes with it (it would block the delete as a link).
		memory.delete_for_agent(self.name)
		from jarvis.agents import teamwork

		# Every ask this agent made or answered goes with it (the question and the answer are its work).
		teamwork.delete_for_agent(self.name)
		from jarvis.agents import agent_settings

		agent_settings.delete_for_agent(self.name)
		# A saved setup of the agent keeps its words but no longer names it (the link would block the delete).
		# system context: the person deleting is the owner, checked above.
		frappe.db.set_value("Jarvis Agent Setup", {"agent": self.name}, "agent", None, update_modified=False)
		from jarvis.agents import computer, site_logins

		# No saved login stays allowed for it (a link would block the delete); the logins stay.
		site_logins.delete_for_agent(self.name)

		# Every person's open computer with it closes; their computer log stays theirs.
		computer.safely(lambda: computer.close_all_for_agent(self.name, "the agent was deleted"))
		from jarvis.agents import computer_keep

		# Every person's kept work folder with it goes too (their files, deleted in the background).
		computer_keep.purge_safely(agent=self.name)

	def after_delete(self):
		from jarvis.chat import user_agent_sync

		# After the row is gone, so a refused delete (a link) leaves the threads alone.
		# A clean-up error is logged and never blocks the delete.
		user_agents.cleanup_deleted_agent(self.agent_id)
		from jarvis.agents import routine_offer

		routine_offer.forget_agent(self.name)
		user_agent_sync.request_sync()

	def _changed(self, field: str) -> bool:
		"""``has_value_changed`` that reads empty and NULL as the same value. True for
		every field on insert (there is no saved copy to compare with)."""
		before = self.get_doc_before_save()
		if not before:
			return True
		if not before.get(field) and not self.get(field):
			return False
		return self.has_value_changed(field)

	def _refuse_tool_write(self):
		from jarvis.tools.registry import in_tool_dispatch

		# The one exception: the root agent's save tools, after the person confirmed
		# the card (``jarvis.agents.builder.write_scope``).
		if in_tool_dispatch() and not frappe.flags.get("agent_builder_save"):
			frappe.throw(
				_("Agents can only be changed on the Agents page, not from a chat."), frappe.PermissionError
			)

	def _validate_owner(self):
		owner = self.owner or frappe.session.user
		if owner in ("Administrator", "Guest"):
			frappe.throw(
				_("Sign in as your own user to create an agent. Administrator and Guest cannot own one."),
				frappe.PermissionError,
			)
		before = self.get_doc_before_save()
		if before and before.owner != self.owner:
			frappe.throw(_("An agent cannot be handed to another user."), frappe.PermissionError)
		if before and frappe.session.user != self.owner:
			frappe.throw(_("Only this agent's owner can change it."), frappe.PermissionError)

	def _validate_caps(self):
		if not self.is_new():
			return
		owner = self.owner or frappe.session.user
		# SEC F4: both counts are locking reads, so two creates by one person at once cannot both
		# pass the cap on a snapshot. The DocType row first (``locked_site_agents``), then the
		# person's own agent rows: the order of ``builder_template_use.lock_and_check`` (TL3).
		on_site = locked_site_agents()
		if len(owned_agents(owner)) >= user_agents.MAX_PER_OWNER:
			frappe.throw(
				_("You can have at most {0} agents. Delete one to make room.").format(
					user_agents.MAX_PER_OWNER
				)
			)
		if len(on_site) >= user_agents.MAX_PER_SITE:
			frappe.throw(
				_("This workspace already has {0} agents, the most it can run.").format(
					user_agents.MAX_PER_SITE
				)
			)

	def _validate_name_unique(self):
		"""w74: one name per person. Checked on insert and when the name changes (an old
		duplicate may keep its name). The locking read runs after the site lock, so two Confirms
		at once cannot both pass."""
		from jarvis.agents import agent_names

		before = None if self.is_new() else self.get_doc_before_save()
		if before and agent_names.norm(before.agent_name) == agent_names.norm(self.agent_name):
			return
		owner = self.owner or frappe.session.user
		if not self.is_new():
			locked_site_agents()  # the DocType row first, the order of ``_validate_caps``
		agent_names.require_free(self.agent_name, owner, None if self.is_new() else self.name, lock=True)

	def _validate_text(self):
		self.agent_name = (self.agent_name or "").strip()
		self.instructions = (self.instructions or "").strip()
		self.description = (self.description or "").strip()
		self.schedule_prompt = (self.schedule_prompt or "").strip()
		if not self.agent_name:
			frappe.throw(_("Give the agent a name."))
		if not self.instructions:
			frappe.throw(_("Tell the agent what to do in its instructions."))
		for value, limit, label in (
			(self.agent_name, MAX_NAME, _("The name")),
			(self.description, MAX_DESCRIPTION, _("The description")),
			(self.instructions, MAX_INSTRUCTIONS, _("The instructions")),
			(self.schedule_prompt, MAX_PROMPT, _("The scheduled prompt")),
		):
			if len(value) > limit:
				frappe.throw(
					_("{0} can be at most {1} characters. Shorten it and save again.").format(label, limit)
				)
		# TPL-1: the brief in its four headings and the company notes keep their TPLD 0a caps,
		# checked when either changes, so an older agent still saves its other settings.
		if self._changed("instructions") or self._changed("company_notes"):
			from jarvis.chat import agent_persona

			notes = self.get("company_notes") or ""
			for problem in agent_persona.owner_part_problems(self.instructions, notes):
				frappe.throw(_("{0} Shorten it and save again.").format(problem))

	def _validate_tools(self):
		if not self._changed("tools_json"):
			return
		raw = self.tools_json
		try:
			value = frappe.parse_json(raw) if isinstance(raw, str) and raw.strip() else raw or []
		except Exception:
			value = None
		if not isinstance(value, list) or any(not isinstance(t, str) for t in value):
			frappe.throw(_("Tools must be a list of tool names."))
		picked = list(dict.fromkeys(user_agents.normalize_tool(t) for t in value if t.strip()))
		allowed = user_agents.pickable_tools()
		unknown = [t for t in picked if t not in allowed]
		if unknown:
			frappe.throw(
				_(
					"These tools cannot be given to an agent on this site: {0}. Remove them and save again."
				).format(", ".join(unknown))
			)
		if len(picked) > user_agents.MAX_TOOLS:
			frappe.throw(_("An agent can have at most {0} tools.").format(user_agents.MAX_TOOLS))
		self.tools_json = json.dumps(sorted(picked))

	def _settle_level(self):
		"""The ability level (Amendments 13, one level since Amendments 21). A new agent with no
		level given is Custom when it was given a tool list (even an empty one), else the one
		level (stored as "Can make changes"). A saved agent whose
		tool list changes while its level does not becomes Custom: an explicit tool list
		always means Custom, on every save path (Desk, REST, the prototype endpoints).
		Runs before ``_validate_tools`` normalises the list."""
		if self.is_new():
			if not self.ability_level:
				given = self.tools_json is not None and str(self.tools_json).strip() != ""
				self.ability_level = user_agents.LEVEL_CUSTOM if given else user_agents.LEVEL_CHANGE
			return
		before = self.get_doc_before_save()
		if before is None or self._changed("ability_level"):
			return
		if sorted(set(user_agents.picked_tools(before.tools_json))) != sorted(
			set(user_agents.picked_tools(self.tools_json))
		):
			self.ability_level = user_agents.LEVEL_CUSTOM

	def _validate_browser(self):
		"""Sites are stored normalised, one per line. A listed-sites browser needs 1 to
		30; turning a browser on needs the site switch and a free slot."""
		if self.browser_mode not in (user_agents.BROWSER_LISTED, user_agents.BROWSER_PUBLIC):
			self.browser_mode = user_agents.BROWSER_LISTED
		turning_on = cint(self.allow_browser) and self._changed("allow_browser")
		if turning_on and not user_agents.browser_switch_on():
			frappe.throw(
				_("Web browsing for agents is turned off on this site. Ask your Jarvis admin to turn it on."),
				frappe.PermissionError,
			)
		if any(self._changed(f) for f in ("allow_browser", "browser_mode", "browser_sites")):
			self._validate_sites()
		self._validate_browser_cap()

	def _validate_sites(self):
		sites, bad = user_agents.normalise_sites(self.browser_sites)
		if bad is not None:
			line = frappe.bold(escape_html(bad[:80]))
			if user_agents.site_problem(bad) == user_agents.SITE_NOT_PUBLIC:
				frappe.throw(
					_("{0} is not a public website. List public sites only, for example example.com.").format(
						line
					)
				)
			frappe.throw(
				_("{0} is not a website address. Write one site per line, like portal.gst.gov.in.").format(
					line
				)
			)
		if cint(self.allow_browser) and self.browser_mode == user_agents.BROWSER_LISTED:
			if not sites:
				frappe.throw(_("List at least one site the browser may open, one per line."))
			if len(sites) > user_agents.MAX_BROWSER_SITES:
				frappe.throw(
					_("A browser can have at most {0} sites. Remove some and save again.").format(
						user_agents.MAX_BROWSER_SITES
					)
				)
		self.browser_sites = "\n".join(sites)

	def _validate_browser_cap(self):
		if not (cint(self.enabled) and cint(self.allow_browser)):
			return
		if not (self._changed("allow_browser") or self._changed("enabled")):
			return
		others = frappe.db.count(
			self.doctype, {"enabled": 1, "allow_browser": 1, "name": ["!=", self.name or ""]}
		)
		if others >= user_agents.MAX_BROWSER_PER_SITE:
			frappe.throw(user_agents.BROWSER_LIMIT_SENTENCE)

	def _validate_card(self):
		"""The agents framework card fields. Each check fails closed; the checks
		that need the framework (allowed models, what a person may give) come later."""
		self._validate_look()
		self._validate_skills()
		self._validate_access()
		self._validate_connector_actions()

	def _validate_look(self):
		self.avatar_shape = self.avatar_shape or contract.AVATAR_SHAPES[0]
		if self.avatar_shape not in contract.AVATAR_SHAPES:
			frappe.throw(_("Pick an avatar shape: circle, square, hexagon or star."))
		self.avatar_color = (self.avatar_color or "").strip()
		if self.avatar_color and not contract.AVATAR_COLOR_RE.fullmatch(self.avatar_color):
			frappe.throw(_("Write the avatar color as a hex color, for example #2f80ed."))
		self.model_ref = (self.model_ref or "").strip()
		if self.model_ref and not contract.model_ref_ok(self.model_ref):
			frappe.throw(_("Write the model as provider/model, for example openai/gpt-5.1."))
		# The pool is asked only when the model changed, so other saves never call it.
		if self.model_ref and self._changed("model_ref") and (problem := card.model_problem(self.model_ref)):
			frappe.throw(problem)

	def _validate_skills(self):
		own_skills.validate_rows(self)

	def _skills_changed(self) -> bool:
		before = self.get_doc_before_save()
		if not before:
			return True
		return own_skills.signature(before.get("own_skills")) != own_skills.signature(self.get("own_skills"))

	def _sync_changed(self) -> bool:
		return any(self._changed(f) for f in SYNC_FIELDS) or self._skills_changed()

	def _validate_access(self):
		if self.visibility not in (VISIBILITY_PRIVATE, VISIBILITY_SHARED):
			self.visibility = VISIBILITY_PRIVATE
		if self.visibility == VISIBILITY_SHARED and (cint(self.allow_shell) or cint(self.allow_browser)):
			frappe.throw(
				_("An agent with a shell or a web browser cannot be shared. Turn them off first."),
				frappe.PermissionError,
			)
		before = self.get_doc_before_save()
		kept = {(r.principal_type, r.principal) for r in (before.get("access") or [])} if before else set()
		seen = set()
		for row in self.access or []:
			key = (row.principal_type, (row.principal or "").strip())
			row.principal = key[1]
			if key in seen:
				frappe.throw(_("{0} is listed twice. Remove one.").format(frappe.bold(escape_html(key[1]))))
			seen.add(key)
			self._validate_principal(row, is_new=key not in kept)

	def _validate_principal(self, row, *, is_new: bool):
		name = row.principal
		if row.principal_type not in ("User", "Role") or not name:
			frappe.throw(_("Share with a user or a role."))
		if name in _NEVER_SHARE:
			frappe.throw(
				_("An agent cannot be shared with {0}.").format(frappe.bold(name)), frappe.PermissionError
			)
		if row.principal_type == "Role":
			if not frappe.db.exists("Role", name):
				frappe.throw(_("There is no role named {0}.").format(frappe.bold(escape_html(name))))
			return
		enabled = frappe.db.get_value("User", name, "enabled")
		if enabled is None:
			frappe.throw(_("There is no user {0}.").format(frappe.bold(escape_html(name))))
		if is_new and not cint(enabled):
			frappe.throw(_("{0} is disabled and cannot be added.").format(frappe.bold(escape_html(name))))

	def _validate_connector_actions(self):
		before = self.get_doc_before_save()
		kept = {(r.connector, r.action) for r in (before.get("connector_actions") or [])} if before else set()
		seen = set()
		for row in self.connector_actions or []:
			row.action = (row.action or "").strip()
			if not row.connector or not frappe.db.exists("Jarvis Connector", row.connector):
				frappe.throw(_("Row {0}: pick a connector that exists.").format(row.idx))
			if not row.action:
				frappe.throw(_("Row {0}: pick the connector action.").format(row.idx))
			if (row.connector, row.action) in seen:
				frappe.throw(_("Row {0}: this connector action is listed twice.").format(row.idx))
			seen.add((row.connector, row.action))
			# A row already saved is not asked again, so a connector change later does
			# not block an unrelated edit; the broker still refuses a switched off action.
			if (row.connector, row.action) not in kept and (
				problem := card.connector_action_problem(row.connector, row.action)
			):
				frappe.throw(_("Row {0}: {1}").format(row.idx, problem))

	def _validate_apps(self):
		"""The agent's app list (Amendments 34): connector keys, each once, at most
		``agent_apps.MAX_APPS``. A key new on this save must be an app the person saving can
		see and that is switched on; a saved one is not asked again, so an app switched off
		later does not block an unrelated edit (the broker still refuses it). A legacy Custom
		agent has its own picks and no list. ``apps_enabled`` follows the list, whatever the
		save carried: the tool list and the sync read it."""
		from jarvis.agents import agent_apps

		before = self.get_doc_before_save()
		kept = {r.app_key for r in (before.get("apps") or [])} if before else set()
		seen = []
		for row in self.apps or []:
			row.app_key = (row.app_key or "").strip()
			if not row.app_key:
				frappe.throw(_("Row {0}: pick an app.").format(row.idx))
			if row.app_key in seen:
				frappe.throw(_("{0} is on the list twice.").format(frappe.bold(escape_html(row.app_key))))
			seen.append(row.app_key)
			if not row.added_by:
				row.added_by = frappe.session.user
		new = [k for k in seen if k not in kept]
		if new and user_agents.level_of(self) == user_agents.LEVEL_CUSTOM:
			frappe.throw(_("This agent uses only the app actions its owner picked, so it has no app list."))
		if len(seen) > agent_apps.MAX_APPS:
			frappe.throw(_("An agent can have at most {0} apps.").format(agent_apps.MAX_APPS))
		if new:
			# Permission checked: only apps the person saving can see.
			known = set(
				frappe.get_list(
					agent_apps.CONNECTOR,
					filters={"key": ["in", new], "enabled": 1},
					pluck="key",
					limit_page_length=0,
				)
			)
			missing = [k for k in new if k not in known]
			if missing:
				frappe.throw(
					_("{0} is not one of your apps. Connect it first, then add it.").format(
						frappe.bold(escape_html(missing[0]))
					)
				)
		self.apps_enabled = 1 if seen else 0

	def _validate_computer(self):
		"""Amendments 17: switching the computer on needs the site to offer it, and the
		agent's other tools must leave room for the nine computer tools under the cap. The
		list of sites is stored normalised, one per line, at most 50."""
		from jarvis.agents import computer

		if not self.computer_sites_mode:
			# A blank mode never widens: it reads as the list (``computer.sites_mode``).
			self.computer_sites_mode = computer.MODE_LIST
		if self.computer_sites_mode not in computer.SITES_MODES:
			frappe.throw(_("Choose which websites the computer may open: any or list."))
		if self._changed("computer_sites"):
			sites, bad = computer.normalise_sites(self.computer_sites)
			if bad is not None:
				frappe.throw(
					_(
						"{0} is not a public website. Write one site per line, like example.com or *.example.com."
					).format(frappe.bold(escape_html(bad[:80])))
				)
			if len(sites) > computer.MAX_SITES:
				frappe.throw(_("List at most {0} websites.").format(computer.MAX_SITES))
			self.computer_sites = "\n".join(sites)
		if not cint(self.computer):
			return

		if self._changed("computer") and not computer.available():
			frappe.throw(
				_("The computer is not available on this site. Ask your Jarvis admin to turn it on.")
			)
		if not user_agents.computer_fits(self):
			frappe.throw(
				_(
					"This agent can do too many other things to also have a computer. Set it to Read only, "
					"or pick fewer tools, then turn the computer on."
				)
			)

	def _validate_routines(self):
		"""Amendments 21: the routines switch applies to a Custom agent too. A Custom agent whose
		picks leave no room for the two routine tools (the 64 cap) cannot switch routines on:
		a new agent starts with the switch off, and turning it on later is refused in plain
		words, as the computer is."""
		if not cint(self.routines_enabled) or user_agents.routines_fit(self):
			return
		if self.is_new():
			self.routines_enabled = 0
		elif self._changed("routines_enabled"):
			frappe.throw(_(user_agents.ROUTINES_NO_ROOM))

	def _validate_teammates(self):
		"""The Teammates list: a list of agent row names, at most ``MAX_TEAMMATES``, each an agent
		the OWNER may use and none the agent itself. Stored clean (strings, no repeat). Checked
		again on every ask, so a later unshare or switch-off stops the link."""
		raw = self.get("teammates_json")
		if not raw:
			self.teammates_json = None
			return
		try:
			items = frappe.parse_json(raw) if isinstance(raw, str) else raw
		except Exception:
			items = None
		if not isinstance(items, list) or not all(isinstance(i, str) and i for i in items):
			frappe.throw(_("The teammates list holds agent names."))
		names = list(dict.fromkeys(items))
		if len(names) > user_agents.MAX_TEAMMATES:
			frappe.throw(_("Give at most {0} teammates.").format(user_agents.MAX_TEAMMATES))
		for name in names:
			if name == self.name or frappe.db.get_value(user_agents.DOCTYPE, name, "owner") != self.owner:
				frappe.throw(_("A teammate must be another agent you own."))
		self.teammates_json = json.dumps(names) if names else None

	def _validate_runnable(self):
		"""The runtime refuses a whole push for an agent with no tools and no shell, so
		an agent is switched on only when it has a tool, a shell or its memory tools."""
		if not cint(self.enabled) or cint(self.allow_shell):
			return
		# The routine and settings tools alone are no job to run: a legacy Custom agent needs a pick or memory.
		skip = (*user_agents.ROUTINE_TOOLS, *user_agents.SETTINGS_TOOLS, *user_agents.TEAM_TOOLS)
		if not [t for t in user_agents.effective_tools(self) if t not in skip]:
			frappe.throw(_("Pick at least one tool, or turn on memory, before you switch this agent on."))

	def _validate_schedule(self):
		from jarvis.chat.macro_scheduler import (
			validate_schedule_day_of_month_or_throw,
			validate_schedule_time_or_throw,
		)

		validate_schedule_time_or_throw(self.schedule_time)
		validate_schedule_day_of_month_or_throw(self.schedule_day_of_month)
		if cint(self.schedule_enabled) and not self.schedule_prompt:
			frappe.throw(_("Write the message the agent gets on each scheduled run."))

	def _validate_telegram(self):
		from jarvis.agents import channels

		channels.validate_card(self)

	def _validate_draft(self):
		"""BLD-1: a draft is its owner's test agent. It becomes one only when it is made (the
		builder), is never shared, never on Telegram and never on the old schedule, and once
		live it stays live."""
		if not cint(self.is_draft):
			return
		before = self.get_doc_before_save()
		if before is not None and not cint(before.get("is_draft")):
			frappe.throw(_("A live agent cannot become a draft again."))
		if self.visibility == VISIBILITY_SHARED:
			frappe.throw(_("This agent is still a draft. Take it live first, then share it."))
		if cint(self.telegram_enabled):
			frappe.throw(_("This agent is still a draft. Take it live first, then connect Telegram."))
		if cint(self.schedule_enabled):
			frappe.throw(_("This agent is still a draft. Take it live first, then set its schedule."))

	def _validate_tests(self):
		"""BLD-5: the guided test questions, at most ``MAX_TESTS`` of the builder's (the ones
		marked in the chat have their own room), stored in their clean form."""
		from jarvis.agents import guided_test

		if not self.get("test_questions"):
			return
		tests = guided_test.stored(self.test_questions)
		if guided_test.over_cap(tests):
			frappe.throw(_("Give at most {0} test questions.").format(guided_test.MAX_TESTS))
		self.test_questions = json.dumps(tests) if tests else None

	def _keep_server_fields(self):
		"""Sync and run state is written by the server with ``db.set_value``; whatever
		a save carries in these fields is not its own, so the stored value wins."""
		before = self.get_doc_before_save()
		for field in (
			"agent_id",
			"sync_status",
			"sync_error",
			"sync_error_message",
			"synced_at",
			"last_run_at",
			"last_run_status",
			"last_run_error",
			"last_run_message",
			"last_run_conversation",
			"telegram_bot_username",
		):
			if before:
				self.set(field, before.get(field))
			elif field != "agent_id":
				self.set(field, "Pending" if field == "sync_status" else None)
		for field in TEMPLATE_STAMP_FIELDS:
			if before:
				self.set(field, before.get(field))
			elif not self.flags.template_stamp:
				self.set(field, None)

	def _mark_pending(self):
		if not self.is_new() and self._sync_changed():
			self.sync_status = "Pending"
			self.sync_error = ""
			self.sync_error_message = ""

	def _recompute_next_run(self):
		if not any(self._changed(f) for f in _SCHEDULE_FIELDS):
			return
		if not (cint(self.enabled) and cint(self.schedule_enabled)):
			self.next_run_at = None
			return
		from jarvis.chat.macro_scheduler import compute_next_run

		self.next_run_at = compute_next_run(
			self.schedule_frequency,
			self.schedule_time,
			weekday=self.schedule_weekday,
			day_of_month=self.schedule_day_of_month,
		)


# Row access (agents framework contract, Amendments 11): the card holds a private brief,
# tools and an access list, so System Manager gets no pass, as for routines and memory.
# The owner reads and writes; a person the agent is shared with reads; Administrator is
# exempt. Nothing that is not the owner's session needs more: the sync job, the card API
# and the scheduler read in system context, and admin never reads these rows over Frappe.
_ACCESS_TABLE = "Jarvis User Agent Access"
_READ_PTYPES = ("read", "select")


def site_agents_query():
	"""Every agent name of the site, as a locking read (``FOR UPDATE``)."""
	table = frappe.qb.DocType(user_agents.DOCTYPE)
	return frappe.qb.from_(table).select(table.name).for_update()


def owned_agents(owner: str) -> list:
	"""The agent names of ``owner``, as a locking read. Call it after ``locked_site_agents`` (the
	DocType row comes before any agent row)."""
	table = frappe.qb.DocType(user_agents.DOCTYPE)
	return site_agents_query().where(table.owner == owner).run()


def locked_site_agents() -> list:
	"""The agents of the site, counted under a lock so two inserts at once cannot both pass the
	per-site cap. The DocType's own row is the lock (one row, always there: a gap lock on an
	empty table would not hold); the count is then a locking read, which sees what is committed
	now, not the snapshot the request took earlier. Taken last, after the person's User row and
	the template row (``store.lock_owner``, ``store.lock_template``), the order of every write."""
	frappe.db.get_value("DocType", user_agents.DOCTYPE, "name", for_update=True)
	return site_agents_query().run()


def get_permission_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	me = frappe.db.escape(user)
	roles = [r for r in frappe.get_roles(user) if r not in _NEVER_SHARE]
	named = f"(`tab{_ACCESS_TABLE}`.`principal_type` = 'User' and `tab{_ACCESS_TABLE}`.`principal` = {me})"
	if roles:
		listed = ", ".join(frappe.db.escape(r) for r in roles)
		named = f"({named} or (`tab{_ACCESS_TABLE}`.`principal_type` = 'Role' and `tab{_ACCESS_TABLE}`.`principal` in ({listed})))"
	shared = (
		f"(`tabJarvis User Agent`.`visibility` = 'Shared' and `tabJarvis User Agent`.`enabled` = 1 "
		"and ifnull(`tabJarvis User Agent`.`is_draft`, 0) = 0 "
		f"and `tabJarvis User Agent`.`name` in (select `parent` from `tab{_ACCESS_TABLE}` "
		f"where `parenttype` = 'Jarvis User Agent' and `parentfield` = 'access' and {named}))"
	)
	return f"(`tabJarvis User Agent`.`owner` = {me} or {shared})"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""The owner, for every ptype; a person the agent is shared with, to read; Administrator."""
	from jarvis.agents import access

	user = user or frappe.session.user
	if user == "Administrator":
		return True
	owner = doc.get("owner")
	if ptype == "create":
		return not owner or owner == user
	if owner == user:
		return True
	if ptype not in _READ_PTYPES or not doc.get("name"):
		return False
	row = frappe.db.get_value(
		"Jarvis User Agent", doc.get("name"), ["name", "owner", "enabled", "visibility"], as_dict=True
	)
	return access.row_allows(row, user)
