"""Scratch probe module (never in a PR): the read paths that the port must not change, and the test id list.

`test_capture_is_deterministic` builds a small fixture twice (own helper file, a copy of the version-15 base
fixture, so both trees run the same fixture bytes), reads it through `sources.read_obligations`,
`banks.read_bank_balances` and `permissions.visible_names`, and prints one canonical JSON line `PCAL_CAPTURE`.
Names are replaced by labels in creation order, the dates are fixed and the row ids are listed apart
(`PCAL_CAPTURE_IDS`), because only the ids may differ between the trees (D-1). The two fixture sets must give
equal output in one run.

S6 extension (plan 5.3 capture): `capture()` also records the four places where S6 changes behaviour on purpose,
under keys that start with `s6:`. A reading of those keys on the base tree and on the candidate must differ exactly as
declared: `s6:d1:*` (D-S6-1, tied ledger lines get the `name` order key), `s6:d2:*` (D-S6-2, a multi-book side whose
ledger is over the size cap, `MAX_LEDGER_ROWS` patched to 0, refuses `too_large` on the candidate and on v16, and
`multibook_unsupported` on the v15 base: the probe runs before the book check), `s6:d4:*` (D-S6-4, an audited `"*"` hook path is kept),
`s6:m1:*` (a user whose roles give no read on the ledger: today's read and the router refuse alike in both trees; the
eligibility answer is `ledger_unreadable` on the candidate on Frappe 15 and `fallback:eligibility_unknown` on the base),
`s6:class_a:*` (a user with the role Accounts Manager only, with empty and with populated Supplier Group / Customer Group /
Territory columns: eligible and served like today when empty on the candidate; refused exactly as today when populated),
`s6:mode_on:*` (mode `on`, served company: the base refuses `too_large` at router step `v15`, the candidate serves the
reader's result, which must equal `s6:lifted:*`, today's read with the guards lifted). Every other key must be equal.

`test_the_id_list` runs `pcal_probe_idlist.py` in a fresh interpreter and prints its `PCAL_IDS` lines.
"""

import json
import os
import subprocess
import sys
import tempfile
from time import monotonic
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import banks, eligibility, permissions, read_log, routing, shadow, sources
from jarvis.payment_calendar.errors import CalendarSourceUnavailable, ReaderFallback
from jarvis.tests.pcal_probe_fixtures import CalendarFixtures

AUDITED_QUERY_HOOK = (
	"erpnext.stock.doctype.company_restriction.company_restriction.get_inherited_permission_query_conditions"
)
KEY = "k" * 44
AS_OF = "2031-06-15"
WINDOW = ("2031-06-01", "2031-07-31")
SIDES = ("Payable", "Receivable")
SAVEPOINT = "pcal_probe_capture"
# Base modules that cannot load without a site (plan 6.2, measured on the v15 base): their ids come from the
# base round's log.
NO_SITE_LESS = {
	"test_get_employee_shift_real_hrms",
	"test_holiday_touch_api",
	"test_holiday_touch_boot",
	"test_holiday_touch_cache",
	"test_holiday_touch_explain",
	"test_holiday_touch_force",
	"test_holiday_touch_policy",
	"test_holiday_touch_pwa_boot",
	"test_holiday_touch_record_shown",
	"test_holiday_touch_report",
	"test_holiday_touch_resolve",
	"test_private_network_outbound",
	"test_gateway_harness_config",
}


def outcome(call, refusals=()):
	"""The result, or the class and refusal code of an expected refusal. Any other exception is a fault: it raises."""
	try:
		return {"ok": call()}
	except refusals as exc:
		return {"raised": type(exc).__name__, "code": getattr(exc, "code", None)}


def build():
	fx = CalendarFixtures()
	fx.today = AS_OF
	fx.fiscal_year()
	frappe.cache().hdel("fiscal_years", fx.company)
	names = {
		"Payable": [
			fx.invoice((100, 50), side="Payable", paid=30),
			fx.invoice((75,), side="Payable"),
			fx.invoice((10, 20), side="Payable", offset=-3),
		],
		"Receivable": [
			fx.invoice((200,), side="Receivable", paid=20),
			fx.invoice((40, 60), side="Receivable", offset=-5),
		],
	}
	fx.gl(1000)
	fx.gl(-250)
	return (
		fx,
		names,
		{"manager": fx.user("Accounts Manager"), "user": fx.user("Accounts User")},
	)


def strip_ids(value, ids):
	"""The value with each `id` entry of a mapping removed and listed in `ids`, in reading order."""
	if isinstance(value, dict):
		kept = {}
		for key, item in value.items():
			if key == "id":
				ids.append(item)
			else:
				kept[key] = strip_ids(item, ids)
		return kept
	if isinstance(value, (list, tuple)):
		return [strip_ids(item, ids) for item in value]
	return value


def tied_lines(fx):
	"""Two self-referencing ledger lines of one journal, same day and party, with different projects."""
	journal = fx.prefix + "Journal"
	for suffix, project in (("TieB", "Project B"), ("TieA", "Project A")):
		fx.insert(
			"Payment Ledger Entry",
			suffix,
			company=fx.company,
			posting_date=AS_OF,
			account_type="Payable",
			account=fx.payable,
			account_currency="INR",
			party_type="Supplier",
			party=fx.supplier,
			voucher_type="Journal Entry",
			voucher_no=journal,
			against_voucher_type="Journal Entry",
			against_voucher_no=journal,
			amount=50,
			amount_in_account_currency=50,
			delinked=0,
			project=project,
		)
	return (fx.payable, "Journal Entry", journal, fx.supplier)


def capture_tied_lines():
	"""D-S6-1: the ORDER BY tail of the ledger query and the project the last line of a tie writes."""
	fx = CalendarFixtures()
	fx.today = AS_OF
	fx.fiscal_year()
	frappe.cache().hdel("fiscal_years", fx.company)
	key = tied_lines(fx)

	def read():
		engine = sources._run_engine(
			sources._report_class(),
			sources._engine_filters(fx.company, AS_OF),
			"Payable",
			*WINDOW,
		)
		order = str(engine.ple_query).rsplit("ORDER BY", 1)[1]
		tail = order.replace('"', "").replace("`", "").replace(" ", "").split(",")
		return {
			"order_tail": tail,
			"project": engine.voucher_balance[tuple(key)].project,
		}

	return fx, outcome(read, (CalendarSourceUnavailable,))


def capture_multibook():
	"""D-S6-2: a multi-book side as it is, and with the ledger size cap (`MAX_LEDGER_ROWS`) patched to 0.

	The size probe `_ledger_rows_exceed` is what runs before the book check on a reader major (the voucher guard
	runs later, in `build_data`, so it cannot show the change). `plain` refuses `multibook_unsupported` in both
	trees; `ledger_cap_0` refuses `too_large` on v16 and on the candidate, `multibook_unsupported` on the v15 base.
	"""
	fx = CalendarFixtures()
	fx.today = AS_OF
	fx.fiscal_year()
	frappe.cache().hdel("fiscal_years", fx.company)
	fx.invoice((100,), side="Payable")
	frappe.db.set_value(
		"Payment Ledger Entry",
		fx.prefix + "InvoicePLE1",
		"finance_book",
		"Alternative book",
	)
	args = (fx.company, "Payable", AS_OF, *WINDOW)
	plain = outcome(lambda: sources.read_obligations(*args), (CalendarSourceUnavailable,))
	with patch.object(sources, "MAX_LEDGER_ROWS", 0):
		capped = outcome(lambda: sources.read_obligations(*args), (CalendarSourceUnavailable,))
	return fx, {"plain": plain, "ledger_cap_0": capped}


def capture_audited_hook(user):
	"""D-S6-4: the scope reasons of a user without a Company permission when the audited `"*"` query hook is registered."""
	real = frappe.get_hooks

	def get_hooks(hook=None, *args, **kwargs):
		found = real(hook, *args, **kwargs)
		if hook == "permission_query_conditions":
			return {**found, "*": [*found.get("*", []), AUDITED_QUERY_HOOK]}
		return found

	frappe.set_user(user)
	try:
		with patch("frappe.get_hooks", get_hooks):
			return outcome(lambda: permissions.incomplete_scope_reasons())
	finally:
		frappe.set_user("Administrator")


def capture_no_ledger_read(fx):
	"""M1: a user whose role gives no read on the Payment Ledger Entry, mode `on`, the guard patched to 0.

	Today's v15 read raises before its guard (the ledger match conditions refuse the user), so the router never
	reaches the reader; both trees must answer alike. The eligibility answer is recorded apart (`reasons`).
	"""
	user = fx.user("Desk User")
	frappe.set_user(user)
	captured = {}
	try:
		settings = routing.ReaderSettings("on", (fx.company,), ())
		args = (fx.company, "Receivable", AS_OF, *WINDOW)
		captured["today"] = outcome(lambda: sources.read_obligations(*args), (Exception,))
		records = []
		with (
			patch.object(routing, "reader_settings", lambda **_: settings),
			patch.dict(frappe.conf, {"encryption_key": KEY}),
			patch.object(sources, "MAX_VOUCHERS", 0),
		):
			try:
				captured["mode_on"] = outcome(
					lambda: routing.read_side(
						sources.read_obligations,
						*args,
						started=monotonic(),
						outcomes=records,
					),
					(Exception,),
				)
			finally:
				for name in (
					routing.memo_key(fx.company, "Receivable"),
					routing.inflight_key(fx.company, "Receivable"),
				):
					frappe.cache.execute_command("DEL", name)
				for number in range(routing.READER_SLOTS):
					frappe.cache.execute_command("DEL", routing.slot_key(number))
		captured["path"] = (records[0].get("path"), records[0].get("step"), records[0].get("fallback"))
		try:
			captured["reasons"] = {"ok": eligibility.reader_ineligibility(fx.company, "Receivable", [])}
		except ReaderFallback as exc:
			captured["reasons"] = {"raised": "ReaderFallback", "code": exc.reason}
	finally:
		frappe.set_user("Administrator")
	return captured


def capture_ledger_roles(fx):
	"""M1 with real roles: Purchase User and Accounts User read Payable today; the eligibility answer is recorded.

	Expected on the v15 candidate: Accounts User has the ledger read (eligible apart from other reasons), Purchase
	User may not (`ledger_unreadable`, and today's read refuses it as well). Nothing is asserted here: the two
	trees are compared offline.
	"""
	captured = {}
	for role in ("Purchase User", "Accounts User"):
		frappe.set_user(fx.user(role))
		try:
			args = (fx.company, "Payable", AS_OF, *WINDOW)
			captured[role] = {"today": outcome(lambda: sources.read_obligations(*args), (Exception,))}
			try:
				captured[role]["reasons"] = {
					"ok": eligibility.reader_ineligibility(fx.company, "Payable", [])
				}
			except ReaderFallback as exc:
				captured[role]["reasons"] = {"raised": "ReaderFallback", "code": exc.reason}
		finally:
			frappe.set_user("Administrator")
	return captured


def capture_accounts_manager_only(fx, user):
	"""Class A of the first v15 probe: a user with the role Accounts Manager only.

	On Frappe 15 that role has no read on Supplier Group, Customer Group and Territory. Phase `a` (empty columns):
	today serves the user; the candidate reader serves it too. Phase `b` (the columns hold a value): today raises
	`PermissionError`, the reader raises the same on its rows and the router answers today's refusal. Both phases
	record today's read, the lifted read and the routed read (mode `on`, the guard patched to 0) as that user.
	"""
	captured = {}
	settings = routing.ReaderSettings("on", (fx.company,), ())
	for phase in ("a", "b"):
		if phase == "b":
			frappe.db.set_value("Supplier", fx.supplier, "supplier_group", "All Supplier Groups")
			frappe.db.set_value(
				"Customer",
				fx.customer,
				{"customer_group": "All Customer Groups", "territory": "All Territories"},
			)
		for side in SIDES:
			args = (fx.company, side, AS_OF, *WINDOW)
			records = []
			frappe.set_user(user)
			try:
				entry = {
					"today": outcome(lambda: sources.read_obligations(*args), (Exception,)),
					"lifted": outcome(lambda: shadow.today_unguarded(*args), (Exception,)),
				}
				with (
					patch.object(routing, "reader_settings", lambda **_: settings),
					patch.dict(frappe.conf, {"encryption_key": KEY}),
					patch.object(sources, "MAX_VOUCHERS", 0),
				):
					try:
						entry["routed"] = outcome(
							lambda: routing.read_side(
								sources.read_obligations,
								*args,
								started=monotonic(),
								outcomes=records,
							),
							(Exception,),
						)
					finally:
						for name in (
							routing.memo_key(fx.company, side),
							routing.inflight_key(fx.company, side),
						):
							frappe.cache.execute_command("DEL", name)
						for number in range(routing.READER_SLOTS):
							frappe.cache.execute_command("DEL", routing.slot_key(number))
			finally:
				frappe.set_user("Administrator")
			record = records[0] if records else {}
			entry["record"] = {
				key: record.get(key) for key in ("path", "outcome", "step", read_log.EXCEPTION)
			}
			captured[f"s6:class_a:{phase}:{side}"] = entry
	return captured


def capture_mode_on(fx):
	"""Mode `on`, the company served, today's guard patched to 0: what the router returns, and today's lifted read."""
	captured = {}
	settings = routing.ReaderSettings("on", (fx.company,), ())
	for side in SIDES:
		records = []
		with (
			patch.object(routing, "reader_settings", lambda **_: settings),
			patch.dict(frappe.conf, {"encryption_key": KEY}),
			patch.object(sources, "MAX_VOUCHERS", 0),
		):
			try:
				captured[f"s6:mode_on:{side}"] = outcome(
					lambda side=side: routing.read_side(
						sources.read_obligations,
						fx.company,
						side,
						AS_OF,
						*WINDOW,
						started=monotonic(),
						outcomes=records,
					),
					(CalendarSourceUnavailable,),
				)
			finally:
				for name in (
					routing.memo_key(fx.company, side),
					routing.inflight_key(fx.company, side),
				):
					frappe.cache.execute_command("DEL", name)
				for number in range(routing.READER_SLOTS):
					frappe.cache.execute_command("DEL", routing.slot_key(number))
		record = records[0] if records else {}
		captured[f"s6:mode_on_record:{side}"] = {
			key: record.get(key) for key in ("path", "outcome", "step", "fallback", "fallback_detail")
		}
		captured[f"s6:lifted:{side}"] = outcome(
			lambda side=side: shadow.today_unguarded(fx.company, side, AS_OF, *WINDOW),
			(CalendarSourceUnavailable,),
		)
	return captured


def assert_a_real_capture(captured):
	"""The capture holds data and the expected refusals, so two equal captures cannot both be empty or errors."""
	for side in SIDES:
		rows = captured[f"obligations:{side}"]["ok"]["rows"]
		assert rows, f"no {side} rows were captured"
		assert captured[f"too_large:{side}"]["code"] == "too_large", captured[f"too_large:{side}"]
		assert captured[f"missing_company:{side}"]["raised"] == "DoesNotExistError", captured
	assert captured["bank"]["ok"]["accounts"], "no bank balance was captured"
	assert captured["s6:d1:tied_lines"]["ok"]["project"], "the tied lines were not read"
	multibook = captured["s6:d2:multibook"]
	assert multibook["plain"]["code"] == "multibook_unsupported", multibook
	# v16 and the candidate refuse `too_large` (the probe runs first); only the v15 base still checks the books first.
	assert multibook["ledger_cap_0"]["code"] in ("too_large", "multibook_unsupported"), multibook
	if frappe.__version__.startswith("16"):
		assert multibook["ledger_cap_0"]["code"] == "too_large", multibook
	reasons = captured["s6:d4:scope_reasons"]
	assert "ok" in reasons, reasons
	if frappe.__version__.startswith("16"):
		assert reasons["ok"] == [], (
			reasons
		)  # the audited path is dropped for a user without a Company permission
	else:
		assert reasons["ok"] in ([], ["custom_accounting_scope"]), reasons  # base: [], candidate: kept
	no_read = captured["s6:m1:no_ledger_read"]
	for key in ("today", "mode_on"):
		assert no_read[key].get("raised") == "PermissionError", (key, no_read[key])
	assert no_read["path"][0] == "today", no_read["path"]
	assert "ok" in no_read["reasons"] or no_read["reasons"].get("raised") == "ReaderFallback", no_read
	for role, record in captured["s6:m1:roles"].items():
		assert "today" in record and ("ok" in record["reasons"] or "raised" in record["reasons"]), (
			role,
			record,
		)
	for phase in ("a", "b"):
		for side in SIDES:
			entry = captured[f"s6:class_a:{phase}:{side}"]
			record = entry["record"]
			if record["path"] == "reader":
				assert entry["routed"] == entry["lifted"], (
					phase,
					side,
					"the reader's reply is not today's lifted read",
				)
			else:
				assert entry["routed"].get("code") == "too_large", (phase, side, entry["routed"])
			if frappe.__version__.startswith("15") and phase == "b":
				# Frappe 15 raises for a populated unreadable column in both trees; the user is never served.
				assert entry["today"].get("raised") == "PermissionError", (side, entry["today"])
				assert record["path"] == "today", (side, record)
			else:
				assert "ok" in entry["today"], (phase, side, entry["today"])
	for side in SIDES:
		lifted = captured[f"s6:lifted:{side}"]
		assert lifted["ok"]["rows"], f"no lifted {side} rows"
		record, routed = captured[f"s6:mode_on_record:{side}"], captured[f"s6:mode_on:{side}"]
		assert record["path"], "the router recorded no path"
		if record["path"] == "reader":
			assert routed == lifted, f"{side}: the reader's reply is not today's lifted read"
		else:
			assert routed.get("code") == "too_large", (side, routed)
			assert record["step"] == "v15", (
				side,
				record,
			)  # only the v15 base refuses at the router's `v15` step
	for name, value in captured.items():
		if name.startswith("visible:") and name.endswith(":manager"):
			assert value["ok"], f"{name} is empty"


def capture():
	fx, names, users = build()
	captured = {}
	for side in SIDES:
		captured[f"obligations:{side}"] = outcome(
			lambda side=side: sources.read_obligations(fx.company, side, AS_OF, *WINDOW)
		)
		with patch.object(sources, "MAX_VOUCHERS", 0):
			captured[f"too_large:{side}"] = outcome(
				lambda side=side: sources.read_obligations(fx.company, side, AS_OF, *WINDOW),
				(CalendarSourceUnavailable,),
			)
		captured[f"missing_company:{side}"] = outcome(
			lambda side=side: sources.read_obligations("No Such Company", side, AS_OF, *WINDOW),
			(frappe.DoesNotExistError,),
		)
	captured["bank"] = outcome(lambda: banks.read_bank_balances(fx.company, [fx.bank], AS_OF))
	for label, user in users.items():
		frappe.set_user(user)
		try:
			for side, doctype in (
				("Payable", "Purchase Invoice"),
				("Receivable", "Sales Invoice"),
			):
				captured[f"visible:{doctype}:{label}"] = outcome(
					lambda doctype=doctype, side=side: sorted(permissions.visible_names(doctype, names[side]))
				)
		finally:
			frappe.set_user("Administrator")
	prefixes = [fx.prefix]
	tied_fx, captured["s6:d1:tied_lines"] = capture_tied_lines()
	multibook_fx, captured["s6:d2:multibook"] = capture_multibook()
	prefixes += [tied_fx.prefix, multibook_fx.prefix]
	captured["s6:d4:scope_reasons"] = capture_audited_hook(users["manager"])
	captured["s6:m1:no_ledger_read"] = capture_no_ledger_read(fx)
	captured["s6:m1:roles"] = capture_ledger_roles(fx)
	captured.update(capture_accounts_manager_only(fx, users["manager"]))
	captured.update(capture_mode_on(fx))
	text = json.dumps(captured, sort_keys=True, default=str)
	for prefix in prefixes:
		text = text.replace(prefix, "<P>").replace(prefix.lower(), "<p>")
	ids = []
	canonical = strip_ids(json.loads(text), ids)
	assert_a_real_capture(canonical)
	assert ids, "no row id was captured"
	return canonical, ids


class TestProbeCapture(TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)
		self.addCleanup(self.rollback)

	def rollback(self):
		frappe.local.form_dict = frappe._dict()
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point=SAVEPOINT)

	def test_capture_is_deterministic(self):
		first, first_ids = capture()
		second, second_ids = capture()
		print("PCAL_CAPTURE " + json.dumps(first, sort_keys=True), flush=True)
		print("PCAL_CAPTURE_IDS " + json.dumps(first_ids), flush=True)
		self.assertEqual(first, second)
		self.assertEqual(len(first_ids), len(second_ids))

	def test_the_id_list(self):
		script = os.path.join(os.path.dirname(__file__), "pcal_probe_idlist.py")
		done = subprocess.run(
			[sys.executable, script, os.path.abspath(frappe.local.sites_path)],
			capture_output=True,
			text=True,
			timeout=900,
			cwd=tempfile.gettempdir(),
			check=False,
		)
		records = []
		for line in done.stdout.splitlines():
			if line.startswith("PCAL_IDS "):
				print(line, flush=True)
				records.append(json.loads(line[len("PCAL_IDS ") :]))
		self.assertEqual(done.returncode, 0, done.stderr[-2000:])
		loaded = [record for record in records if "tests" in record]
		self.assertTrue(loaded, "the id lister printed no loaded module")
		self.assertTrue(all(record["tests"] for record in loaded), "a loaded module has no test")
		unexpected = sorted(
			r["module"] for r in records if "load_error" in r and r["module"] not in NO_SITE_LESS
		)
		self.assertEqual(unexpected, [], "a module that should load site-less did not")
