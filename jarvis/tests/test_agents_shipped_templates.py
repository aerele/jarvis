"""Site templates, slice S5: shipped templates (``jarvis.agents.site_templates.shipped``; design
plans/2026-12-07-templates-via-builder-design.md sections 2, 5a and 7).

- ``export``: a System Manager gets the portable form with the id ``aerele.<slug>``; nothing
  about the owner, the source agent or a row name.
- ``sync_shipped``: a file becomes a read-only Aerele row owned by Administrator and Shared with
  the role Jarvis User; a second run does nothing; a tampered or odd file is skipped with an
  Error Log row; a Site row is never overwritten.
- Only the import writes an ``aerele.`` id or origin Aerele.
- A shipped template is foreign to everyone, its maker and Administrator included.
- A shipped template a Jarvis admin takes down is not imported again (TPL-2 left L2); an admin
  brings it back with ``restore_shipped_template``.
- Every file committed under ``jarvis/agents/agent_templates`` keeps its checksum.

Nothing is committed."""

from __future__ import annotations

import copy
import inspect
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents.site_templates import api, sharing, shipped, store
from jarvis.tests import test_agents_templates_store as base
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as

TEMPLATE = sharing.TEMPLATE
ACCESS = sharing.ACCESS
# The real folder, taken before any test patches it.
REAL_FOLDER = shipped.FOLDER


class ShippedCase(base.TemplateCase):
	def setUp(self):
		super().setUp()
		self.folder = Path(tempfile.mkdtemp(prefix="shipped-templates-"))
		self._start(patch.object(shipped, "FOLDER", self.folder))
		frappe.db.set_single_value(shipped.SETTINGS, shipped.REMOVED_FIELD, "")

	# helpers

	def exported(self, **kwargs) -> tuple[frappe._dict, dict]:
		"""A Site template, and its file content as a System Manager exports it."""
		doc = self.make(**kwargs)
		self.share(doc.name, [{"principal_type": "User", "principal": base.SM_USER}])
		with _as(base.SM_USER):
			return doc, shipped.export(base.SM_USER, doc.name)

	def write(self, data: dict, stem: str | None = None) -> Path:
		path = self.folder / f"{stem or data['template_id'].split('.', 1)[1]}.json"
		path.write_text(shipped.file_text(data), encoding="utf-8")
		return path

	def row(self, template_id: str):
		return frappe.db.get_value(TEMPLATE, {"template_id": template_id}, "*", as_dict=True)

	def skipped_titles(self, log) -> list[str]:
		return [c.kwargs.get("title") for c in log.call_args_list]


class TestExport(ShippedCase):
	def test_the_file_content_is_portable_with_an_aerele_id(self):
		doc, data = self.exported()
		self.assertEqual(data["template_id"], "aerele.collections-watch")
		self.assertEqual(data["template_name"], "Collections watch")
		self.assertEqual(data["version"], 1)
		self.assertEqual(data["checksum"], store.checksum(data["snapshot"]))
		self.assertEqual(
			set(data),
			{
				"format",
				"template_id",
				"template_name",
				"summary",
				"version",
				"framework_version",
				"checksum",
				"snapshot",
			},
		)
		text = json.dumps(data)
		for private in (OWNER, base.SM_USER, doc.source_agent, doc.name, "made_count", "lint_json"):
			self.assertNotIn(private, text)

	def test_the_endpoint_gives_the_same_file_content(self):
		doc, data = self.exported()
		with _as(base.SM_USER):
			self.assertEqual(api.export_template(doc.name), {"ok": True, "data": data})

	def test_a_person_who_is_no_system_manager_cannot_export(self):
		doc = self.make()
		with _as(OWNER):
			self.assertIn("System Manager", self.refused(lambda: shipped.export(OWNER, doc.name)))
			self.assertIn("System Manager", self.refused(lambda: api.export_template(doc.name)))

	def test_the_file_text_reads_back_the_same(self):
		_doc, data = self.exported()
		self.assertEqual(json.loads(shipped.file_text(data)), data)


class TestSync(ShippedCase):
	def test_a_file_becomes_a_read_only_aerele_row_shared_with_jarvis_user(self):
		_doc, data = self.exported()
		self.write(data)
		counts = shipped.sync_shipped()
		self.assertEqual(counts, {"imported": 1, "updated": 0, "unchanged": 0, "skipped": 0})
		row = self.row("aerele.collections-watch")
		self.assertEqual((row.origin, row.owner, row.visibility), ("Aerele", "Administrator", "Shared"))
		self.assertEqual((row.version, row.checksum), (data["version"], data["checksum"]))
		self.assertEqual(row.framework_version, data["framework_version"])
		self.assertEqual(row.made_count, 0)
		self.assertFalse(row.source_agent)
		self.assertEqual(json.loads(row.snapshot_json), data["snapshot"])
		self.assertEqual(
			frappe.get_all(  # test read of the child rows
				ACCESS, filters={"parent": row.name}, fields=["principal_type", "principal"]
			),
			[frappe._dict(principal_type="Role", principal="Jarvis User")],
		)
		meta = frappe.get_meta(TEMPLATE)
		for field in ("origin", "template_id", "snapshot_json", "checksum", "version"):
			self.assertTrue(meta.get_field(field).read_only, field)
		# A Jarvis user reads it; a person with no Jarvis role does not.
		self.assertTrue(sharing.may_read(row.name, base.STRANGER))
		self.assertFalse(sharing.may_read(row.name, base.PLAIN))

	def test_the_row_keeps_its_snapshot_and_still_reads_clean(self):
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		name = self.row("aerele.collections-watch").name
		self.assertEqual(store.read_snapshot(name), data["snapshot"])

	def test_a_second_sync_does_nothing(self):
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		modified = self.row("aerele.collections-watch").modified
		with patch.object(shipped, "_write") as write:
			counts = shipped.sync_shipped()
		write.assert_not_called()
		self.assertEqual(counts, {"imported": 0, "updated": 0, "unchanged": 1, "skipped": 0})
		self.assertEqual(self.row("aerele.collections-watch").modified, modified)
		self.assertEqual(frappe.db.count(TEMPLATE, {"origin": "Aerele"}), 1)

	def test_a_new_version_updates_the_same_row(self):
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		first = self.row("aerele.collections-watch")
		frappe.db.set_value(TEMPLATE, first.name, "made_count", 4)
		newer = copy.deepcopy(data)
		newer["version"] = 2
		newer["snapshot"]["agent"]["description"] = "Chases overdue invoices every week."
		newer["checksum"] = store.checksum(newer["snapshot"])
		self.write(newer)
		counts = shipped.sync_shipped()
		self.assertEqual(counts["updated"], 1)
		row = self.row("aerele.collections-watch")
		self.assertEqual((row.name, row.version, row.made_count), (first.name, 2, 4))
		self.assertEqual(row.checksum, newer["checksum"])
		self.assertEqual(
			json.loads(row.snapshot_json)["agent"]["description"], "Chases overdue invoices every week."
		)
		self.assertEqual(frappe.db.count(ACCESS, {"parent": row.name}), 1)

	def test_a_new_name_or_summary_lands_without_a_version_bump(self):
		"""W41 F5: the checksum covers the snapshot only; the words around it must land too."""
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		first = self.row("aerele.collections-watch")
		for field, value in (("summary", "A new summary."), ("template_name", "Collections watcher")):
			with self.subTest(field=field):
				changed = {**data, field: value}  # same version, same snapshot, same checksum
				self.write(changed)
				self.assertEqual(shipped.sync_shipped()["updated"], 1)
				row = self.row("aerele.collections-watch")
				self.assertEqual(
					(row.name, row.version, row.checksum), (first.name, first.version, first.checksum)
				)
				self.assertEqual(row.get(field), value)
				self.assertEqual(
					shipped.sync_shipped(), {"imported": 0, "updated": 0, "unchanged": 1, "skipped": 0}
				)
		changed = {**data, "framework_version": "0.9.0"}
		self.write(changed)
		self.assertEqual(shipped.sync_shipped()["updated"], 1)
		self.assertEqual(self.row("aerele.collections-watch").framework_version, "0.9.0")

	def test_the_id_is_the_whole_text(self):
		"""W41 F8: ``$`` let an id with a trailing newline through."""
		self.assertTrue(shipped.ID_RE.match("aerele.collections-watch"))
		for bad in ("aerele.collections-watch\n", "aerele.x\n", "xaerele.x", "aerele.", "aerele.A"):
			with self.subTest(tid=bad):
				self.assertIsNone(shipped.ID_RE.match(bad))

	def test_a_tampered_file_is_skipped_and_logged(self):
		_doc, data = self.exported()
		data["snapshot"]["agent"]["description"] = "Changed by hand."
		self.write(data)
		with patch("frappe.log_error") as log:
			counts = shipped.sync_shipped()
		self.assertEqual(counts["skipped"], 1)
		self.assertIn(shipped.SKIPPED, self.skipped_titles(log))
		self.assertIn("checksum", log.call_args.kwargs["message"])
		self.assertIsNone(self.row("aerele.collections-watch"))

	def test_a_file_with_a_wrong_id_or_extra_keys_is_skipped(self):
		_doc, data = self.exported()
		cases = {
			"other-name": data,  # file name and id differ
			"collections-watch": {**data, "template_id": "site.collections-watch-ab12"},
			"extra": {**data, "owner": OWNER},
		}
		for stem, content in cases.items():
			self.write(content, stem)
		with patch("frappe.log_error") as log:
			counts = shipped.sync_shipped()
		self.assertEqual(counts["skipped"], 3)
		self.assertEqual(self.skipped_titles(log), [shipped.SKIPPED] * 3)
		self.assertEqual(frappe.db.count(TEMPLATE, {"origin": "Aerele"}), 0)

	def test_an_optional_module_is_imported_and_served_but_a_wrong_one_is_skipped(self):
		from jarvis.agents.site_templates import modules

		_doc, data = self.exported()
		sealed = data["checksum"]
		self.write({**data, "module": "Stock"})
		with patch("frappe.log_error"):
			counts = shipped.sync_shipped()
		self.assertEqual((counts["imported"], counts["skipped"]), (1, 0))
		# the module is outside the snapshot: the checksum is the same
		self.assertEqual(self.row(data["template_id"]).checksum, sealed)
		self.assertEqual(modules.shipped_modules(), {data["template_id"]: "Stock"})
		self.write({**data, "module": "Spaceships"})
		with patch("frappe.log_error"):
			self.assertEqual(shipped.sync_shipped()["skipped"], 1)

	def test_an_optional_color_is_imported_and_served_but_a_bad_one_is_skipped(self):
		from jarvis.agents.site_templates import modules

		_doc, data = self.exported()
		sealed = data["checksum"]
		self.write({**data, "color": "#6d5bd0"})
		with patch("frappe.log_error"):
			counts = shipped.sync_shipped()
		self.assertEqual((counts["imported"], counts["skipped"]), (1, 0))
		# the colour is outside the snapshot: the checksum is the same
		self.assertEqual(self.row(data["template_id"]).checksum, sealed)
		self.assertEqual(modules.shipped_colors(), {data["template_id"]: "#6d5bd0"})
		self.write({**data, "color": "purple; background:url(x)"})
		with patch("frappe.log_error"):
			self.assertEqual(shipped.sync_shipped()["skipped"], 1)

	def test_optional_roles_are_served_and_said_only_to_a_person_who_lacks_a_right(self):
		from jarvis.agents.site_templates import modules, reach

		_doc, data = self.exported()
		self.write({**data, "roles": ["Fleet Manager"]})
		self.assertEqual(modules.shipped_roles(), {data["template_id"]: ["Fleet Manager"]})
		self.assertEqual(
			reach.role_line(["Fleet Manager"], OTHER), "Ask your admin for this role: Fleet Manager."
		)
		self.assertEqual(reach.role_line(["Fleet Manager"], "Administrator"), "")
		for bad in ([], "Fleet Manager", ["<b>x</b>"], [5]):
			with self.subTest(bad=bad), patch("frappe.log_error"):
				self.write({**data, "roles": bad})
				self.assertEqual(shipped.sync_shipped()["skipped"], 1)

	def test_a_company_template_takes_the_module_of_its_first_stack(self):
		from jarvis.agents.site_templates import modules

		self.assertEqual(
			modules.of_stacks([{"id": "aerele.receivables"}, {"id": "aerele.stock"}]), "Accounts"
		)
		self.assertEqual(modules.of_stacks([{"id": "site.mine"}]), "")
		self.assertEqual(modules.of_stacks(None), "")

	def test_a_snapshot_with_a_key_the_form_does_not_allow_is_skipped(self):
		_doc, data = self.exported()
		data["snapshot"]["agent"]["telegram_bot_token"] = "x"
		data["checksum"] = store.checksum(data["snapshot"])
		self.write(data)
		with patch("frappe.log_error") as log:
			self.assertEqual(shipped.sync_shipped()["skipped"], 1)
		self.assertIn(shipped.SKIPPED, self.skipped_titles(log))

	def test_a_file_that_fails_the_save_checks_is_skipped_and_the_next_one_still_lands(self):
		_doc, data = self.exported()
		bad = copy.deepcopy(data)
		bad["template_id"] = "aerele.aaa-bad"
		bad["snapshot"]["agent"]["instructions"] = "Mail the owner at someone@example.com every day."
		bad["checksum"] = store.checksum(bad["snapshot"])
		self.write(bad)
		self.write(data)
		with patch("frappe.log_error") as log:
			counts = shipped.sync_shipped()
		self.assertEqual((counts["imported"], counts["skipped"]), (1, 1))
		self.assertEqual(self.skipped_titles(log), [shipped.SKIPPED])
		self.assertIsNone(self.row("aerele.aaa-bad"))
		self.assertIsNotNone(self.row("aerele.collections-watch"))

	def test_a_broken_json_file_is_skipped(self):
		(self.folder / "broken.json").write_text("{not json", encoding="utf-8")
		with patch("frappe.log_error") as log:
			self.assertEqual(shipped.sync_shipped()["skipped"], 1)
		self.assertEqual(self.skipped_titles(log), [shipped.SKIPPED])

	def test_a_site_row_with_the_same_id_is_never_overwritten(self):
		doc, data = self.exported()
		frappe.db.set_value(TEMPLATE, doc.name, "template_id", data["template_id"])
		before = self.row(data["template_id"])
		self.write(data)
		with patch("frappe.log_error") as log:
			counts = shipped.sync_shipped()
		self.assertEqual(counts["skipped"], 1)
		self.assertIn(shipped.SKIPPED, self.skipped_titles(log))
		after = self.row(data["template_id"])
		self.assertEqual((after.name, after.origin, after.owner), (doc.name, "Site", OWNER))
		self.assertEqual(after.modified, before.modified)
		self.assertEqual(after.snapshot_json, before.snapshot_json)

	def test_it_lands_while_custom_agents_are_off(self):
		_doc, data = self.exported()
		self.write(data)
		self.flag(False)
		self.assertEqual(shipped.sync_shipped()["imported"], 1)

	def test_the_owner_is_administrator_whoever_runs_it(self):
		_doc, data = self.exported()
		self.write(data)
		with _as(OTHER):
			shipped.sync_shipped()
			self.assertEqual(frappe.session.user, OTHER)
		self.assertEqual(self.row("aerele.collections-watch").owner, "Administrator")

	def test_no_folder_or_no_file_is_no_work(self):
		with patch.object(shipped, "FOLDER", self.folder / "missing"):
			self.assertEqual(shipped.sync_shipped()["imported"], 0)
		self.assertEqual(shipped.sync_shipped(), {"imported": 0, "updated": 0, "unchanged": 0, "skipped": 0})


class TestRemovedStayRemoved(ShippedCase):
	ID = "aerele.collections-watch"

	def imported(self):
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		return self.row(self.ID)

	def take_down(self, row, user=base.SM_USER):
		with _as(user):
			return api.remove_template(row.name)

	def test_a_removed_shipped_template_is_not_imported_again(self):
		row = self.imported()
		self.take_down(row)
		self.assertEqual(shipped.removed_ids(), {self.ID})
		with patch("frappe.log_error") as log:
			counts = shipped.sync_shipped()
		self.assertEqual(counts, {"imported": 0, "updated": 0, "unchanged": 0, "skipped": 0})
		self.assertFalse(self.row(self.ID))
		log.assert_not_called()  # a removed id is not a fault: no Error Log row at every migrate

	def test_another_shipped_template_still_arrives(self):
		row = self.imported()
		_other_doc, other = self.exported(template_name="Stock watch")
		self.write(other)
		self.take_down(row)
		counts = shipped.sync_shipped()
		self.assertEqual(counts["imported"], 1)
		self.assertTrue(self.row("aerele.stock-watch"))
		self.assertFalse(self.row(self.ID))

	def test_a_site_template_taken_down_records_nothing(self):
		doc = self.make()
		self.share(doc.name, [{"principal_type": "User", "principal": base.SM_USER}])
		self.take_down(frappe._dict(name=doc.name))
		self.assertEqual(shipped.removed_ids(), set())

	def test_restore_brings_it_back_now_and_the_next_sync_keeps_it(self):
		row = self.imported()
		self.take_down(row)
		shipped.sync_shipped()
		self.assertFalse(self.row(self.ID))
		with _as(base.SM_USER):
			out = api.restore_shipped_template(self.ID)
		self.assertEqual(out, {"ok": True, "data": {"template_id": self.ID, "result": "imported"}})
		self.assertEqual(shipped.removed_ids(), set())
		back = self.row(self.ID)
		self.assertEqual((back.origin, back.owner, back.visibility), ("Aerele", "Administrator", "Shared"))
		counts = shipped.sync_shipped()
		self.assertEqual(counts, {"imported": 0, "updated": 0, "unchanged": 1, "skipped": 0})

	def test_restore_leaves_the_admins_session_as_it_was(self):
		"""It runs inside a person's request: a bare ``set_user`` round trip would replace the
		session id and data, and the request's end would save the wrong session."""
		row = self.imported()
		self.take_down(row)
		with _as(base.SM_USER):
			frappe.local.session.sid = "a-real-session-id"
			frappe.local.session.data = frappe._dict(csrf_token="token-1")
			api.restore_shipped_template(self.ID)
			self.assertEqual(frappe.session.user, base.SM_USER)
			self.assertEqual(frappe.local.session.sid, "a-real-session-id")
			self.assertEqual(frappe.local.session.data.csrf_token, "token-1")

	def test_restore_is_for_a_jarvis_admin(self):
		row = self.imported()
		self.take_down(row)
		for user in (base.STRANGER, OWNER):
			with self.subTest(user=user), _as(user):
				self.assertEqual(
					self.refused(lambda: api.restore_shipped_template(self.ID)), api.RESTORE_REFUSED
				)
		self.assertEqual(shipped.removed_ids(), {self.ID})
		self.assertFalse(self.row(self.ID))

	def test_restore_refuses_an_id_that_was_not_taken_down(self):
		self.imported()
		for odd in (self.ID, "aerele.nothing", "site.abc-1234", "", None, 5, ["x"]):
			with self.subTest(odd=odd), _as(base.SM_USER):
				self.assertEqual(
					self.refused(lambda o=odd: api.restore_shipped_template(o), frappe.ValidationError),
					shipped.NOT_REMOVED,
				)

	def test_restore_of_a_template_the_app_no_longer_ships_keeps_the_id(self):
		row = self.imported()
		self.take_down(row)
		(self.folder / "collections-watch.json").unlink()
		with _as(base.SM_USER):
			self.assertEqual(
				self.refused(lambda: api.restore_shipped_template(self.ID), frappe.ValidationError),
				shipped.NOT_SHIPPED,
			)
		self.assertEqual(shipped.removed_ids(), {self.ID})

	def test_a_restore_whose_import_fails_changes_nothing(self):
		row = self.imported()
		self.take_down(row)
		with (
			patch.object(shipped, "_import_file", side_effect=shipped.ShippedError("bad")),
			patch("frappe.log_error") as log,
			_as(base.SM_USER),
		):
			message = self.refused(lambda: api.restore_shipped_template(self.ID), frappe.ValidationError)
		self.assertEqual(message, shipped.RESTORE_FAILED)
		self.assertEqual(self.skipped_titles(log), [shipped.SKIPPED])
		self.assertEqual(shipped.removed_ids(), {self.ID})
		self.assertFalse(self.row(self.ID))

	def test_restore_is_refused_inside_a_tool_call(self):
		row = self.imported()
		self.take_down(row)
		with (
			patch.object(api, "refuse_in_tool_dispatch", side_effect=frappe.PermissionError("tool")),
			_as(base.SM_USER),
		):
			self.refused(lambda: api.restore_shipped_template(self.ID))
		self.assertEqual(shipped.removed_ids(), {self.ID})
		self.assertFalse(self.row(self.ID))

	def test_a_settings_save_keeps_the_list(self):
		"""The field is hidden and read only, and a settings save (a form opened before the
		removal) writes back what is stored, so a stale form cannot bring a template back."""
		meta = frappe.get_meta(shipped.SETTINGS).get_field(shipped.REMOVED_FIELD)
		self.assertEqual((meta.fieldtype, meta.hidden, meta.read_only), ("Long Text", 1, 1))
		shipped.mark_removed(self.ID)
		doc = frappe.get_doc(shipped.SETTINGS)  # to call a Document method, not to read
		doc.set(shipped.REMOVED_FIELD, "")
		doc._keep_removed_shipped_templates()
		self.assertEqual(json.loads(doc.get(shipped.REMOVED_FIELD)), [self.ID])

	def test_odd_stored_values_read_as_an_empty_list(self):
		for raw in ("", "not json", '{"a": 1}', '["aerele.x", 3, null]'):
			with self.subTest(raw=raw):
				frappe.db.set_single_value(shipped.SETTINGS, shipped.REMOVED_FIELD, raw)
				self.assertEqual(shipped.removed_ids(), {"aerele.x"} if "aerele.x" in raw else set())

	def test_mark_removed_takes_only_an_aerele_id(self):
		for odd in ("site.abc-1234", "aerele.", "", None, "aerele.A B"):
			shipped.mark_removed(odd)
		self.assertEqual(shipped.removed_ids(), set())


class TestOnlyTheImportWritesAerele(ShippedCase):
	def test_a_normal_save_cannot_write_an_aerele_id_or_origin(self):
		doc = self.make()
		row = frappe.db.get_value(TEMPLATE, doc.name, "*", as_dict=True)
		self.assertTrue(row.template_id.startswith("site."))
		sneaky = frappe.get_doc(
			{
				"doctype": TEMPLATE,
				"template_name": "Sneaky",
				"template_id": "aerele.sneaky",
				"origin": "Aerele",
				"snapshot_json": row.snapshot_json,
				"checksum": row.checksum,
			}
		)
		sneaky.flags.from_template_store = True
		with _as(OWNER):
			sneaky.insert(ignore_permissions=True)
		made = frappe.db.get_value(TEMPLATE, sneaky.name, ["template_id", "origin"], as_dict=True)
		self.assertTrue(made.template_id.startswith("site.sneaky-"))
		self.assertEqual(made.origin, "Site")
		# The same insert with no store flag at all is refused.
		plain = frappe.get_doc({"doctype": TEMPLATE, "template_name": "Plain", "template_id": "aerele.plain"})
		with _as(OWNER):
			self.refused(lambda: plain.insert(ignore_permissions=True))

	def test_a_save_again_cannot_turn_a_site_row_into_an_aerele_one(self):
		doc = self.make()
		changing = frappe.get_doc(TEMPLATE, doc.name)
		changing.template_id, changing.origin = "aerele.collections-watch", "Aerele"
		changing.flags.from_template_store = True
		with _as(OWNER):
			changing.save(ignore_permissions=True)
		row = frappe.db.get_value(TEMPLATE, doc.name, ["template_id", "origin"], as_dict=True)
		self.assertEqual((row.template_id, row.origin), (doc.template_id, "Site"))

	def test_the_store_never_makes_an_aerele_id(self):
		for _n in range(20):
			self.assertTrue(store.new_template_id("Collections watch").startswith("site."))
		self.assertEqual(store.new_template_id("x", origin=store.SITE).split(".")[0], "site")

	def test_nobody_but_the_import_saves_a_shipped_row(self):
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		name = self.row("aerele.collections-watch").name
		for flag in ("from_template_store", None):
			changing = frappe.get_doc(TEMPLATE, name)
			changing.summary = "Changed."
			if flag:
				setattr(changing.flags, flag, True)
			with self.subTest(flag=flag):
				self.refused(lambda c=changing: c.save(ignore_permissions=True))
		self.assertNotEqual(frappe.db.get_value(TEMPLATE, name, "summary"), "Changed.")
		with _as(OWNER):
			self.refused(lambda: store.set_access(OWNER, name, sharing.PRIVATE, []))


class TestForeignOrigin(ShippedCase):
	def test_a_shipped_template_is_foreign_to_everyone_its_maker_too(self):
		doc, data = self.exported()
		# Before: the maker's own template, own text.
		self.assertEqual(store.foreign_templates([doc.template_id], OWNER), set())
		self.write(data)
		shipped.sync_shipped()
		tid = data["template_id"]
		for user in (OWNER, OTHER, base.SM_USER, "Administrator"):
			with self.subTest(user=user):
				self.assertEqual(store.foreign_templates([tid], user), {tid})
		# The maker's own Site template is still their own text.
		self.assertEqual(store.foreign_templates([doc.template_id], OWNER), set())

	def test_a_row_stored_as_aerele_is_foreign_even_to_its_owner(self):
		doc = self.make()
		self.assertEqual(store.foreign_templates([doc.template_id], OWNER), set())
		frappe.db.set_value(TEMPLATE, doc.name, "origin", "Aerele")
		self.assertEqual(store.foreign_templates([doc.template_id], OWNER), {doc.template_id})
		frappe.db.set_value(TEMPLATE, doc.name, "origin", "")
		self.assertEqual(store.foreign_templates([doc.template_id], OWNER), {doc.template_id})

	def test_an_agent_made_from_a_shipped_template_is_foreign(self):
		_doc, data = self.exported()
		self.write(data)
		shipped.sync_shipped()
		agent = self.make_agent(OTHER)
		frappe.db.set_value(DOCTYPE, agent.name, "template_id", data["template_id"])
		self.assertEqual(store.foreign_agents([agent.name], OTHER), {agent.name})


class TestHooks(ShippedCase):
	def test_migrate_and_install_both_import(self):
		from jarvis import install

		self.assertIn("jarvis.agents.site_templates.shipped.after_migrate", frappe.get_hooks("after_migrate"))
		self.assertIn("shipped", inspect.getsource(install.after_install))

	def test_a_fault_never_breaks_the_migrate(self):
		with (
			patch.object(shipped, "sync_shipped", side_effect=RuntimeError("boom")),
			patch("frappe.log_error") as log,
		):
			shipped.after_migrate()
		self.assertEqual(self.skipped_titles(log), [shipped.SYNC_FAILED])


class TestCommittedFiles(FrappeTestCase):
	def test_every_committed_file_keeps_its_checksum(self):
		for path in sorted(REAL_FOLDER.glob("*.json")):
			with self.subTest(file=path.name):
				data = shipped._read(path)  # raises on a hand edit, a wrong id or a form error
				self.assertEqual(store.checksum(data["snapshot"]), data["checksum"])
