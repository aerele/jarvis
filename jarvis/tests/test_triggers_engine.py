"""Tests for the Jarvis Triggers backend: the ``Jarvis Trigger`` doctype
controller (validation + managed Server Script materialization) and the
dispatch engine (``jarvis.triggers.engine`` / ``jarvis.triggers.llm_action``).

Hermetic: every trigger / ToDo / activity row created here is tracked and
deleted in tearDown; no network or LLM calls (``llm_task_complete`` and
``openrouter_complete`` are patched); Script execution runs with
``is_safe_exec_enabled`` patched ON so the suite passes on benches without
``server_script_enabled``.

NOTE for the integrator: the "script throw blocks the save" test exercises the
real ``doc_events "*"`` hook wiring, so it needs the app's hooks loaded (bench
migrate + restart after deploying this branch).
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import strip_html

from jarvis.triggers import engine, llm_action
from jarvis.triggers.llm_task_client import LLMTaskError, LLMTaskNotAvailableError

TRIGGER = "Jarvis Trigger"
ACTIVITY = "Jarvis Trigger Activity"

# jarvis.triggers.llm_action._complete imports both transports lazily on every
# call, so patching the source modules' attributes (not llm_action's) is
# always seen.
LLM_TASK_COMPLETE = "jarvis.triggers.llm_task_client.llm_task_complete"
OPENROUTER_COMPLETE = "jarvis.chat.voice.openrouter_complete"

# The controller module (its imported is_safe_exec_enabled is patched so
# Script triggers validate on benches without server_script_enabled).
CTRL_MOD = "jarvis.jarvis.doctype.jarvis_trigger.jarvis_trigger"
# safe_exec checks the flag again at execution time via its own module global.
EXEC_FLAG = "frappe.utils.safe_exec.is_safe_exec_enabled"


class _TriggerTestCase(FrappeTestCase):
	"""Base: tracked fixtures + queue/depth/cache hygiene."""

	def setUp(self):
		self._triggers: list[str] = []
		self._todos: list[str] = []
		self._server_scripts: list[str] = []
		self._clear_llm_queue()
		frappe.flags._jarvis_trigger_depth = 0
		engine.clear_cache()

	def tearDown(self):
		self._clear_llm_queue()
		frappe.flags._jarvis_trigger_depth = 0
		for name in self._triggers:
			frappe.db.delete(ACTIVITY, {"trigger": name})
			if frappe.db.exists(TRIGGER, name):
				frappe.delete_doc(TRIGGER, name, ignore_permissions=True, force=True)
		for name in self._todos:
			if frappe.db.exists("ToDo", name):
				frappe.delete_doc("ToDo", name, ignore_permissions=True, force=True)
		for name in getattr(self, "_server_scripts", []):
			if frappe.db.exists("Server Script", name):
				frappe.delete_doc("Server Script", name, ignore_permissions=True, force=True)
		engine.clear_cache()
		frappe.db.commit()

	def _clear_llm_queue(self):
		if getattr(frappe.local, "_jarvis_trigger_llm_queue", None):
			del frappe.local._jarvis_trigger_llm_queue

	def _llm_queue(self):
		return getattr(frappe.local, "_jarvis_trigger_llm_queue", None) or []

	def _make_todo(self, description="triggers test todo", **kwargs):
		doc = frappe.get_doc({"doctype": "ToDo", "description": description, **kwargs})
		doc.insert(ignore_permissions=True)
		self._todos.append(doc.name)
		return doc

	def _make_llm_trigger(self, condition="", event="on_update", cap=100, enabled=1, lookups=0):
		doc = frappe.get_doc(
			{
				"doctype": TRIGGER,
				"trigger_name": f"llm-{frappe.generate_hash(length=8)}",
				"target_doctype": "ToDo",
				"doc_event": event,
				"condition": condition,
				"action_type": "LLM",
				"llm_instruction": "Check this todo for problems.",
				"llm_daily_cap": cap,
				"llm_allow_lookups": lookups,
				"enabled": enabled,
			}
		)
		doc.insert(ignore_permissions=True)
		self._triggers.append(doc.name)
		return doc

	def _make_script_trigger(self, body="x = 1", event="on_update", condition=""):
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			doc = frappe.get_doc(
				{
					"doctype": TRIGGER,
					"trigger_name": f"script-{frappe.generate_hash(length=8)}",
					"target_doctype": "ToDo",
					"doc_event": event,
					"condition": condition,
					"action_type": "Script",
					"script_body": body,
				}
			)
			doc.insert(ignore_permissions=True)
		self._triggers.append(doc.name)
		return doc

	def _activities(self, trigger, **extra_filters):
		return frappe.get_all(
			ACTIVITY,
			filters={"trigger": trigger, **extra_filters},
			fields=["name", "status", "summary", "detail", "target_docname", "action_type"],
			order_by="creation asc",
		)


# --------------------------------------------------------------------------- #
# Doctype validation
# --------------------------------------------------------------------------- #
class TestTriggerValidation(_TriggerTestCase):
	def _draft(self, **overrides):
		fields = {
			"doctype": TRIGGER,
			"trigger_name": f"val-{frappe.generate_hash(length=8)}",
			"target_doctype": "ToDo",
			"doc_event": "on_update",
			"action_type": "LLM",
			"llm_instruction": "check",
		}
		fields.update(overrides)
		return frappe.get_doc(fields)

	def test_denylisted_doctype_is_rejected(self):
		for dt in ("Jarvis Trigger", "Server Script", "Error Log", "Jarvis Chat Message"):
			with self.assertRaises(frappe.ValidationError):
				self._draft(target_doctype=dt).insert(ignore_permissions=True)

	def test_core_plumbing_doctypes_are_denylisted(self):
		# A blockable/LLM trigger on these would fire on every upload / login /
		# notification and could wedge a core daily workflow (review P1).
		for dt in ("File", "User", "Notification Log", "Email Queue", "Version"):
			with self.assertRaises(frappe.ValidationError):
				self._draft(target_doctype=dt).insert(ignore_permissions=True)

	def test_numeric_threshold_condition_on_blank_doc_is_accepted(self):
		# Review P0: `doc.grand_total > 100000` errors (None > int) when eval'd
		# against a blank doc, but is a valid, savable condition — a real fired
		# document has the value. Use a numeric ToDo field with no default.
		# assigned_by is a Link with no default -> None on a blank ToDo, so the
		# comparison raises TypeError at validation (None > str), exactly like a
		# numeric threshold on an empty currency field.
		trig = self._make_llm_trigger(condition='doc.assigned_by > "zzz"')
		self.assertTrue(frappe.db.exists(TRIGGER, trig.name))

	def test_condition_with_unknown_field_is_still_rejected(self):
		# AttributeError (a typo'd fieldname) must NOT be swallowed by the
		# TypeError tolerance — only None-comparison TypeErrors are accepted.
		with self.assertRaises(frappe.ValidationError):
			self._draft(condition="doc.no_such_field_zzz == 1").insert(ignore_permissions=True)

	def test_condition_using_frappe_is_rejected(self):
		# NameError: only doc + utils exist in the sandbox.
		with self.assertRaises(frappe.ValidationError):
			self._draft(condition='frappe.db.get_value("X","y","z")').insert(ignore_permissions=True)

	def test_foreign_server_script_link_is_stripped(self):
		# Review P0 (security): a client-supplied server_script pointing at an
		# arbitrary Server Script must be rejected, never acted on.
		import frappe as _f

		victim = _f.get_doc(
			{
				"doctype": "Server Script",
				"name": f"qa-victim-{_f.generate_hash(length=6)}",
				"script_type": "DocType Event",
				"reference_doctype": "ToDo",
				"doctype_event": "After Save",
				"script": "x = 1",
				"disabled": 1,
			}
		)
		victim.flags.ignore_validate = True
		victim.insert(ignore_permissions=True)
		self._server_scripts = getattr(self, "_server_scripts", [])
		self._server_scripts.append(victim.name)
		# LLM trigger (would delete server_script on sync) with a foreign link
		draft = self._draft(server_script=victim.name)
		draft.insert(ignore_permissions=True)
		self._triggers.append(draft.name)
		# the foreign link was stripped and the victim survives untouched
		self.assertNotEqual(draft.server_script, victim.name)
		self.assertTrue(frappe.db.exists("Server Script", victim.name))

	def test_single_doctype_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._draft(target_doctype="System Settings").insert(ignore_permissions=True)

	def test_child_table_doctype_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._draft(target_doctype="Has Role").insert(ignore_permissions=True)

	def test_unknown_doctype_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._draft(target_doctype="No Such Doctype Zzz").insert(ignore_permissions=True)

	def test_llm_action_rejected_on_blockable_events(self):
		for event in ("validate", "before_submit"):
			with self.assertRaises(frappe.ValidationError):
				self._draft(doc_event=event).insert(ignore_permissions=True)

	def test_script_allowed_on_validate(self):
		trig = self._make_script_trigger(event="validate")
		self.assertTrue(frappe.db.exists(TRIGGER, trig.name))

	def test_invalid_condition_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._draft(condition="doc.status ==").insert(ignore_permissions=True)

	def test_valid_condition_passes(self):
		trig = self._make_llm_trigger(condition='doc.status == "Open"')
		self.assertTrue(frappe.db.exists(TRIGGER, trig.name))

	def test_script_requires_body(self):
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError):
				self._draft(action_type="Script", script_body="  ").insert(ignore_permissions=True)

	def test_script_requires_safe_exec_enabled(self):
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=False):
			with self.assertRaises(frappe.ValidationError):
				self._draft(action_type="Script", script_body="x = 1").insert(ignore_permissions=True)

	def test_script_compile_error_throws(self):
		# frappe core only warns on Server Script compile errors; we throw.
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError):
				self._draft(action_type="Script", script_body="def broken(:\n\tpass").insert(
					ignore_permissions=True
				)

	# ---- sandbox-unsafe attribute check (#818) ---- #
	def test_new_script_with_format_is_refused_with_line_and_hint(self):
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError) as cm:
				self._draft(action_type="Script", script_body='x = "PO {}".format(doc.name)\n').insert(
					ignore_permissions=True
				)
		text = str(cm.exception)
		# The SPA toast and the agent read the tag-stripped text.
		self.assertIn("blocks: line 1", strip_html(text))
		self.assertIn(".format is blocked", text)
		self.assertIn("f-string", text)

	def test_unsafe_attribute_throw_joins_lines_with_separator_and_no_entities(self):
		body = 'a = "x{}".format(1)\nb = 2\nc = "y{}".format(3)\n'
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError) as cm:
				self._draft(action_type="Script", script_body=body).insert(ignore_permissions=True)
		text = str(cm.exception)
		self.assertIn("blocks: <br>line 1", text)
		self.assertIn("; <br>line 3", text)
		self.assertIn("; line 3", strip_html(text))
		self.assertNotIn("&quot;", text)
		self.assertNotIn("&lt;", text)
		self.assertNotIn("&amp;", text)

	def test_unsafe_attribute_throw_caps_the_lines(self):
		body = "".join(f'v{i} = "{{}}".format({i})\n' for i in range(12))
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError) as cm:
				self._draft(action_type="Script", script_body=body).insert(ignore_permissions=True)
		text = str(cm.exception)
		self.assertIn("line 10:", text)
		self.assertNotIn("line 11:", text)
		self.assertIn("(+2 more)", text)

	def test_clean_fstring_script_saves(self):
		trig = self._make_script_trigger(body='x = f"PO {doc.name}"\n')
		self.assertTrue(frappe.db.exists(TRIGGER, trig.name))

	def test_old_trigger_with_stored_format_stays_editable_but_cannot_be_enabled(self):
		bad = 'x = "PO {}".format(doc.name)\n'
		trig = self._make_script_trigger(body="x = 1")
		# The old, already stored bad body (written outside validate).
		frappe.db.set_value(TRIGGER, trig.name, "script_body", bad)
		trig.reload()
		self.assertEqual(trig.script_body, bad)
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			# A description edit works: neither the body nor the enabled flag changed.
			trig.description = "edited"
			trig.save(ignore_permissions=True)
			# Turning it off works.
			trig.enabled = 0
			trig.save(ignore_permissions=True)
			trig.reload()
			self.assertEqual(int(trig.enabled), 0)
			# Turning it back on is refused: the stored body would fail at run time.
			trig.enabled = 1
			with self.assertRaises(frappe.ValidationError) as cm:
				trig.save(ignore_permissions=True)
		self.assertIn("blocks: line 1", strip_html(str(cm.exception)))

	def test_changed_script_body_that_is_still_bad_is_refused(self):
		trig = self._make_script_trigger(body="x = 1")
		frappe.db.set_value(TRIGGER, trig.name, "script_body", 'x = "{}".format(1)\n')
		trig.reload()
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			trig.script_body = 'y = "{}".format(2)\n'
			with self.assertRaises(frappe.ValidationError):
				trig.save(ignore_permissions=True)

	def test_switching_llm_trigger_to_script_checks_the_body(self):
		trig = self._make_llm_trigger()
		trig.reload()
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			trig.action_type = "Script"
			trig.script_body = 'x = "{}".format(1)\n'
			with self.assertRaises(frappe.ValidationError):
				trig.save(ignore_permissions=True)

	def test_short_circuit_condition_with_format_is_refused_with_helper_message(self):
		# `doc.description and ...` short-circuits on the blank doc, so the old
		# safe_eval-only check let it through and it then failed on every fire.
		cond = '"{}".format(doc.description) if doc.description else False'
		with self.assertRaises(frappe.ValidationError) as cm:
			self._draft(condition=cond).insert(ignore_permissions=True)
		text = str(cm.exception)
		self.assertIn("The condition has a mistake", text)
		self.assertIn("line 1", text)
		self.assertIn(".format is blocked", text)
		self.assertNotIn("unsafe attribute", text)

	def test_plain_format_condition_is_refused_with_helper_message_not_safe_eval_text(self):
		# Not short-circuiting: safe_eval would raise its own "unsafe attribute"
		# error if it ran first. The helper must run before it.
		with self.assertRaises(frappe.ValidationError) as cm:
			self._draft(condition='"{}".format(doc.name)').insert(ignore_permissions=True)
		text = strip_html(str(cm.exception))
		self.assertIn("The condition has a mistake", text)
		self.assertIn("line 1", text)
		self.assertNotIn("unsafe attribute", text)

	def test_old_trigger_with_stored_format_condition_cannot_be_enabled(self):
		cond = '"{}".format(doc.description) if doc.description else False'
		trig = self._make_llm_trigger()
		frappe.db.set_value(TRIGGER, trig.name, "condition", cond)
		trig.reload()
		trig.description = "edited"
		trig.save(ignore_permissions=True)
		trig.enabled = 0
		trig.save(ignore_permissions=True)
		trig.enabled = 1
		with self.assertRaises(frappe.ValidationError) as cm:
			trig.save(ignore_permissions=True)
		self.assertIn("The condition has a mistake", str(cm.exception))

	def test_refusal_logs_one_line_without_the_code(self):
		body = 'secret_marker = "PO {}".format(doc.name)\n'
		with patch("frappe.logger") as logger, patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError):
				self._draft(action_type="Script", script_body=body).insert(ignore_permissions=True)
		logger.assert_any_call("jarvis")
		calls = [
			c for c in logger.return_value.info.call_args_list if "unsafe-attr refusal" in str(c.args[:1])
		]
		self.assertEqual(len(calls), 1)
		logged = " ".join(str(a) for a in calls[0].args)
		self.assertIn("Jarvis Trigger", logged)
		self.assertIn("script_body", logged)
		self.assertNotIn("secret_marker", logged)

	def test_refusal_titles_name_the_field(self):
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			with self.assertRaises(frappe.ValidationError):
				self._draft(action_type="Script", script_body='x = "{}".format(1)\n').insert(
					ignore_permissions=True
				)
		self.assertEqual(frappe.message_log[-1]["title"], "Script cannot run")
		with self.assertRaises(frappe.ValidationError):
			self._draft(condition='"{}".format(doc.name)').insert(ignore_permissions=True)
		self.assertEqual(frappe.message_log[-1]["title"], "Condition cannot run")

	def test_check_unsafe_attributes_rejects_an_unknown_field_name(self):
		doc = self._draft(action_type="Script", script_body='x = "{}".format(1)\n')
		with self.assertRaises(ValueError):
			doc.check_unsafe_attributes(("script",))
		with self.assertRaises(ValueError):
			doc.check_unsafe_attributes(("condition", "descripton"))

	def test_check_unsafe_attributes_skips_script_body_of_a_non_script_trigger_quietly(self):
		doc = self._draft(script_body='x = "{}".format(1)\n')
		doc.check_unsafe_attributes(("script_body",))  # LLM trigger: leftover body, no raise

	def test_llm_requires_instruction(self):
		with self.assertRaises(frappe.ValidationError):
			self._draft(llm_instruction="").insert(ignore_permissions=True)

	def test_llm_daily_cap_clamps(self):
		# Distinct conditions: identical enabled triggers are refused (#816).
		cases = [(0, "", 100), (9999, "doc.priority == 'Low'", 2000)]
		cases += [(-5, "doc.priority == 'High'", 1), (250, "doc.priority == 'Medium'", 250)]
		for cap, condition, expected in cases:
			self.assertEqual(self._make_llm_trigger(cap=cap, condition=condition).llm_daily_cap, expected)


# --------------------------------------------------------------------------- #
# Managed Server Script materialization
# --------------------------------------------------------------------------- #
class TestManagedServerScript(_TriggerTestCase):
	def test_script_trigger_materializes_disabled_server_script(self):
		trig = self._make_script_trigger(body="x = 1", event="validate")
		trig.reload()
		self.assertEqual(trig.server_script, f"jarvis-trigger-{trig.name}")
		ss = frappe.get_doc("Server Script", trig.server_script)
		self.assertEqual(int(ss.disabled), 1)  # ALWAYS disabled: the engine dispatches it
		self.assertEqual(ss.script_type, "DocType Event")
		self.assertEqual(ss.reference_doctype, "ToDo")
		self.assertEqual(ss.doctype_event, "Before Save")
		self.assertEqual(ss.script, "x = 1")

	def test_event_mapping_on_update_after_submit(self):
		trig = self._make_script_trigger(event="on_update_after_submit")
		ss = frappe.get_doc("Server Script", f"jarvis-trigger-{trig.name}")
		self.assertEqual(ss.doctype_event, "After Save (Submitted Document)")

	def test_switch_to_llm_deletes_managed_script(self):
		trig = self._make_script_trigger(event="on_update")
		ss_name = f"jarvis-trigger-{trig.name}"
		self.assertTrue(frappe.db.exists("Server Script", ss_name))
		trig.reload()
		trig.action_type = "LLM"
		trig.llm_instruction = "check it"
		trig.save(ignore_permissions=True)
		self.assertFalse(frappe.db.exists("Server Script", ss_name))
		trig.reload()
		self.assertFalse(trig.server_script)

	def test_trash_deletes_managed_script(self):
		trig = self._make_script_trigger(event="on_update")
		ss_name = f"jarvis-trigger-{trig.name}"
		self.assertTrue(frappe.db.exists("Server Script", ss_name))
		frappe.delete_doc(TRIGGER, trig.name, ignore_permissions=True, force=True)
		self.assertFalse(frappe.db.exists("Server Script", ss_name))


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
class TestDispatch(_TriggerTestCase):
	def test_condition_true_fires(self):
		trig = self._make_llm_trigger(condition='doc.status == "Open"')
		todo = self._make_todo(status="Open")
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")
		mine = [j for j in self._llm_queue() if j.trigger == trig.name]
		self.assertEqual(len(mine), 1)
		self.assertEqual(mine[0].docname, todo.name)

	def test_condition_false_skips(self):
		trig = self._make_llm_trigger(condition='doc.status == "Open"')
		todo = self._make_todo(status="Closed")
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")
		self.assertEqual([j for j in self._llm_queue() if j.trigger == trig.name], [])
		# no activity for a plain condition miss
		self.assertEqual(self._activities(trig.name), [])

	def test_condition_eval_error_is_fail_open(self):
		trig = self._make_llm_trigger(condition='doc.status == "Open"')
		# Fixture todo goes in while the condition is still valid (its insert
		# dispatches through the live hooks); THEN plant a condition that
		# errors at dispatch time, bypassing validate.
		todo = self._make_todo()
		frappe.db.set_value(
			TRIGGER, trig.name, "condition", "doc.no_such_attr_zz == 1", update_modified=False
		)
		engine.clear_cache()
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name, status="Failed")
		self.assertEqual(len(rows), 1)
		self.assertIn("condition error", rows[0].summary)

	def test_disabled_trigger_does_not_fire(self):
		trig = self._make_llm_trigger(enabled=0)
		todo = self._make_todo()
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")
		self.assertEqual([j for j in self._llm_queue() if j.trigger == trig.name], [])

	def test_script_success_writes_success_activity(self):
		todo = self._make_todo()
		trig = self._make_script_trigger(body="x = 1", event="on_update")
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Success")
		self.assertEqual(rows[0].target_docname, todo.name)

	def test_script_throw_blocks_save_and_enqueues_blocked_activity(self):
		# End-to-end through the real doc_events wiring: a validate-event
		# script that frappe.throw()s must block the ToDo insert, and the
		# Blocked activity must ride an enqueue (it survives the rollback).
		trig = self._make_script_trigger(body='frappe.throw("blocked by trigger test")', event="validate")
		todo = frappe.get_doc({"doctype": "ToDo", "description": "should be blocked"})
		with patch(EXEC_FLAG, return_value=True), patch("frappe.enqueue") as enq:
			with self.assertRaises(frappe.ValidationError):
				todo.insert(ignore_permissions=True)
		blocked = [
			c for c in enq.call_args_list if c.args and c.args[0] == "jarvis.triggers.engine.write_activity"
		]
		self.assertEqual(len(blocked), 1)
		self.assertEqual(blocked[0].kwargs.get("status"), "Blocked")
		self.assertEqual(blocked[0].kwargs.get("trigger"), trig.name)
		self.assertIn("blocked by trigger test", blocked[0].kwargs.get("summary") or "")

	def test_script_runtime_error_is_fail_open(self):
		todo = self._make_todo()
		trig = self._make_script_trigger(body="x = 1 / 0", event="on_update")
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")

	def test_script_throw_on_nonblockable_event_fails_open(self):
		# Review P2: a ValidationError raised on a POST event (on_update) must
		# NOT block/rollback the user's save — only validate/before_submit block.
		todo = self._make_todo()
		trig = self._make_script_trigger(body='frappe.throw("would block")', event="on_update")
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")

	# -- T5: Failed-row summaries carry the exception class only ------------- #
	# The Activity summary is readable and searchable by non-managers; raw
	# exception text can carry record values (KeyError(<value>)).

	def _plant_script_body(self, trig, body):
		"""Store ``body`` as the managed script, bypassing the save-time check."""
		frappe.db.set_value(TRIGGER, trig.name, "script_body", body, update_modified=False)
		frappe.db.set_value(
			"Server Script", f"jarvis-trigger-{trig.name}", "script", body, update_modified=False
		)
		engine.clear_cache()

	def test_script_error_summary_is_class_only(self):
		todo = self._make_todo()
		trig = self._make_script_trigger(body='d = {}\nd["SECRET-123"]', event="on_update")
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name, status="Failed")
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].summary, "script error: KeyError (save not blocked)")
		self.assertNotIn("SECRET-123", rows[0].summary)

	def test_condition_error_summary_is_class_only(self):
		trig = self._make_llm_trigger(condition='doc.status == "Open"')
		todo = self._make_todo(description="SECRET-123")
		frappe.db.set_value(TRIGGER, trig.name, "condition", "{}[doc.description]", update_modified=False)
		engine.clear_cache()
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name, status="Failed")
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].summary, "condition error: KeyError (save not blocked)")
		self.assertNotIn("SECRET-123", rows[0].summary)

	def test_unsafe_attribute_error_summary_has_class_and_fixed_hint(self):
		todo = self._make_todo()
		trig = self._make_script_trigger(body="x = 1", event="on_update")
		self._plant_script_body(trig, 'x = "{}".format(1)\n')
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name, status="Failed")
		self.assertEqual(len(rows), 1)
		self.assertEqual(
			rows[0].summary,
			"script error: SyntaxError - .format is blocked in the sandbox; "
			"use an f-string or % formatting (save not blocked)",
		)

	def test_real_sandbox_error_gets_the_hint(self):
		# Locks _UNSAFE_ATTR_RE to Frappe's real message, not a copy of it.
		from frappe.tests.classes.context_managers import enable_safe_exec
		from frappe.utils.safe_exec import safe_exec

		with enable_safe_exec():
			with self.assertRaises(SyntaxError) as cm:
				safe_exec('x = "a".format(1)', None, {})
		self.assertEqual(
			engine._error_summary("script error", cm.exception),
			"script error: SyntaxError - .format is blocked in the sandbox; "
			"use an f-string or % formatting (save not blocked)",
		)

	def test_other_unsafe_attribute_names_get_no_hint(self):
		self.assertEqual(
			engine._error_summary("script error", SyntaxError("__class__ is an unsafe attribute")),
			"script error: SyntaxError (save not blocked)",
		)
		self.assertEqual(
			engine._error_summary("script error", SyntaxError("x format is an unsafe attribute")),
			"script error: SyntaxError (save not blocked)",
		)
		self.assertEqual(
			engine._error_summary("script error", SyntaxError("format_map is an unsafe attribute")),
			"script error: SyntaxError - .format_map is blocked in the sandbox; "
			"use an f-string or % formatting (save not blocked)",
		)

	def test_nonblockable_validation_error_summary_is_class_only(self):
		todo = self._make_todo()
		trig = self._make_script_trigger(body='frappe.throw("SECRET-123 leaked")', event="on_update")
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")  # must not raise
		rows = self._activities(trig.name, status="Failed")
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].summary, "script error: ValidationError (save not blocked)")
		self.assertNotIn("SECRET-123", rows[0].summary)

	def test_failed_summaries_stay_within_the_cap(self):
		long_name = "K" * 500
		out = engine._error_summary("script error", type(long_name, (Exception,), {})("x"))
		self.assertLessEqual(len(out), 200)
		todo = self._make_todo()
		trig = self._make_script_trigger(body="x = 1", event="on_update")
		self._plant_script_body(trig, 'x = "{}".format(1)\n')
		with patch(EXEC_FLAG, return_value=True):
			engine.dispatch(todo, "on_update")
		for row in self._activities(trig.name, status="Failed"):
			self.assertLessEqual(len(row.summary), 200)

	def test_blocked_message_is_prefixed_with_trigger_name(self):
		# Review P2: the blocked user should be told which automation stopped them.
		self._make_script_trigger(body='frappe.throw("no discounts")', event="validate")
		todo = frappe.get_doc({"doctype": "ToDo", "description": "blocked"})
		with patch(EXEC_FLAG, return_value=True), patch("frappe.enqueue"):
			try:
				todo.insert(ignore_permissions=True)
				self.fail("expected the save to be blocked")
			except frappe.ValidationError as e:
				self.assertIn("[Automation:", str(e))
				self.assertIn("no discounts", str(e))

	def test_llm_after_commit_enqueue_dedupes_to_last_snapshot(self):
		trig = self._make_llm_trigger()
		todo = self._make_todo(description="first-marker")
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")
		todo.description = "second-marker"
		engine.dispatch(todo, "on_update")
		self.assertGreaterEqual(len(self._llm_queue()), 2)
		with patch("frappe.enqueue") as enq:
			engine._flush_llm_queue()
		self.assertEqual(enq.call_count, 1)
		kwargs = enq.call_args.kwargs
		self.assertEqual(enq.call_args.args[0], "jarvis.triggers.llm_action.run_llm_action")
		self.assertEqual(kwargs["trigger"], trig.name)
		self.assertEqual(kwargs["docname"], todo.name)
		self.assertEqual(kwargs["doc_event"], "on_update")
		self.assertEqual(kwargs["timeout"], 180)
		self.assertIn("second-marker", kwargs["snapshot_json"])
		self.assertNotIn("first-marker", kwargs["snapshot_json"])
		# flush cleared the request queue
		self.assertFalse(getattr(frappe.local, "_jarvis_trigger_llm_queue", None))

	def _burst(self, count):
		todos = [self._make_todo(description=f"burst-{i}") for i in range(count)]
		self._clear_llm_queue()
		for todo in todos:
			engine.dispatch(todo, "on_update")

	def test_a_burst_queues_only_up_to_the_cap_and_the_skip_marker(self):
		# #1563: the cap is also counted when a job is queued, so a bulk insert does not
		# queue one job per document. cap + 1 are queued: the last one writes the day's
		# single Skipped row when it runs.
		self._make_llm_trigger(cap=2)
		self._burst(6)
		with patch("frappe.enqueue") as enq:
			engine._flush_llm_queue()
		self.assertEqual(enq.call_count, 3)
		self._burst(2)  # the budget is used up: nothing is even snapshotted
		self.assertEqual(self._llm_queue(), [])

	def test_a_rolled_back_burst_takes_no_queue_budget(self):
		self._make_llm_trigger(cap=1)
		self._burst(3)
		engine._drop_llm_queue()  # what a rollback runs
		self._burst(3)
		with patch("frappe.enqueue") as enq:
			engine._flush_llm_queue()
		self.assertEqual(enq.call_count, 2)

	def test_a_cache_failure_still_queues_every_job(self):
		# The queue count is a guard, not the authority: losing it must not lose jobs.
		self._make_llm_trigger(cap=1)
		self._burst(3)
		with (
			patch.object(llm_action, "bump", side_effect=ConnectionError("cache down")),
			patch("frappe.enqueue") as enq,
		):
			engine._flush_llm_queue()
		self.assertEqual(enq.call_count, 3)

	def test_a_job_for_a_disabled_trigger_gives_its_slot_back(self):
		trig = self._make_llm_trigger(cap=1)
		self._burst(2)
		with patch("frappe.enqueue"):
			engine._flush_llm_queue()
		self.assertEqual(llm_action.queued_count(trig.name), 2)
		frappe.db.set_value(TRIGGER, trig.name, "enabled", 0, update_modified=False)
		llm_action.run_llm_action(
			trigger=trig.name,
			doctype="ToDo",
			docname="x",
			doc_event="on_update",
			snapshot_json="{}",
			fired_by="Administrator",
		)
		self.assertEqual(llm_action.queued_count(trig.name), 1)

	def test_llm_snapshot_filters_private_keys(self):
		self._make_llm_trigger()
		todo = self._make_todo()
		self._clear_llm_queue()
		engine.dispatch(todo, "on_update")
		snapshot = self._llm_queue()[-1].snapshot_json
		self.assertNotIn('"__islocal"', snapshot)
		self.assertNotIn('"_user_tags"', snapshot)

	def test_llm_snapshot_drops_fields_above_permlevel_0(self):
		# The LLM's summary is shown to every reader of the record, so it must not
		# be built from a field some of them can't see, in the parent or a row.
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Snapshot",
				"company_name": "Hidden Co",
				"email_ids": [{"email_id": "hidden@example.com", "is_primary": 1}],
			}
		)
		parent_df = frappe.get_meta("Contact").get_field("company_name")
		child_df = frappe.get_meta("Contact Email").get_field("email_id")
		with patch.object(parent_df, "permlevel", 1), patch.object(child_df, "permlevel", 2):
			snapshot = json.loads(engine._snapshot_json(contact))
		self.assertEqual(snapshot["first_name"], "Snapshot")
		self.assertNotIn("company_name", snapshot)
		self.assertEqual(snapshot["email_ids"][0]["is_primary"], 1)
		self.assertNotIn("email_id", snapshot["email_ids"][0])

	def test_depth_guard_stops_recursion(self):
		trig = self._make_llm_trigger()
		todo = self._make_todo()
		self._clear_llm_queue()
		frappe.flags._jarvis_trigger_depth = 3
		try:
			engine.dispatch(todo, "on_update")
		finally:
			frappe.flags._jarvis_trigger_depth = 0
		self.assertEqual([j for j in self._llm_queue() if j.trigger == trig.name], [])

	def test_unsupported_event_is_ignored(self):
		self._make_llm_trigger()
		todo = self._make_todo()
		self._clear_llm_queue()
		engine.dispatch(todo, "on_change")
		self.assertEqual(self._llm_queue(), [])

	def test_cache_busts_on_trigger_change(self):
		trig = self._make_llm_trigger()
		rows = (engine._triggers_map().get("ToDo") or {}).get("on_update") or []
		self.assertIn(trig.name, [r["name"] for r in rows])
		trig.reload()
		trig.enabled = 0
		trig.save(ignore_permissions=True)
		rows = (engine._triggers_map().get("ToDo") or {}).get("on_update") or []
		self.assertNotIn(trig.name, [r["name"] for r in rows])


# --------------------------------------------------------------------------- #
# LLM action job
# --------------------------------------------------------------------------- #
class TestRunLLMAction(_TriggerTestCase):
	def _run(self, trig, snapshot='{"description": "x"}'):
		llm_action.run_llm_action(
			trigger=trig.name,
			doctype="ToDo",
			docname="some-todo",
			doc_event="on_update",
			snapshot_json=snapshot,
			fired_by="Administrator",
		)

	def test_success_via_llm_task_writes_success_activity(self):
		trig = self._make_llm_trigger()
		with (
			patch(LLM_TASK_COMPLETE, return_value="All good.") as task,
			patch(OPENROUTER_COMPLETE) as oc,
		):
			self._run(trig)
		self.assertEqual(task.call_count, 1)
		self.assertEqual(oc.call_count, 0)  # gateway succeeded -> no fallback attempt
		prompt, fenced = task.call_args.args[0], task.call_args.args[1]
		self.assertIn("Check this todo for problems.", prompt)
		self.assertIn("ToDo some-todo", prompt)
		self.assertIn("on_update", prompt)
		self.assertIn("<untrusted-data", fenced)
		self.assertIn('"description": "x"', fenced)
		# The untrusted snapshot only ever reaches the fenced input, never prompt.
		self.assertNotIn('"description": "x"', prompt)
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Success")
		self.assertEqual(rows[0].summary, "All good.")

	def test_tool_not_available_falls_back_to_openrouter_when_key_configured(self):
		trig = self._make_llm_trigger()
		with (
			patch(
				LLM_TASK_COMPLETE, side_effect=LLMTaskNotAvailableError("Tool not available: llm-task")
			) as task,
			# Explicit key check (never inferred from a translated error string).
			patch("jarvis.chat.voice._credentials", return_value=("or-key-123", "some/model")),
			patch(OPENROUTER_COMPLETE, return_value="Fallback finding.") as oc,
		):
			self._run(trig)
		self.assertEqual(task.call_count, 1)
		self.assertEqual(oc.call_count, 1)
		messages = oc.call_args.args[0]
		self.assertEqual(messages[0]["role"], "system")
		self.assertIn("<untrusted-data", messages[1]["content"])
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Success")
		self.assertEqual(rows[0].summary, "Fallback finding.")

	def test_tool_not_available_without_key_records_update_message(self):
		trig = self._make_llm_trigger()
		with (
			patch(LLM_TASK_COMPLETE, side_effect=LLMTaskNotAvailableError("Tool not available: llm-task")),
			patch("jarvis.chat.voice._credentials", return_value=("", "some/model")),
			patch(OPENROUTER_COMPLETE) as oc,
		):
			self._run(trig)
		self.assertEqual(oc.call_count, 0)  # no key -> never even attempts the OpenRouter call
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")
		self.assertEqual(rows[0].summary, llm_action.NO_AGENT_UPDATE_MESSAGE)
		self.assertNotIn("Speech-to-text", rows[0].summary)

	def test_other_gateway_error_writes_failed_activity_without_raising(self):
		trig = self._make_llm_trigger()
		with (
			patch(LLM_TASK_COMPLETE, side_effect=LLMTaskError("llm-task request timed out")),
			patch(OPENROUTER_COMPLETE) as oc,
		):
			self._run(trig)  # must not raise
		self.assertEqual(oc.call_count, 0)  # a non-availability error never falls back
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")
		# Raw error text goes to detail (managers only); the summary is fixed.
		self.assertEqual(rows[0].summary, llm_action._LLM_FAILED_SUMMARY)
		self.assertIn("timed out", rows[0].detail)

	def test_llm_task_error_text_never_reaches_the_summary(self):
		# The summary is readable and LIKE-searchable by non-managers. A malformed
		# model response can carry record values, so only a fixed text may land there.
		trig = self._make_llm_trigger()
		with patch(LLM_TASK_COMPLETE, side_effect=LLMTaskError("malformed response: SECRET-123")):
			self._run(trig)  # must not raise
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")
		self.assertEqual(rows[0].summary, llm_action._LLM_FAILED_SUMMARY)
		self.assertNotIn("SECRET-123", rows[0].summary)
		self.assertIn("SECRET-123", rows[0].detail)

	def test_safe_constant_errors_keep_their_own_summary(self):
		self.assertEqual(
			llm_action._SAFE_SUMMARIES,
			frozenset({llm_action.NO_AGENT_UPDATE_MESSAGE, llm_action.lookups.TIMEOUT_MESSAGE}),
		)
		trig = self._make_llm_trigger()
		with patch.object(llm_action, "_complete", return_value=(None, llm_action.lookups.TIMEOUT_MESSAGE)):
			self._run(trig)
		rows = self._activities(trig.name)
		self.assertEqual(rows[0].summary, llm_action.lookups.TIMEOUT_MESSAGE)
		self.assertEqual(rows[0].detail, llm_action.lookups.TIMEOUT_MESSAGE)

	def test_untyped_client_exception_writes_failed_activity_without_raising(self):
		# jarvis#1426 review finding: llm_task_complete can raise outside its own
		# typed contract (e.g. frappe.get_cached_doc("Jarvis Settings") hitting a
		# DoesNotExistError / DB error) - that must still resolve to a Failed
		# activity, never escape run_llm_action.
		trig = self._make_llm_trigger()
		with (
			patch(LLM_TASK_COMPLETE, side_effect=frappe.DoesNotExistError("Jarvis Settings")) as task,
			patch(OPENROUTER_COMPLETE) as oc,
		):
			self._run(trig)  # must not raise
		self.assertEqual(task.call_count, 1)
		self.assertEqual(oc.call_count, 0)  # an untyped failure never falls back either
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")
		self.assertTrue(rows[0].summary)

	def test_daily_cap_skips_with_one_skipped_marker(self):
		trig = self._make_llm_trigger(cap=1)
		with patch(LLM_TASK_COMPLETE, return_value="ok") as task:
			self._run(trig)  # 1 -> runs
			self._run(trig)  # 2 == cap+1 -> one Skipped marker
			self._run(trig)  # 3 -> silent
		self.assertEqual(task.call_count, 1)
		rows = self._activities(trig.name)
		self.assertEqual(sorted(r.status for r in rows), ["Skipped", "Success"])
		skipped = next(r for r in rows if r.status == "Skipped")
		self.assertIn("daily LLM cap reached (1)", skipped.summary)

	def test_engine_peek_reads_the_published_count_against_the_current_cap(self):
		trig = self._make_llm_trigger(cap=1)
		row = {"name": trig.name, "llm_daily_cap": 1}
		with patch(LLM_TASK_COMPLETE, return_value="ok"):
			self._run(trig)  # == cap
			self.assertFalse(engine._llm_cap_reached(row))
			self._run(trig)  # cap+1
		self.assertEqual(llm_action.daily_count(trig.name), 2)
		self.assertTrue(engine._llm_cap_reached(row))
		self.assertFalse(engine._llm_cap_reached({**row, "llm_daily_cap": 5}))

	def test_missing_or_disabled_trigger_is_silent(self):
		with patch(LLM_TASK_COMPLETE, return_value="ok") as task:
			llm_action.run_llm_action(
				trigger="no-such-trigger-zz",
				doctype="ToDo",
				docname="x",
				doc_event="on_update",
				snapshot_json="{}",
				fired_by="Administrator",
			)
			trig = self._make_llm_trigger()
			frappe.db.set_value(TRIGGER, trig.name, "enabled", 0, update_modified=False)
			self._run(trig)
		self.assertEqual(task.call_count, 0)
		self.assertEqual(self._activities(trig.name), [])


# --------------------------------------------------------------------------- #
# LLM action job with read-only lookups (jarvis-admin-v2#608)
# --------------------------------------------------------------------------- #
class TestRunLLMActionLookups(_TriggerTestCase):
	# Customer (ERPNext) is outside the frappe/jarvis apps, so the REAL app rule lets it through.
	LOOKUP = {"lookup": {"tool": "list", "args": {"doctype": "Customer"}}}

	def _run(self, trig):
		llm_action.run_llm_action(
			trigger=trig.name,
			doctype="ToDo",
			docname="some-todo",
			doc_event="on_update",
			snapshot_json='{"description": "x"}',
			fired_by="Administrator",
		)

	def tearDown(self):
		super().tearDown()
		for email in getattr(self, "_users", []):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, ignore_permissions=True, force=True)
		frappe.db.commit()

	def _owned_by_new_user(self, trig):
		"""Hand ``trig`` to a throwaway enabled System User with no extra roles."""
		email = f"trig-lookup-{frappe.generate_hash(length=8)}@example.com"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Lookup",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
		self._users = [*getattr(self, "_users", []), email]
		frappe.db.set_value(TRIGGER, trig.name, "owner", email, update_modified=False)
		return email

	def test_off_by_default_makes_the_single_string_call(self):
		trig = self._make_llm_trigger()
		self.assertEqual(frappe.db.get_value(TRIGGER, trig.name, "llm_allow_lookups"), 0)
		with patch(LLM_TASK_COMPLETE, return_value="All good.") as task:
			self._run(trig)
		self.assertEqual(task.call_count, 1)
		self.assertEqual(task.call_args.kwargs, {"timeout": 60})
		self.assertIn("JSON string literal", task.call_args.args[0])
		rows = self._activities(trig.name)
		self.assertEqual(
			(rows[0].status, rows[0].summary, rows[0].detail), ("Success", "All good.", "All good.")
		)

	def test_lookup_runs_as_the_owner_then_the_finding_is_recorded(self):
		trig = self._make_llm_trigger(lookups=1)
		owner = self._owned_by_new_user(trig)
		seen = []

		def fake_get_list(doctype, **kwargs):
			seen.append(frappe.session.user)
			return [{"name": "CUST-SECRET-ROW"}]

		with (
			patch(LLM_TASK_COMPLETE, side_effect=[self.LOOKUP, {"finding": "One open todo."}]) as task,
			patch("jarvis.tools.get_list.get_list", side_effect=fake_get_list),
		):
			self._run(trig)
		self.assertEqual(seen, [owner])
		self.assertEqual(frappe.session.user, "Administrator")
		self.assertEqual(task.call_count, 2)
		self.assertTrue(task.call_args_list[0].kwargs["expect_object"])
		self.assertIn("CUST-SECRET-ROW", task.call_args_list[1].args[1])
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual((rows[0].status, rows[0].summary), ("Success", "One open todo."))
		self.assertIn("Rounds: 2", rows[0].detail)
		self.assertIn("list Customer: 1 row", rows[0].detail)
		self.assertNotIn("CUST-SECRET-ROW", rows[0].detail)

	def test_permission_refusal_is_fed_back_and_the_finding_still_lands(self):
		from jarvis.exceptions import PermissionDeniedError

		trig = self._make_llm_trigger(lookups=1)
		with (
			patch(LLM_TASK_COMPLETE, side_effect=[self.LOOKUP, {"finding": "Could not check."}]) as task,
			patch(
				"jarvis.tools.get_list.get_list",
				side_effect=PermissionDeniedError("no read permission on Customer"),
			),
		):
			self._run(trig)  # must not raise
		self.assertIn("no read permission on Customer", task.call_args_list[1].args[1])
		rows = self._activities(trig.name)
		self.assertEqual((rows[0].status, rows[0].summary), ("Success", "Could not check."))
		self.assertIn("refused: no read permission on Customer", rows[0].detail)

	def test_owner_without_read_permission_gets_a_refusal_from_the_real_tool(self):
		# A role-less owner cannot read Journal Entry, and
		# get_list is NOT patched, so this exercises the real permission check.
		trig = self._make_llm_trigger(lookups=1)
		self._owned_by_new_user(trig)
		lookup = {"lookup": {"tool": "list", "args": {"doctype": "Journal Entry"}}}
		with patch(LLM_TASK_COMPLETE, side_effect=[lookup, {"finding": "No access."}]) as task:
			self._run(trig)
		self.assertIn("no read permission on Journal Entry", task.call_args_list[1].args[1])
		rows = self._activities(trig.name)
		self.assertEqual((rows[0].status, rows[0].summary), ("Success", "No access."))
		self.assertIn("refused: no read permission on Journal Entry", rows[0].detail)
		self.assertEqual(frappe.session.user, "Administrator")

	def test_a_long_reply_cannot_push_the_marker_out_of_detail(self):
		from jarvis.triggers import lookups

		trig = self._make_llm_trigger(lookups=1)
		owner = self._owned_by_new_user(trig)
		long_reply = "x" * (engine._DETAIL_CHAR_CAP + 500)
		with patch(LLM_TASK_COMPLETE, return_value={"finding": long_reply}):
			self._run(trig)
		detail = self._activities(trig.name)[0].detail
		self.assertTrue(detail.startswith(lookups.lookup_marker(owner)))
		self.assertEqual(len(detail), engine._DETAIL_CHAR_CAP)

	def test_framework_doctype_is_refused_by_the_app_rule_end_to_end(self):
		trig = self._make_llm_trigger(lookups=1)
		self._owned_by_new_user(trig)
		lookup = {"lookup": {"tool": "list", "args": {"doctype": "ToDo"}}}
		with (
			patch(LLM_TASK_COMPLETE, side_effect=[lookup, {"finding": "Refused."}]) as task,
			patch("jarvis.tools.get_list.get_list") as read,
		):
			self._run(trig)
		read.assert_not_called()
		self.assertIn("ToDo cannot be looked up", task.call_args_list[1].args[1])
		self.assertEqual(self._activities(trig.name)[0].status, "Success")

	def test_gateway_error_after_a_lookup_writes_a_failed_row_with_the_lookup_note(self):
		from jarvis.triggers import lookups

		trig = self._make_llm_trigger(lookups=1)
		self._owned_by_new_user(trig)
		with (
			patch(LLM_TASK_COMPLETE, side_effect=[self.LOOKUP, LLMTaskError("llm-task request timed out")]),
			patch("jarvis.tools.get_list.get_list", return_value=[{"name": "T1"}]),
		):
			self._run(trig)  # must not raise
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")
		self.assertEqual(rows[0].summary, llm_action._LLM_FAILED_SUMMARY)
		self.assertIn("timed out", rows[0].detail)
		self.assertIn(lookups.LOOKUP_MARKER, rows[0].detail)
		self.assertIn("list Customer: 1 row", rows[0].detail)

	def test_llm_task_error_after_a_lookup_keeps_the_marker_leading_detail(self):
		from jarvis.triggers import lookups

		trig = self._make_llm_trigger(lookups=1)
		owner = self._owned_by_new_user(trig)
		with (
			patch(
				LLM_TASK_COMPLETE,
				side_effect=[self.LOOKUP, LLMTaskError("malformed response: SECRET-123")],
			),
			patch("jarvis.tools.get_list.get_list", return_value=[{"name": "T1"}]),
		):
			self._run(trig)  # must not raise
		rows = self._activities(trig.name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Failed")
		self.assertEqual(rows[0].summary, llm_action._LLM_FAILED_SUMMARY)
		self.assertNotIn("SECRET-123", rows[0].summary)
		self.assertTrue(rows[0].detail.startswith(lookups.lookup_marker(owner)))
		self.assertIn("SECRET-123", rows[0].detail)

	def test_out_of_time_writes_a_failed_row_without_raising(self):
		from jarvis.triggers import lookups

		trig = self._make_llm_trigger(lookups=1)
		with patch(LLM_TASK_COMPLETE) as task, patch.object(lookups, "TOTAL_BUDGET_S", 0):
			self._run(trig)  # must not raise
		self.assertEqual(task.call_count, 0)
		rows = self._activities(trig.name)
		self.assertEqual((rows[0].status, rows[0].summary), ("Failed", lookups.TIMEOUT_MESSAGE))


class TestRunLLMActionHold(_TriggerTestCase):
	"""An evaluation that fires during an image-update hold waits for it, outside the job."""

	def setUp(self):
		super().setUp()
		frappe.cache().delete_value(llm_action._HELD_KEY)

	def tearDown(self):
		frappe.cache().delete_value(llm_action._HELD_KEY)
		super().tearDown()

	def _run(self, trig):
		llm_action.run_llm_action(
			trigger=trig.name,
			doctype="ToDo",
			docname="some-todo",
			doc_event="on_update",
			snapshot_json='{"description": "x"}',
			fired_by="Administrator",
		)

	def test_held_evaluation_waits_then_runs_once_the_hold_lifts(self):
		trig = self._make_llm_trigger()
		with (
			patch.object(llm_action, "_hold_active", return_value=True),
			patch(LLM_TASK_COMPLETE) as task,
		):
			self._run(trig)
		task.assert_not_called()
		self.assertEqual(llm_action.daily_count(trig.name), 0, "a held evaluation uses no daily slot")
		self.assertEqual(self._activities(trig.name), [])

		with (
			patch.object(llm_action, "_hold_active", return_value=True),
			patch("frappe.enqueue") as enq,
			patch("jarvis.maintenance_notice.enqueue_refresh") as refresh,
		):
			self.assertEqual(llm_action.release_held()["kept"], 1)
		enq.assert_not_called()
		refresh.assert_called_once()  # the hold can lift with no chat open to notice it

		with (
			patch.object(llm_action, "_hold_active", return_value=False),
			patch("frappe.enqueue") as enq,
		):
			self.assertEqual(llm_action.release_held()["released"], 1)
		self.assertEqual(enq.call_count, 1)
		self.assertEqual(enq.call_args.kwargs["trigger"], trig.name)
		self.assertTrue(enq.call_args.kwargs["held_since"], "the wait carries over a re-hold")
		self.assertEqual(frappe.cache().llen(llm_action._HELD_KEY), 0)

	def test_evaluation_held_past_the_limit_is_skipped_with_a_reason(self):
		trig = self._make_llm_trigger()
		with (
			patch.object(llm_action, "_hold_active", return_value=True),
			patch("jarvis.maintenance_notice.enqueue_refresh"),
		):
			self._run(trig)
			later = llm_action.time.time() + llm_action.HOLD_MAX_WAIT_S + 60
			with patch("time.time", return_value=later):
				out = llm_action.release_held()
		self.assertEqual(out["skipped"], 1)
		rows = self._activities(trig.name)
		self.assertEqual([r.status for r in rows], ["Skipped"])
		self.assertEqual(rows[0].summary, llm_action.HOLD_SKIPPED_MESSAGE)

	def test_a_failed_requeue_keeps_the_evaluation_held(self):
		trig = self._make_llm_trigger()
		with (
			patch.object(llm_action, "_hold_active", return_value=True),
			patch("jarvis.maintenance_notice.enqueue_refresh"),
		):
			self._run(trig)
		with (
			patch.object(llm_action, "_hold_active", return_value=False),
			patch("frappe.enqueue", side_effect=RuntimeError("redis down")),
		):
			out = llm_action.release_held()
		self.assertEqual((out["released"], out["kept"]), (0, 1))
		self.assertEqual(frappe.cache().llen(llm_action._HELD_KEY), 1)

	def test_skipping_a_disabled_trigger_writes_no_row_and_gives_the_slot_back(self):
		trig = self._make_llm_trigger()
		with (
			patch.object(llm_action, "_hold_active", return_value=True),
			patch("jarvis.maintenance_notice.enqueue_refresh"),
		):
			self._run(trig)
			frappe.db.set_value("Jarvis Trigger", trig.name, "enabled", 0)
			later = llm_action.time.time() + llm_action.HOLD_MAX_WAIT_S + 60
			with (
				patch("time.time", return_value=later),
				patch.object(llm_action, "_release_queue_slot") as release,
			):
				self.assertEqual(llm_action.release_held()["skipped"], 1)
		release.assert_called_once_with(trig.name)
		self.assertEqual(self._activities(trig.name), [])
