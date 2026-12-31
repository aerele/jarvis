# Payment Calendar

## Payment Calendar v2 runbook

### Shared permission and pin checks (used by v2)

#### Batch permission check

`permissions.visible_names` uses `batch_permission.batch_visible` to check document permissions.
The batch and per-document paths apply the same permission rules. The site switch
`payment_calendar_batch_permission` defaults to 0, which uses the per-document path.

Enable the switch only on a self-hosted bench with shell access to `bench execute` and
`bench set-config`. Check that external tools cannot write `site_config.json`. An external
write could enable the switch again after a trip. A Redis restart or eviction can lose the
breaker key. Record both host checks and the differential result before enablement.

| Task | How |
| --- | --- |
| Turn on per site | Run the differential on the production copy of the site. After it passes, run `bench --site <site> set-config payment_calendar_batch_permission 1`. Run `status()` and check the user's permission plans. Jobs pick up the switch at the next job. Reads pick it up within 60 s. |
| Turn off | Run `bench --site <site> set-config payment_calendar_batch_permission 0`. The per-document path resumes. |
| Status | Run `bench --site <site> execute jarvis.payment_calendar.batch_permission.status`. |

`status(user=None)` returns `switch`, `breakers`, `latch_write_failed`, `pin_drift`,
`identity_failures`, `counters` and `plans`. Each breaker shows `doctype`, `reason` and
`set_at`. Each plan shows `mode` and `reason`. The command reads the site-day counters.
By default, `bench execute` gives the Administrator's plans. Pass the affected user to see
that user's plans.

```sh
bench --site <site> execute jarvis.payment_calendar.batch_permission.status --kwargs "{'user': '<user>'}"
```

| Fallback reason | Meaning |
| --- | --- |
| `switch_off`, `breaker`, `breaker_unknown` | The site switch is off, a breaker key exists, or Redis did not answer the breaker check. |
| `tripped` | A breaker trip earlier in the current request or job forces per-document checks. |
| `small_input` | The user has no User Permission and the input has four names or fewer. |
| `scope_users` | The user has a User Permission on a DocType other than Company. |
| `table_doctype`, `single_parent`, `virtual_parent`, `computed_table`, `virtual_child`, `no_table`, `no_column`, `custom_ptype`, `collation` | The evaluator cannot reproduce the permission check for this DocType's metadata or schema. |
| `controller_override` | The parent or child controller overrides a document read method outside the audited allowlist. |
| `entry_patched` | A pinned callable differs from the audited callable. |
| `pin_drift` | A pinned source definition changed. |
| `plan_error` | The plan failed to build. Check the `pcal_permission_plan_error` Error Log event. |

**Differential**

Run `bench --site <site> execute jarvis.payment_calendar.batch_permission.differential`
in its own process on the production copy of the site. Use a process with the original
Frappe callables. A wrapper on a pinned callable produces `entry_patched` and blocks the gate.

- `users` takes a list or tuple of user IDs. The default uses users with a User Permission,
  in last-login order, and up to five without one. Pass the affected user in this list.
- `names` takes `{user: {doctype: [names]}}`. The evaluator also selects owned documents,
  shared documents, child rows with an empty value or one outside the user's allowed values,
  and links to company-restricted masters. Each selector has a limit of 50,000 names.
- `expect_batch` defaults to Sales Invoice, Purchase Invoice, Payment Entry, Journal Entry,
  Customer and Supplier. `time_box_s` defaults to 4 h and is checked between users and
  doctypes. `show_users=True` shows user IDs in the result. The default shows keyed digests.

The differential compares the batch with `frappe.has_permission` per name. It runs with the
switch at 0 and after a trip. It rolls back and reports `plan_events` in the result. It writes
no breaker keys, site configuration, day counters or Error Log rows.

Require `gate_passed=True` before enablement. Check `gate_failed`, `differences`,
`names_cut` and `not_done` for the cause of a failed gate. At least one user must be
compared. Each required doctype must exercise the batch with names. The per-user and
per-doctype results show the mode, reason, compared counts and differences.

**Permission pin or identity failure**

- `status()` and `compatibility.permission_pin_drift()` give the drifted permission definitions.
  Search Error Log for `Payment Calendar batch permission pcal_permission_pin_drift`.
  The site uses `per_doc` with reason `pin_drift`. On v15 that reason is expected because
  there are no v15 permission pins.
- For an upstream change, audit the changed definitions against the blocks marked `Mirrors`
  in `batch_permission_eval.py` and `batch_permission_plan.py`. Add the new hash beside the
  old one with the upstream version in the comment. Run `jarvis.tests.test_batch_permission_pins`
  on the test site, restart the workers and run the differential again.
- Search Error Log for `Payment Calendar batch permission pcal_permission_identity` and match
  the failed IDs in `status()` with the rows in `compatibility.PERMISSION_LOOKUP`. With
  `entry_patched`, the site uses `per_doc`. Inspect the callable's source file in the
  affected process, for example `frappe.permissions.has_permission.__code__.co_filename`.
  Remove or replace the wrapper and run the differential again.

**Breaker trip**

A batch job that uses the sample check compares selected names with a fresh
`frappe.has_permission` call. A repeated difference trips the breaker. The breaker also
trips if the check times out during confirmation, if a second transient difference occurs
for the same doctype in one site day, or if the transient counter cannot be written.

A trip writes `permission_batch_trip`, records the doctype, time and reason in
`jarvis:pcal:permission_breaker:<doctype>` with no TTL, and sets
`payment_calendar_batch_permission` to 0 in `site_config.json`. The current request or
job also sets a local trip flag. The site config keeps the switch off after a Redis restart.
The key `jarvis:pcal:permission_breaker:_latch_write_failed` stops the batch for all doctypes
while a site-config write has failed or is deferred. Check `latch_write_failed` in `status()`.

If the job reports `source_changed`, check `permission_detail` for `permission_mismatch` or
`permission_mode_changed`. Search Error Log for
`Payment Calendar batch permission pcal_permission_batch_mismatch` and
`Payment Calendar batch permission pcal_permission_breaker`. The breaker event also records
a failed key write, a deferred config write or a failed config write. Check the
`permission_mismatch`, `permission_mismatch_transient:<doctype>` and `breaker_trip` day counters.

**Reset after a trip**

1. Run `bench --site <site> execute jarvis.payment_calendar.batch_permission.status`. If
   the switch is 1 and a breaker or failed latch exists, run
   `bench --site <site> set-config payment_calendar_batch_permission 0` first. If
   `site_config.json` is empty or invalid after an interrupted write, restore it from the
   site backup and check the switch again.
2. Use the doctype, reason and time to find the cause. Correct the cause before enablement.
3. Run `bench --site <site> execute jarvis.payment_calendar.batch_permission.reset_breaker`.
   It clears the breaker keys, failed latch and transient mismatch counters. Pass
   `doctype` to clear the affected doctype's key and counters. The switch stays off.
4. Run the differential on the site's production copy and confirm that it passes.
5. Run `bench --site <site> set-config payment_calendar_batch_permission 1`.
6. Restart the workers to refresh pin and controller results. Run `status()` again and check
   that the switch is 1 and the breaker, pin drift and identity failure lists are empty.

**Logs**

Search the Error Log's `method` field for `Payment Calendar batch permission <operation>`.
Operations include `pcal_permission_pin_drift`, `pcal_permission_identity`,
`pcal_permission_plan_error`, `pcal_permission_plan`, `pcal_permission_batch_mismatch` and
`pcal_permission_breaker`. The pin, identity and plan events deduplicate per message per day.
Mismatch and breaker events deduplicate per message for 300 s.

| Level | Line in `logs/payment_calendar.log` |
| --- | --- |
| ERROR | `permission_batch_trip doctype= reason= user= job=` |
| INFO | `permission_batch_reset doctype= user= breakers= counters=` |
| WARNING | `permission_breaker_unreadable error=<Class>` when the check returns `breaker_unknown` |
| ERROR or WARNING | `permission_event_unavailable operation= error=<Class>`. Mismatch and breaker events use ERROR. Other events use WARNING. |
| ERROR | `permission_differential_rollback_failed error=<Class>` |

**Revert the release.** Before you revert a release that introduced the batch permission check,
set `payment_calendar_batch_permission` to 0 and run `reset_breaker` on each affected site.
The site config and existing Error Log rows can stay when you return to code that predates the check.

**Frappe or ERPNext upgrade checklist**

1. Check `permission_pin_drift()` after the upgrade. A changed pin sends permission checks to `per_doc`.
2. Audit each change against the evaluator. Add the new hash beside the old hash and record the
   upstream version. Run `test_batch_permission_pins` and follow the reader pin procedure below.
3. Restart the workers. Run the differential and confirm that it passes before you rely on batch checks.

#### Reader pin bump

`compatibility._READER_PINS` stores the audited source hashes by Frappe and ERPNext
major version. `reader_pin_drift()` lists the definitions that differ from the installed
source. To list them on an affected site, run
`bench --site <site> execute jarvis.payment_calendar.compatibility.reader_pin_drift`.

1. Run `test_reader_pins_match_installed_source` in `test_payment_calendar_compatibility`.
   It prints the changed names and their current hashes.
2. Audit each upstream diff against the v2 code that uses the definition. Run
   `test_pcal_v2_r0a_exactness` to check v2 figures against the upstream reports per
   voucher and per term.
3. Add each new hash next to the old one under the affected major in
   `compatibility._READER_PINS`. Put the upstream commit in the comment. Audit v15
   separately before changing its pins.
4. Run the pin test again. Restart the web and background workers after deploy to
   refresh their pin results.

For v15, run the hotfix CI weekly and after each ERPNext v15 release. Record the date,
run ID, upstream SHAs and pin test result in the local `v15-pin-watch.md`. A skipped test
does not count as a pass. Open a pin bump pull request within five working days of a
failure. Verify the bump with the same upstream SHAs, merge it into develop, then
cherry-pick it to the hotfix branch for the v15 patch release.

#### Visibility

The SPA shows the Payment Calendar link (welcome screen) and card (Dashboards,
Saved tab) only when the boot flag `can_view_payment_calendar` is `true`.
`jarvis/www/jarvis.py` sets it from
`jarvis.payment_calendar.visibility.can_view_payment_calendar()`. A direct visit
to `/dashboards/payment-calendar` with the flag off redirects to
`/dashboards#saved` and shows an access notice. The flag is `true` only when all five rules
hold. The check runs in this order.

1. ERPNext is installed (`jarvis.chat.agent_installability.installed_apps`).
2. `change_sources.change_column("Payment Ledger Entry")` verifies that the ledger
   sort field is a supported change column and leads an index. The standard
   column is `modified` on v15 and `creation` on v16. The process remembers only a
   pass, keyed by site and Frappe and ERPNext versions. The next check retries a
   failed probe or ERPNext import.
3. At least one side passes `pcal_gate.side_open_for_role`. The user must be
   able to run the side's enabled standard report and have Read permission on
   its invoice type, Payment Entry, and Journal Entry. A Custom Role can give
   report access. If one side check raises an exception, the other can still pass.
4. The user's User Permissions leave access to the ledger entries of an allowed
   company unrestricted. Company limits alone can pass this check.
5. The user can see at least one Company (`frappe.get_list`).

The page card and chat hand-off hint are UX only. The v2 API gate is the
authority for System User status, Jarvis access, company access, and per-side
report and document read permissions. A disabled or missing report makes its
own side forbidden. Before migration, a missing Index State table gives
`temporarily_unavailable`. Reload the page to refresh the boot flag after a
role change.

The restricted path uses Frappe's list and document permission checks. Vouchers
need Read permission. Party IDs can use Select permission. A type that also
appears as a voucher in the build needs Read permission. The party name mask
uses the row's party type.

A user without Read permission on a ledger-only voucher type can see its
ledger rows under the AR/AP report rule. The user needs unrestricted Read
permission on the invoice type of each open side. On sites with native field
masking, the report must also show the ledger dates, currency and opening
status. Party checks still apply. A user with Read permission on the voucher
type keeps the document checks and can see fewer rows if a User Permission
limits those documents. Permission hooks and Permission Query scripts can
still send a user to the restricted path.

The open index always drops Receivable ledger rows whose party type is Employee
or NULL. The Accounts Receivable report applies that filter when it has a
Receivable Party Type. The format change starts one rebuild per company. While the old build
serves, the ledger rule stays off for each voucher type with one of these rows
or a row whose account type has changed since posting. Users with restricted
access may see "Calculating totals" for longer once after the update.

The check is quiet when ERPNext is absent, a report is missing, disabled or
inaccessible, or the Company list raises `frappe.PermissionError`. The
`jarvis.holiday_touch.report` helper rate-limits deferred Error Log rows to one
per site and kind per hour when Redis is available.

| Kind | Error Log title | When it occurs |
| --- | --- | --- |
| `payment_calendar_visibility:contract` | `Payment Calendar hidden: ledger change probe failed` | The ERPNext import or ledger change probe failed. The message includes the exception class and, for `SourceContractUnavailable`, the probe's column detail. |
| `payment_calendar_visibility:check` | `Payment Calendar visibility: report check failed` | A report check failed. The message identifies the report and the exception class. |
| `payment_calendar_visibility:check` | `Payment Calendar hidden: visibility check failed` | An unexpected error stopped the visibility check. The message contains the exception class. |
| `payment_calendar_visibility:boot` | `Payment Calendar visibility failed at boot` | An exception reached the boot handler in `jarvis/www/jarvis.py`. |

The check saves and restores `message_log` to keep its messages out of the
page response.

In the site console, run the checks as the affected user.

```python
# bench --site <site> console
import frappe
from jarvis.chat.agent_installability import installed_apps
from jarvis.payment_calendar import pcal_gate, visibility

frappe.set_user("<user>")
visibility.can_view_payment_calendar()
"erpnext" in installed_apps()
visibility._source_contract_ok()
pcal_gate.side_open_for_role("Payable")
pcal_gate.side_open_for_role("Receivable")
pcal_gate.ledger_scoped(None, frappe.session.user)
frappe.get_list("Company", pluck="name", limit=1)
```

If the source contract check fails, run the probe directly to see the current error.

```python
import erpnext
from jarvis.payment_calendar.open_index import change_sources

change_sources.change_column("Payment Ledger Entry")
```

Restart the workers to clear successful probe results after a change to the
source schema.

### Enable v2

The v2 launch sets both flags in `jarvis.payment_calendar.v2.constants` to `True` and adds the seven
scheduler entries, including the export janitor.

- `API_ENABLED` opens the nine v2 POST methods. While the flag is `False`, the methods return `forbidden`,
  also for Administrator and in developer mode.
- `TRIGGERS_ENABLED` opens the page-open actions. These actions record `last_opened` and request the first
  index build, a reconcile, or a delta. This flag also enables month warming and `scheduler_down` alerts.

### Go-live (switch)

#### Deploy v2

1. Deploy the v2 preparation releases in order. Confirm that the jarvis-persona hand-off contract
   is live before you enable the hand-off in code.
2. Deploy the v2 launch on one internal production site or bench for 3-7 days. From the bench directory,
   run `bench --site "$SITE" migrate` for each target site before you restart the workers and the
   scheduler. Migrate prepares the Index State schema and adds the Scheduled Job Type rows.
3. Use the same code for the general release. Release v15 with v16 when every `test_pcal_v2_*`,
   `test_payment_calendar_handoff_*` and `test_payment_calendar_visibility` module passes in v15 CI
   without skips. If the v15 checks are still pending or fail, release v16 first and v15 in the next
   release after its CI passes.

The tests did not measure performance at 100,000 vouchers per month.

#### Scheduled jobs and queues

Frappe names each Scheduled Job Type `schedule.pcal_*` and runs it on `default`. Frappe v15 ticks
every 60 s. Frappe v16 ticks every 240 s, so the actual times can differ from the cron times.

| Scheduled path | Cron | v15 cadence | v16 cadence | Work |
| --- | --- | --- | --- | --- |
| `jarvis.payment_calendar.v2.schedule.pcal_tick` | `*/5 * * * *` | every 5 min | every 4-8 min | Index upkeep and recovery |
| `jarvis.payment_calendar.v2.schedule.pcal_duck_turns` | `*/5 * * * *` | every 5 min | every 4-8 min | `duck.jobs.scheduled_turns` |
| `jarvis.payment_calendar.v2.schedule.pcal_export_janitor` | `*/10 * * * *` | every 10 min | every 8-12 min | `v2.export_job.janitor` |
| `jarvis.payment_calendar.v2.schedule.pcal_warm` | `*/10 * * * *` | every 10 min | every 8-12 min | `v2.warm.dispatch` |
| `jarvis.payment_calendar.v2.schedule.pcal_duck_janitor` | `7 * * * *` | hourly at :07 | hourly at :08 | `duck.parity.janitor` |
| `jarvis.payment_calendar.v2.schedule.pcal_daily` | `17 1 * * *` | daily at 01:17 | daily at 01:20 | Index retention, Build Summary retention and orphan cleanup |
| `jarvis.payment_calendar.v2.schedule.pcal_parity_due` | `17 1 * * *` | daily at 01:17 | daily at 01:20 | `duck.parity.weekly` with a per-company weekday |

Use the existing `default` and `long` workers. Confirm that the bench consumes both queues. The two
shared `BENCH_BUILD_SLOTS` limit LARGE index rebuilds and DuckDB builds together across the bench.
`jarvis.payment_calendar.open_index.bench_slots` manages these shared Redis leases.
Each site also limits itself to one LARGE index rebuild and `SITE_BUILDS` DuckDB builds. Small index
rebuilds use no bench slot. A parked index build gives up its worker. A DuckDB build that cannot get
a slot returns `busy` and can try again on the next turn. Holders renew their slots with each
heartbeat, at most 60 s apart. `pcal_tick` renews slots for live index chains waiting in RQ. If a
renewal fails, the index build parks at the next unit boundary or the DuckDB step ends with `busy`.

`pcal_tick` checks active companies (`ACTIVE_FOR`, 7 days) and builds in progress. It visits companies
eligible for a delta and builds in progress first. It visits the other companies in order of oldest
reconcile. It reserves 12 s of `TICK_BUDGET_S` (60 s) to queue reconciles for published indexes.
It queues at most `RECONCILES_PER_TICK` (4) reconciles and `PERIODIC_STARTS_PER_TICK` (1) periodic
rebuild per site per tick. Periodic rebuilds are due after
`REBUILD_EVERY` (28 days) plus up to `REBUILD_JITTER` (7 days) per company. `pcal_daily` uses `RETENTION`
(45 days) and drops at most `RETENTION_DROPS_PER_RUN` (20) inactive indexes per site. It checks again
under the row lock for a new activity stamp or a live page-open claim. It skips failed drops and
continues with the next candidates. A reopen after 7 days
idle requests a reconcile first. A reopen after a retention drop starts a first fill.

`pcal_parity_due` checks active companies daily. A pair is due on its company weekday if its last
parity check is at least 6 days old. When the check is at least 8 days old, the pair is due on any
day. A pair with no parity timestamp is due on its company weekday and is visited before dated
checks.

#### Recovery triggers

Jobs use stored timestamps to find due work. Frappe runs a missed cron once when the scheduler comes
back. The next run checks for work that was due during the outage. With triggers open, `page_open`
calls `enqueue_recover` if it finds a dead or parked index rebuild or a dead DuckDB build. It queues
one `recover` job per company on `default` with a `RECOVER_MEMO_S` (300 s) memo. The job checks the
current state again before it resumes work.

| Work | Main trigger | Second trigger | What to check |
| --- | --- | --- | --- |
| Delta | `pcal_tick` for opens within `DELTA_ACTIVE` (30 min) | Page open | `scheduler_down delta_overdue` at 30 min |
| Reconcile | `pcal_tick` when due (6 h) | Page open when due or after 7 days idle | `reconcile_overdue` at 12 h |
| Dead index rebuild | `pcal_tick` calls `resume_if_dead` | Page open calls `enqueue_recover` | **Temporarily unavailable** and `no_progress` |
| Parked index rebuild | `pcal_tick` calls `resume_parked` | Page open calls `enqueue_recover` | `slot_wait` after 60 min, for information only |
| Queued chain with a stalled worker | `pcal_tick` checks the pending chain job | `_check_backlog` on re-enqueue with the same ID | `queue_backlog` when the job stays QUEUED for more than 60 min |
| `ResumeCap` failure | `pcal_tick` calls `retry_failed` at least 6 h later, at most once in 24 h | — | `rebuild_failed reason=auto_retry` on each attempt |
| Dead DuckDB build | `pcal_duck_turns` | Page open calls `enqueue_recover` | Reads use MariaDB while DuckDB is unavailable |
| Periodic index rebuild | `pcal_tick` after 28 days plus jitter | — | `rebuild_overdue` at 36 days |
| Warm | After each delta | `pcal_warm` | **Refreshing** and `refresh_overdue` after 15 min |
| Export wake | Status poll | `pcal_export_janitor` | If the export expires, the user exports again |
| Parity | `pcal_parity_due` checks the company weekday and due time | — | The last verified pair stays in use while eligible |
| Maintenance-stopped index rebuild or DuckDB build | The same trigger that would normally continue the chain, once maintenance ends | — | `chain_stopped` marker clears on resume; `resumes` (index) or `duck_build_recoveries` (DuckDB) unchanged; `gate_reason=maintenance` in `schedule.health()` while maintenance is on |
| Maintenance-stopped delta, reconcile, janitor or purge | The same trigger that would normally continue it, once maintenance ends | `pcal_daily` restarts a janitor left with rows in a non-live build | No marker, no resume charge: these only check `maintenance_on()` |

#### Stop v2 background work

Set `SITE` to the target site. Use the site command for one site or the `-g` command for the bench.
The bench command writes to `common_site_config.json`. A site value for the same key takes precedence.
Check for site overrides when you apply a bench stop. The jobs and triggers read the config afresh.

```bash
bench --site "$SITE" set-config pcal_v2_jobs_disabled 1
bench set-config -g pcal_v2_jobs_disabled 1
```

`pcal_v2_jobs_disabled` stops six scheduled wrappers, queued v2 chain jobs at entry, and page
triggers. A chain job that has already started can finish its current work. The page and API stay
available. User read jobs, including month compute, restricted reads and exports, keep running. The
R1a purge and janitor delete jobs keep running. The export janitor can still wake waiting exports
and delete expired files. Existing figures can age while the stop key is set.

On the first page open with the key set, the page shows **Preparing** with no percent. It creates no
Index State, queues no job and sends no alert. After you clear the key, the next page open starts
the first fill. Restore the prior value at the same scope. If the key was absent, remove it with the
matching command below. Check the effective gate in `schedule.health()`.

```bash
bench --site "$SITE" set-config pcal_v2_jobs_disabled None
bench set-config -g pcal_v2_jobs_disabled None
```

Use `pcal_duckdb_disabled` when you need to stop DuckDB only. The key stops DuckDB reads, builds,
turns, parity and the DuckDB janitor. Book reads fall back through the usual MariaDB sources. Index
jobs, exports, and Company purge cleanup can continue. See [Stop DuckDB totals](#stop-duckdb-totals)
for the steps before file removal. Restore the prior value at the same scope. Use `None` if the key
was absent.

```bash
bench --site "$SITE" set-config pcal_duckdb_disabled 1
bench set-config -g pcal_duckdb_disabled 1
bench --site "$SITE" set-config pcal_duckdb_disabled None
bench set-config -g pcal_duckdb_disabled None
```

Maintenance mode (`bench set-maintenance-mode on`, config key `maintenance_mode`) is a second, automatic
gate. `switches.maintenance_on()` reads the site config afresh on each check, with Frappe's own truthiness.
A read error counts as maintenance off. `gate_state()` checks reasons in this order: `flag`, `key`,
`maintenance`, `in_test`. `pause_scheduler` is not a stop reason.

Unlike the stop keys above, maintenance mode stops v2 chains with no extra command: a Frappe Cloud deploy
sets `maintenance_mode` on its own. Frappe reads the config value with plain truthiness, so `"0"` and
`"false"` (strings) count as maintenance ON, the same as `1` or `true`; only an absent key, `0`, `None` or
`""` count as off. Use `bench --site "$SITE" set-maintenance-mode off` (never a hand-edited config value)
to be sure the site reads as off. Each unit of in-flight work ends after its current step and queues no
continuation. An index rebuild or replay slice stops after its current unit; a plain delta run stops after
its current commit and skips its own re-queue, the reconcile enqueue and `resume_if_dead`; a reconcile run
stops after its current chunk; a DuckDB build slice stops after one batch.

Not every chain writes a stop marker. Only the index rebuild and the DuckDB build (and a parity check of its
own candidate build) call `switches.stop_for_maintenance`, which writes a marker under the persistent key
prefix `jarvis:pcal_chain_stopped:` (in `hooks.py` `persistent_cache_keys`, so it survives `bench migrate`
and the watchdog's cache clear) and grants the next resume a free recovery that charges no resume count:
the index rebuild's `resumes` counter (capped at `RESUME_CAP`) and the DuckDB build's
`duck_build_recoveries` counter each skip their charge once the marker is consumed. Delta, reconcile, the
janitor and purge only call `switches.maintenance_on()` directly: they write no marker and charge no
(and need no) free recovery, because they are simply re-triggered once maintenance ends, by `pcal_tick`,
the daily job or the next trigger that would have queued them anyway.

One case needs a record: a delta run or a flip that left parties of cancelled vouchers (more than
`SOURCE3_PARTY_ROWS` ledger rows) to the reconcile job normally queues that job after its commit. When it
sees maintenance mode at that point it queues nothing, and it sets `last_reconcile_at` to NULL instead
(`state.mark_reconcile_due`: one UPDATE and a commit, the same check that skips the queue), so
`reconcile_due` is true and the next `pcal_tick` or page open queues the reconcile after maintenance ends.
Outside maintenance `last_reconcile_at` is never touched there: a NULL turns the overview to "preparing". If
maintenance starts after that check, the reconcile is queued, and `job_reconcile` (or a running reconcile
that stops in `_pause`) writes the same NULL when it stops for maintenance, so the work is not lost.

Each stopped chain resumes by itself once maintenance ends, through the normal recovery triggers below: no
manual restart is needed. An index rebuild looks dead after `SLOT_STALE_S` (8 min) with no heartbeat, so
`pcal_tick` resumes it within about 8 min plus one tick. A DuckDB build looks dead after `BUILD_STALE`
(20 min), so `pcal_duck_turns` resumes it within about 20 min. `schedule.health()` reports
`gate_reason=maintenance` in its job gate while maintenance is on. The `scheduler_down` and
`delta_overdue` alerts can also mean `maintenance_mode` was left on longer than expected, not only a dead
scheduler or worker: check `schedule.health()`'s `gate_reason` before you chase the worker.

The janitor and purge jobs also stop after one chunk and queue no retry. `pcal_daily` now runs
`_requeue_janitors`, which restarts the janitor for any company that still has rows in a build that is
neither live nor building. The daily `sweep_orphans` pass removes any rows a maintenance-stopped purge left
behind; a stopped purge does not retry its own Redis key cleanup, since those keys are already inert and
expire by TTL.

Key-list builds stop without raising an error and release their lease; the next page open rebuilds the list
from the start. A DuckDB parity check stops before it saves a result or queues a new parity job; a later
scheduled or recovered check runs it again.

A running export yields its slot: it goes back to the head of the wait list, marked `yield=maintenance`
(exempt from the wait-list expiry, the stale check and the claim cutoff), and restarts after the deploy
through `pcal_export_janitor` or the next status poll. The user still gets the same export. A new export
requested during maintenance is parked the same way at admission, before any slot is enqueued (metrics
`outcome=parked`). It gets the same `yield=maintenance` mark, so it does not expire after
`EXPORT_WAIT_MAX_S`, and it starts after maintenance like a yielded one. Export state now
lives under the persistent prefix `jarvis:pcal2:site:export-`, so it also survives a cache clear; as a side
effect, the export rate limit (10 per 600 s) now holds across a clear instead of resetting with every
watchdog clear. On a site whose scheduler stays paused, a yielded export restarts on the next status poll or
export end, bounded by the 48 h status TTL. An export whose job is lost before it is claimed is bounded by
the same 48 h TTL. In a window longer than 53 min the user key (3180 s TTL) can lapse, and the user can
start a second export.

**Caveat.** A worker killed at the exact moment an export yields, after it raises `MaintenanceYield` but
before `run.yield_for_maintenance` finishes the `_YIELD` step, leaves the record in state `running` with no
further heartbeat. `_FAIL_STALE`'s running-state check has no `yield=maintenance` exemption, so the next
stale check fails that export as `internal_error` once its heartbeat passes the usual stale cutoff. The
user sees a failed export and exports again; no data is lost.

**Caveat.** Rolling back this fix while exports sit parked at `yield=maintenance` can fail those exports: the
older code's `_wait_expired` and `_FAIL_STALE` do not know the `yield` field, so a parked export whose
`queued_at` has aged past the normal wait-list cutoff can expire or fail under the old rules. Finish or
drain any `yield=maintenance` exports (or wait out the deploy) before you roll back.

This fix does not change rebuild speed, add a check for `pause_scheduler`, or add a maintenance check to the
`_SideWindow` recompute or to any non-pcal job.

**Frappe Cloud release note.** The manual stop key (`pcal_v2_jobs_disabled`) was a workaround for this gap.
Remove it from any site that set it for this reason once this fix is installed. The deploy that installs
this fix still runs the OLD code during that one deploy: a site in the middle of a rebuild still needs the
manual key for that one deploy.

The `chain_stopped` marker has a new key prefix. A stop marker that the old code wrote before the deploy is
not found afterwards, so the one resume of that chain after the deploy is charged to `resumes` (index) or
`duck_build_recoveries` (DuckDB) once. This is expected and needs no action.

```bash
bench --site "$SITE" set-config pcal_v2_jobs_disabled 1
bench --site "$SITE" set-config pcal_v2_jobs_disabled None
```

#### Recover a build

- **Queued index chain.** Check the pending job and its heartbeat. A QUEUED continuation shows
  **waiting** and is alive, even with an old heartbeat. After `BACKLOG_AFTER` (60 min) in QUEUED,
  `queue_backlog` alerts once per company per day. Use `bench --site "$SITE" doctor` and check for
  a stuck or missing `long` worker. Restore consumption before you submit more work.
- **Parked index build.** A build with `waiting_slot` resumes when the site slot and a bench slot
  are free. `pcal_tick` or a page open requests recovery. Let the slot holders finish. A parked build
  can log `slot_wait` after 60 min with the count from recent site reports. It uses no worker while it waits.
- **Lost index chain or `ResumeCap`.** Restore the queue and correct the failure cause. A dead rebuild
  resumes on `pcal_tick` or the page-open recovery job. A build that failed with `ResumeCap` gets an
  auto retry after `RESUME_RETRY_AFTER` (6 h), at most once in 24 h. The retry resets `resumes` and
  emits `rebuild_failed reason=auto_retry`. Check that the resumed slice advances. If a queued chain
  job stopped at the gate and left a `chain_stopped` marker, its next resume uses no resume count.
- **Snapshot isolation fault.** With `innodb_snapshot_isolation` ON, MariaDB can stop an index build with
  error 1020. The calendar stays on **Preparing**. It can also stop a Company delete and a save of the calendar
  preferences.
  - **Signals.** A company with no build gets an Error Log row
    `jarvis.payment_calendar.v2.triggers.first_fill`. Its traceback shows 1020, and `error_code` stays empty.
    A tick adds `jarvis.payment_calendar.schedule_visit`. For a build that already started, page-open
    recovery can add `jarvis.payment_calendar.recover`. These two show
    `Scheduled step failed: QueryDeadlockError`, not 1020. For a build that fails in its replay phase,
    `error_code` is `WriteConflict@replay`, and the `jarvis.payment_calendar.rebuild_failed` row shows
    `class=WriteConflict phase=replay`. A Company delete fails with the message **Deadlock Occurred**, and the
    Error Log gets a row with a title that starts with `(1020,`. A preferences save shows **Your selection could
    not be saved.** The response of `set_preferences` has the code `temporarily_unavailable`, and the Error Log
    gets no row.
  - **Check.** Run this query. The value 1 means ON, which is the default from MariaDB 11.6.2.

    ```sql
    SELECT @@innodb_snapshot_isolation;
    ```

  - **Repair.** Install the release with the fix for #3324. Open the page, then wait for the next
    `pcal_tick`. A build that never started needs a page open in the last 7 days. A `ResumeCap` build waits
    6 h, with at most one auto retry in 24 h.
  - **Confirm.** In the Index State, `build_version` is more than 0, `building_version` is 0 and
    `error_code` is empty. The page leaves **Preparing**. The tick and recovery rows occur at most once in
    24 h, so the absence of a new row does not prove recovery.
  - **Temporary workaround.** Use it only until you install the fix. OFF hides lost updates, and it affects
    all databases on the server. Run the statement, and add the line to the option file so that OFF stays
    after a database restart. Then restart the workers, because a connection takes the value when it opens.

    ```sql
    SET GLOBAL innodb_snapshot_isolation = OFF;
    ```

    ```ini
    [mariadbd]
    innodb_snapshot_isolation = OFF
    ```

    After the upgrade, run `SET GLOBAL innodb_snapshot_isolation = ON;`, remove the option file line and
    restart the workers.
- **Stale DuckDB build.** Check `duck_build_status`, `duck_build_progress` and the job recorded in
  `duck_pending`. A QUEUED or STARTED continuation is alive. A writer retry has a 30 s grace period
  while the job is sent to RQ. If the job is gone and the heartbeat
  is stale, check the `long` worker and the file volume. After you restore them, allow `pcal_duck_turns`
  to run or reopen the page to request `recover_if_stale` through the recovery job. If the build
  failed, allow `BUILD_FAIL_BACKOFF` (24 h) for an automatic start. Reads use MariaDB when the pair
  is unavailable. Check that the build moves and `duck_caught_up_at` advances after publication.

#### Check health and the job gate

`schedule.health()` is read-only. It reports Index State counts (ready, building, parked, failed),
the oldest `last_delta_at` age among active companies, Payment Calendar Error Log counts over the
last hour, and the length and oldest age of the RQ `long` and `default` queues. It also reports
`last_execution` for the seven job types and counts for `slot_wait` and `queue_backlog`. It also reports
the selector report under `open_selector`: `mode`, `on`, `fell_back`, `failed` and `held` (see [Health report and the hold](#health-report-and-the-hold)).
Use counts, ages and company digests in incident notes. Keep company and party names out of logs and alerts.

A paused or dead scheduler gives no alert. Check `bench doctor` or the Frappe scheduler status and review `last_execution` in `schedule.health()`.

Before migration, a missing Index State table gives zero Index State counts. The queue report uses
the length and the first queued job. Check the `payment_calendar` file log for stack frames when
`schedule_tick`, `schedule_visit`, `schedule_reconcile`, `schedule_retention`, or `schedule_orphans`
fail. The Error Log records the exception class once per operation per day.

| Gate reason | Meaning |
| --- | --- |
| `ok` | `jobs_allowed` is true in this process. |
| `flag` | `TRIGGERS_ENABLED` is off. Check whether the v2 launch is deployed. |
| `key` | The effective `pcal_v2_jobs_disabled` value stops jobs. Check both config scopes. |
| `maintenance` | `maintenance_mode` is on (Frappe truthiness: `"0"`/`"false"` also count as on). Expected during a deploy; see [Stop v2 background work](#stop-v2-background-work). |
| `in_test` | Frappe is in test mode and the job gate is closed. |

The report also shows whether `CI` is set in the process. A worker launched with a nonempty `CI`
value makes Frappe `execute_job` enter test mode. The gate then reports `in_test` in that job context
when the flag is on and the stop key is clear. The gated wrappers return without an error, so a
moving `last_execution` can coexist with stopped work. The shell that runs `bench execute` can have a
different environment from the production worker. Check the worker service environment if you see
these symptoms. Remove `CI` there, restart the affected workers and check that work advances.

#### Go-live watch

The owner or the delegate named in the v2 launch pull request owns the watch. Watch for 72 h after each deploy
stage. Stage 1 runs for 3-7 days before the general release. Check each site after deploy and every
12 h with the following command.

```bash
bench --site "$SITE" execute jarvis.payment_calendar.v2.schedule.health
```

Confirm that the seven job types are present and that `last_execution` moves at the expected cadence.
Record the Index State counts, `jarvis.payment_calendar.*` Error Log rows per hour, and RQ `long` and
`default` queue lengths and oldest ages. In stage 1, load the production bundle once in Chrome at
1440 pixels in light mode. Confirm that the page uses the real API and that the production chunks
contain neither `stubRequest` nor `paymentCalendarV2Fixtures`.

Set `pcal_v2_jobs_disabled` on the affected site or bench, then investigate, when any condition holds.

- The oldest RQ `long` job has an age of more than 30 min for more than 60 min while health shows no parked
  builds on that bench. Sample the queue during this period to check how long the condition lasts.
- `no_progress` or `queue_backlog` alerts come from more than 2 sites in one hour. For a queued chain,
  `queue_backlog` means it was QUEUED for more than 60 min.
- There are more than 20 `jarvis.payment_calendar.*` Error Log rows per site per hour.
- A rebuild that emitted `rebuild_failed reason=auto_retry` fails again.
- Health reports gate reason `in_test` on a production worker.

`slot_wait` is information only. It reports parking under `BENCH_BUILD_SLOTS` and never triggers a stop.

Revert the v2 launch for any confirmed wrong figure against the ERPNext AR/AP report outside the accepted
per-term classes `write_off`, `advance`, `own_settlement` and `basis_residual`. Per-voucher totals
must match. Also revert if `reason=internal_error` is above 1 % of v2 requests for one hour, as measured
by the metrics lines, or if a stop-key condition does not clear within 24 h.

The stop key must take effect within 10 min per bench. Ship a revert in the next hotfix release
(hours to 2 days).

#### Revert SWITCH

1. Set `pcal_v2_jobs_disabled` while you prepare the revert. Set `pcal_duckdb_disabled` first if you
   also need to stop DuckDB reads. The page remains available while you prepare the hotfix.
2. Revert the v2 launch as one unit. Keep the v2 preparation and v1 removal releases deployed. Set `API_ENABLED` and
   `TRIGGERS_ENABLED` to `False` and remove the seven schedule hooks. The site has no Payment
   Calendar after the revert. Remove its routes, page links and card. Set
   `PAYMENT_CALENDAR_HANDOFF_ON` to `False` in `jarvis/chat/turn_handler.py` to turn off the chat hand-off.
3. Run `bench --site "$SITE" migrate` on each site before you restart workers and the scheduler.
   Migrate removes the 7 Scheduled Job Type rows. Before migrate, six wrappers return without
   enqueueing and a queued rebuild slice returns `stopped`. The export janitor still runs.
   Purge and janitor deletes can finish.
4. Run `bench --site "$SITE" execute jarvis.payment_calendar.v2.export_job.janitor` once 48 h after the revert.
5. Keep the index tables, Index State, Book Month, Redis keys and DuckDB files for redeploy.
   On redeploy, an idle index shows **Preparing** for open figures and reconciles first.
   An index format change forces a rebuild. Restore any incident stop keys at their original
   scope when the affected work can resume.

Keep the revert pull requests as drafts. Prepare the develop revert first. Prepare the v16 and v15
reverts after the respective backports merge. Record the revert CI result in the release checklist.

For the drill, use the develop revert tree via `PYTHONPATH` on `test_jarvis`. Check that the calendar
entry points and chat hand-off are gone and that the v2 API returns `forbidden` for a saved request.
Before migrate, call all seven wrappers. Only the export janitor can enqueue work. Verify that one
queued rebuild slice returns `stopped`. Run `bench --site test_jarvis migrate` from the revert tree and
check that no Scheduled Job Type row names a `pcal_*` path. Confirm that Index State stays and no
gated v2 job runs. Run the one-shot export janitor against an expired file and confirm deletion.
Migrate back to the v2 launch tree and verify that all seven rows return.
Record the result in the launch pull request.

### Deploy the v1 removal

Deploy the code, migrate each site, and restart the web processes, workers and scheduler. The patch
prints the counts of tables, Singles rows and Redis keys removed. A worker holding a table lock can
block migration. If the patch stops after its retry, stop the workers and run migrate again.

During the first hour, check Error Log and the RQ failed-job registry for retired `cache`, `shadow`,
`jobs`, `cache_refresh` and `cache_store` methods under `jarvis.payment_calendar`. Check the batch
permission breaker with `status()` after restart. Open the v2 page and confirm that its jobs run.

`Payment Calendar R3: Redis purge skipped` means a Redis error stopped cache cleanup. Migration
continues and some retired keys may remain. Keys with an expiry disappear when that expiry elapses.

**Removed signals**

Remove saved filters and alerts for these retired v1 signals.

- The `Payment Calendar reader failure` Error Log title, the `cache_alerts` classes and the shadow daily rows.
- The `cache_status` endpoint and the `pcal_cache_status_sections` and `pcal_cache_purge` hooks.
- The v1 whitelisted methods under `jarvis.payment_calendar.api` and the `shadow.status` and `cache.reset` operator commands.

### Revert R3

Revert the v1 removal release, migrate each site and restart the web processes, workers and scheduler.
The old table definitions can create empty tables on migrate. Dropped table data and settings values
require a backup to recover. The restored settings fields use their defaults.

Give the retirement patch a new module name and update `patches.txt` before you ship the removal
again. Frappe skips the original patch because its name is already in Patch Log.

### Find the source of a figure

In the `payment_calendar` INFO log, find the `pcal2_metrics op=api_v2.<op>` line for the call. Use `source=`
to read the source. The `company=` field contains a digest. Keep company names, party names and amounts out
of logs and error reports.

| Source | Meaning |
| --- | --- |
| `cache` | Redis supplied the book sums. Check the reply state for freshness. |
| `live` | The request read the book from MariaDB. |
| `job` | A background job must calculate the requested result. Check the job state. |
| `restricted` | The request uses the per-user path. The job checks which rows that user can read. |
| `index` | The request read the open-item index. |
| `mixed` | The sides, bases or months of one request used different sources. |

For `source=mixed`, `month_sources` lists comma-separated `<ym>:<basis>:<source>` items. For example,
`month_sources=2026-03:due:cache.live,2026-04:due:live` means the March due sides used different sources.
The dot separates the two sources for the same month and basis. It gives no side order.

`source=duck` means DuckDB supplied a result. `duck_miss` gives the DuckDB fallback reason
by month and basis. `source=-` means the request did not select a source.

Each read writes one line. The line also has `side`, `view`, `reason`, `rows`, `ms`, `rss_delta_kb`, `updating`
and `ple_since`. Check the response for `state` and `as_of`. `preparing` means the overview waits for the
index or its updates. `calculating` means the request waits for the result or a due-date window.
`refreshing` means the response can contain older figures. A restricted list can show `partial` if a row
fails its access check.

For `op=restricted`, `route_reasons` lists the permission and evaluator checks
that sent the read to the restricted path.

On request, restricted worker and export lines, `ledger_types` lists the voucher
types that use the AR/AP report rule. `ledger_withheld` lists types that the
guard withheld. Both fields use underscores in place of spaces and `-` for an
empty list. `ledger_guard` records the decision.

| Value | Meaning |
|---|---|
| `none` | No voucher type qualified for the guard. |
| `ok` | The guard completed a fresh read. |
| `cached` | The guard used a cached read. |
| `error` | The guard withheld all candidate types after a failure or while another request read the same cache key. |
| `ref_owner_only` | The actor lacks unrestricted Read on the invoice type of an open side. |
| `ref_masked` | The invoice type of an open side masks a field used by ledger rows. |

Search the Payment Calendar log for `pcal2_metrics op=export_refused`. The line
has the `company` digest, the exception class in `reason`, and the refusal
category in `cause`. Check the side's invoice Export permission for
`invoice_export`, User Permissions for `ledger_scope`, or field access for
`mask`. Check report and voucher access for `side`, company and calendar access
for `permission`, and voucher and party access for `row_gate`. For
`company_scope_evaluator`, check the related `op=export_gate_refused` line and
the `permission_drift` alert.

For `reason=internal_error`, check `class=` on the same metrics line. In Error Log, find
`jarvis.payment_calendar.<op>` for that operation. The message gives the exception class and up to five code
locations. Repeated errors from the same location and class share one Error Log window.

#### HRMS due dates

Standard HRMS documents have no due date. Payment Calendar and the Accounts Payable report
use the posting date for these documents and show the same open balance. If a user sets a Due
Date on a bank Journal Entry for a v16 Payroll Entry or on a v15 payroll accrual Journal Entry
without a bill number, Payment Calendar uses that due date and the report ages the balance
from the posting date. The open balance is the same in both views.

### Respond to alerts

Find the alert in Error Log under `jarvis.payment_calendar.<kind>`. Use the company digest and the time to
find the related metrics. A repeat alert for the same kind and company usually appears once per day.

| Alert kind | Action |
| --- | --- |
| `no_progress` | Check the worker, pending job and heartbeat. See [Recover a build](#recover-a-build) for a dead rebuild. |
| `refresh_overdue` | Check `last_delta_at` and the month compute job after 15 minutes in `refreshing`. Queue a delta if it has stopped. |
| `scheduler_down` | After the switch, run `bench --site "$SITE" doctor` and check the scheduler and the workers for the job type in the alert. |
| `export_failed` | Check the export failure code and the `long` worker. A failed row check can give `temporarily_unavailable`. For `export_not_permitted` or `ledger_scope`, the worker sends a refusal notice and records `op=export_refused` without this alert. For a `janitor_path` or `janitor_shared_url` message, use the file procedure below. |
| `export_revoke_failed` | Check the Payment Calendar log for the failure class. For `migrate`, check the retained File query. For `enqueue`, check the queue. For `revoke`, check the worker and use the file procedure below if a path is invalid or shared. After you correct the cause, run `revoke_scoped` for the affected user or rerun `enqueue_retained_export_revocations` to queue a check for all owners. |
| `ledger_scope_failed` | Check the database and Payment Ledger Entry link-field configuration for the reported failure class. When the rule can read the permissions again, retry the Payment Calendar request. |
| `ledger_rule_withheld` | The account in the alert changed type after posting. The AR/AP reports no longer show those entries on that side. The calendar keeps its document checks for that voucher type. Set the account type back, or run Repost Accounting Ledger for Journal Entry, Payment Entry, the journals behind Payroll Entry, or Expense Claim. On ERPNext v15, first add an Expense Claim row with Allowed checked in Repost Accounting Ledger Settings → Allowed Doctypes. Repost Payment Ledger covers only Sales Invoice, Purchase Invoice, Payment Entry and Journal Entry. For Gratuity and Leave Encashment, set the account type back. The next delta updates the index. If the account was renamed, run the `start_rebuild` command below. |
| `ledger_rule_stale_rows` | The current index still holds Receivable Employee rows. Run the `start_rebuild` command below for the company. Report a defect if the alert comes back. |
| `ledger_guard=error` | Search the Payment Calendar log for `pcal2 ledger guard failed class=`. A failed read logs a warning and denies the rule for five seconds for that cache key. Overlapping requests can briefly report `error` while the first read is in progress. This signal is in the log. |
| `ledger_guard=ref_owner_only` | Check Read grants on Purchase Invoice and Sales Invoice for the actor's open sides. The report rule requires unrestricted Read on each open side. |
| `ledger_guard=ref_masked` | Check native masks and Mask access on the open sides' invoice types. A mask on a ledger date, currency or opening status turns off the rule. |
| `updating_cap` | Check whether deltas advance `ple_wm`. Restore the delta so the next read can check the backlog again. |
| `compute_failed` | Check the `default` worker for the failure class. Correct the cause and retry the read after the backoff, which can last 15 minutes. |
| `precision_excess` | Ask the accounting administrator to check source amount precision against System Settings and the company currency format. |
| `isolation_not_rr` | Ask the database administrator to check the site's MariaDB session isolation and restore `REPEATABLE READ`. |
| `config_missing` | Check that `encryption_key` or `db_password` is available in the site configuration. Keep the values private. |
| `index_missing` | Check the named DocType and column against the indexes that the installed Frappe or ERPNext release supplies. |
| `permission_drift` | Check the permission hooks and Permission Query Server Scripts, or the gate error class in the alert. Keep the restricted path active while you check. |
| `enqueue_failed` | Check the queue connection and the job operation in the alert. After you restore the queue, submit the job again if it is still due. |
| `queue_backlog` | Check the worker and the queue length. A chain continuation can alert after 60 min in QUEUED. Restore the worker or let it finish older jobs before you submit more work. |
| `slot_wait` | Information only. Check which builds hold site and bench slots, and let them finish. |
| `rebuild_failed` | Check the phase and failure class. For `ResumeCap`, correct the cause and check the auto retry in [Recover a build](#recover-a-build). |
| `reconcile_mismatch` | Check the mismatch counters. If the differences persist after a full reconcile, compare the affected index with the ledger. For a company whose newest build ran in mode `on`, treat the alert as a selector miss and report it to the maintainers with the build version. The first full reconcile after the flip also holds the company: see `open_selector_reconcile_miss`. |
| `delta_over_budget` | Check the delta queue and confirm that the continuation advances `ple_wm`. Check the backlog if it stays high. |
| `seen_set_dropped` | Check the delta watermark and replay backlog. Queue a full reconcile if the index still differs from the ledger. |
| `purge_failed` | Restore cache Redis, then run the Payment Calendar index janitor to sweep orphaned state. |
| `open_selector_failed` | The message gives a class and a phase. Phase `select`: the build goes on with the full pass, so the index figures are correct, and the summary has `open_fallback` = `error`. Phase `outliers`, `compare`, `mark` and `start` (`mode_unknown`): the build goes on and `open_fallback` stays empty. Read the class and follow [Read an `open_selector_failed` alert](#read-an-open_selector_failed-alert). |
| `open_selector_summary_failed` | The flip wrote no Build Summary row for the build, so the hold read cannot see it. Read the class and the `errno` in the message and start a new build. See [Read an `open_selector_failed` alert](#read-an-open_selector_failed-alert). |
| `open_selector_miss` | The message starts with `shadow_miss`. Only a held build or a debug build (key `shadow`) gives it. That build made a voucher that the selector did not find, or an outlier row differs. The index is correct, because the build builds every voucher. The company stays held. Report it, then use the [repair procedure](#repair-a-held-company). |
| `open_selector_canary_miss` | The message starts with `canary_miss`. An `on` build found an outlier row that differs from the row of phase 1b. The index of that build can be wrong for the invoice. The company has a hold. Start the check build with the [repair procedure](#repair-a-held-company) and report it. |
| `open_selector_reconcile_miss` | The message is `reconcile_miss missed=<n> late=<n> rows=<n> differing=<n>`, with `evidence=unwritten` if the row could not be written. The re-proof full reconcile of an `on` build repaired `missed` vouchers that no later ledger change explains: the open pass left out a voucher or a row. The index is repaired now and the company has a hold. Use the [repair procedure](#repair-a-held-company) and report it. |
| `open_selector_hold_read_failed` | The message is `hold_read_failed class=<X> phase=start`. The build could not read the hold, so it ran `on` with no hold check. The kind is its own, so that a `mode_unknown` alert of the same build cannot hide it. Read the class, correct the cause and run [runbook](#runbook) step 1 to read the hold of the company. |

For `compute_failed` with `key_list_failed`, `restricted_failed` or `updating_failed`, check the exception
class in the alert and the matching `default` worker log. The company Redis prefix contains a
`read-job-fail` key for the list binding, restricted result key digest or updating build. While this key
exists, a read cannot queue that job again. `READ_JOB_BACKOFF_S` sets the delay to 30, 60, 120, 240, 480
or 900 seconds as failures repeat. The `:count` key tracks failures and expires after 24 hours
(`COMPUTE_FAIL_COUNT_TTL_S`). A successful job clears both keys. Correct the cause and retry the read
after the delay.

### Open selector and Build Summary

A full pass builds every voucher of the company. The open selector is a read-only step of the rebuild. It reads the
Payment Ledger Entry and lists the vouchers that can have index rows (the candidates). By default a build builds only the
candidates, the vouchers that are linked to them and the outlier invoices (see [Mode `on`](#mode-on)). A build that falls
back, and the one check build after a miss, run the full pass.

**Modes.** The site key `pcal_v2_open_selector` sets the mode. An absent key is `on`. Mode `on` builds only what the
selector found. Mode `shadow` runs the selector and the compare, and builds every voucher. It is the mode of the check
build of a held company (see [The hold](#the-hold)) and a debug mode. Mode `off` gives the build path from before the
selector: no selector, no set-based phase 1b, no selector evidence (the build still writes a Build Summary row, verdict
`no_select`). `off` and `shadow` are also the kill switch (see [The switch](#the-switch)).

Before `migrate`, the two new tables do not exist. The build then runs as in mode `off` and writes no summary row.

**When it runs.** The selector runs only in a new build. A company that was built before the deploy builds open-only at its
next periodic rebuild (`REBUILD_EVERY` 28 days plus up to 7 days of jitter), or at the next build that a trigger starts
(format, timezone, threshold). To start a build at once, use runbook step 2.

#### What the selector finds

A voucher is a candidate when one of these rules applies. The first rule that applies gives the `reason`.

| Reason | Rule |
| --- | --- |
| `open` | The voucher is a target (an against voucher). Its group of target, account, party type and party has a company sum or an account-currency sum that is not 0. The sums use exact decimals. |
| `orphan_tgt` | The target has no ledger row of its own in any `delinked` state. The target is a candidate unless it is an order. The builder never builds an order. |
| `orphan_wri` | An active writer of an `orphan_tgt` target. It is a candidate for any sum. |
| `null_wri` | A ledger row of the voucher has an empty against type or an empty against number. The row is in no target group, so its writer is a candidate for any sum. |
| `return` | The credit-note partner of a candidate, in both directions, until no new voucher is added. |

Three more reasons mark evidence in a shadow build. They are never candidates. `miss` is a voucher that the shadow build made and the selector
did not find. `late` is a `miss` voucher that the replay or the reconcile of the same build rebuilt. `deferred` is a
`miss` voucher of a party that the replay left to the reconcile after the flip.

The table `Jarvis Payment Calendar Open Candidate` holds one row for each voucher: `company`, `build_version`,
`voucher_type`, `voucher_no` and `reason`. The name is a hash of these values. The table belongs to the build. The
janitor, the purge and the orphan sweep delete its rows with the other index tables of the build. Only
Administrator can open it in the desk.

#### Two read paths

The first select unit chooses the path. The build keeps the path. `path` and `company_rows` in the summary give the choice.

- **Company path.** A company with at most `SELECT_COMPANY_READ_MAX` (100,000) ledger rows is read in one unit. The unit
  reads the `company` index and uses SQL sums. It compares the groups in `BINARY` form, because the builder keys are exact.
  The number is a safe start value that a test on a large site must confirm. Each of the three big reads (the open groups,
  the targets and the null writers) runs under `max_statement_time` of `SELECT_COMPANY_STATEMENT_S` (60 s). A read that
  runs longer stops with the class `CompanyReadTimeout`. This is a selector error: the build goes on with the full pass and
  queues an `open_selector_failed` alert. The read of the targets is not part of the read of the open groups, because the
  first read keeps only the open groups (`HAVING`) and the second needs every target.
  **Fallback.** If one of the last three Build Summary rows of the company (the same `SELECTOR_VERSION`) has `path` =
  `company` and `select_error` = `DeadResume` or `CompanyReadTimeout`, the next build takes the walk. The summary then has
  `fallback` = `walk_after_dead_company`. The walk build writes no select error, so one row back would send the third
  build to the company path again; the window of three rows keeps the walk. After three builds without that error the
  normal choice returns.
- **Walk path.** A larger company is read in pages on the ERPNext index of `(against_voucher_no, against_voucher_type)`.
  First the walk reads the entries with an empty against number. This is one read of the distinct writers (the site count
  is at most `NULL_WALK_MAX_ROWS`). Then it reads the other entries, one page at a time. A
  page holds every row of each against number that it names. A page that one number fills is read again with twice the
  limit. After that, an SQL aggregate reads that number (`doubled` and `aggregated` count these cases).
  The first page has `SELECT_PAGE_ROWS` (20,000) rows. The first scan bound is `SELECT_SCAN_ROWS` (200,000) index entries.
  Each unit changes both sizes to fit `SELECT_UNIT_TARGET_MS` (4 s), and a size grows at most 2 times for each unit.
  A unit holds the writer lock, so a short unit lets the deltas run between the units.
  The page stays between 2,000 and 50,000 rows. The scan bound stays between 20,000 and 1,000,000 entries.

The walk path needs the number of entries with an empty against number on the whole site to be at most
`NULL_WALK_MAX_ROWS` (100,000). If the count is higher, the unit raises `NullRowsOver`. The selector ends and the verdict
is `unsupported`.


#### Where the selector runs

- **Phase 2a (`invoices`).** The select units run first, while `select` in the checkpoint is not done. Each unit is one
  writer-lock tenure and one transaction, like a build unit. It stores its candidates and its cursor. The first unit has no
  time to look back on, so `select.next_ms` starts at the prior `SELECT_FIRST_UNIT_MS` (45 s). A unit that the prior says
  will not fit the rest of the slice does not start: the slice ends with nothing written and the next slice starts the unit.
  Without the prior, a first unit that started late in a slice could run past the job time limit. In mode `on`, the units of
  the open pass follow the select units in the same phase (see [Mode `on`](#mode-on)); in mode `shadow` and `off`, the full
  pass follows.
- **Selector budget.** The walk reads the index of the whole site, whoever the company is. The units of one build may
  examine at most `SELECT_BUDGET_FACTOR` (50) index entries for each company row plus `SELECT_BUDGET_MIN` (1,000,000),
  and may take at most `select.budget_ms` in all. `budget_ms` is `max(SELECT_BUDGET_MS (20 min), SELECT_BUDGET_SHARE x phase2_ms)`.
  `SELECT_BUDGET_SHARE` is 10 %. `phase2_ms` is the phase 2 time of the last full pass of the company: the newest Build Summary row
  of this selector version that has one and whose phase 2 was a full pass (`mode_effective` `off` or `shadow`, or `on` with
  `open_fallback` `error` or `version`). The build looks at the newest `SELECT_BUDGET_LOOKBACK_ROWS` (20) rows. A row of an
  `on` build whose open pass ran is skipped: its phase 2 is small and would shrink the budget to the floor. A fixed 20 min
  would end every build of a company with a very long full pass in `Budget`. A company with no such row gets 20 min: the
  first build of a site after the deploy has no row yet, so it runs on the floor and, if it ends in `Budget`, the next build
  is scaled (the `Budget` row still holds `phase2_ms`). The value is read once at the start of the build, with one
  `company_version` index read, and kept in the checkpoint, so it does not change in the build. A read that fails also gives
  20 min (one `budget_read_failed` log line, class only) and never stops the start of a build. The budget of a build is the
  Build Summary counter `select_budget_ms`. The company rows are the real count of the company (`select.company_entries`:
  one index-only count in the first walk unit, up to `ENTRIES_COUNT_MAX` of 50,000,000, under `max_statement_time` of
  `SELECT_ENTRIES_STATEMENT_S` (20 s) because it runs under the writer lock; a count that is stopped is not a select error,
  and the capped count of the path choice sizes the budget), not the count of the path choice, which stops at
  `SELECT_COMPANY_READ_MAX`. So a company of millions of rows gets a budget in proportion. A small company on a very large
  site stops early, on purpose: the walk would read the whole site for it.
  **Known limit.** A small company that is forced onto the walk (`fallback` = `walk_after_dead_company`) on a very large
  site can end in `Budget`, because the walk reads the whole site. The build then runs the full pass: the figures are
  correct, but the build has no speed gain, it spends the budget and it queues an `open_selector_failed` alert.
  When a unit goes past one of these numbers, the selector ends with `select_error` = `Budget`, the build goes on with the
  full pass, the alert is `open_selector_failed` and the verdict is `no_evidence`. These numbers come from reasoning, not
  from a measurement on a large site. `select_ms` and `rows_examined` in the summaries tune them.
- **Phase 1b (`outliers`), the set-based path (c2).** A build that has a selector reads the outlier terms of a range of
  invoices with one query for each kind of term. The range starts at `OUTLIER_PAGE_START` (2,000) invoices and grows to
  at most `OUTLIER_PAGE_INVOICES` (20,000). Each unit changes the range to fit `C2_UNIT_TARGET_MS` (4 s), for the same reason as
  the select unit: a unit holds the writer lock. It writes the same rows as the old per-invoice path.
- **Open pass (mode `on`).** After the select units, an open-pass unit reads a page of candidates, builds it with the vouchers
  that are linked to it, and writes it. A unit stops at its time target (`OPEN_UNIT_TARGET_MS`, 3 s) and the next unit
  continues from the cursor. The first page has `OPEN_PAGE_START` (50) candidates. The page size follows the time of the
  last unit, so a heavy company gets small units and the deltas run between the units. The page never falls below
  `OPEN_PAGE_MIN` (10) candidates and grows at most 2 times for each unit. The counter `open_unit_max_ms` shows the longest unit.
- **Shadow compare.** This step runs in mode `shadow` only (a held build or a debug build). Before each chunk of the full
  pass is written, the build counts the vouchers that it made and that are not candidates. It stores them as `miss` rows, up to
  `MISS_KEYS_MAX` (200,000) for the build. The keys over the limit add to `miss_overflow`. The build also compares the outlier
  rows with the rows of phase 1b. It leaves out the invoices that were modified since the invoice watermark of the build
  start. Each difference adds to `outlier_diff`. In mode `on` only the outlier compare runs (see [Mode `on`](#mode-on)).
- **Replay and reconcile.** When the replay (a delta into the build in progress) or the reconcile of the same build rebuilds a
  `miss` voucher, the row becomes `late` (`rebuild.note_replayed`). This runs for shadow builds only. An error here does not
  stop the work. It queues an `open_selector_failed` alert (`phase=mark`) and sets `mark_error` in the summary. The verdict
  is then `failed`, because `miss` rows that were not moved prove nothing. The replay rebuilds the whole closure of a
  changed voucher: a `miss` voucher that is only the partner of a changed voucher (the credit note of a return, or the invoice
  that a payment settles) also becomes `late`. This is a deliberate relabel.
- **Flip.** The flip settles the `deferred` rows, decides the verdict and writes the Build Summary row in the flip transaction
  (see [Build Summary](#build-summary)). The flip marks `miss` rows of the deferred parties as `deferred` for at most
  the smaller of `DEFERRED_MARK_MAX_S` (30 s) and the time that the job limit leaves (`LONG_TIMEOUT_S` less 30 s less the
  time already spent in the slice). The rows that it does not reach stay `miss`. The verdict is then `miss`.
  A build keeps at most `DEFERRED_PARTIES_MAX` (1,000) deferred parties. If there are more, the verdict is `incomplete`.
  The janitor job after the flip deletes the candidate rows of the flipped build (the summary row keeps the sample), so the
  table holds rows of a build in progress only. After the flip of a build whose open pass ran (mode `on`, no
  `open_fallback`), the flip also drops the cursor of a full reconcile that is in progress (so the queued run starts fresh
  after the flip) and queues one full reconcile of the company at once, the re-proof (see
  [The re-proof reconcile](#the-re-proof-reconcile)). The job has one id for each company, so a second request joins it.
  In maintenance mode the flip marks the full reconcile as due instead (`state.mark_full_reconcile_due`), and the tick
  queues it after maintenance. A flip with deferred parties queues the partial reconcile of those parties and no full run:
  the daily full reconcile is then the re-proof.

#### The switch

The site key is `pcal_v2_open_selector`. A site value takes precedence over a bench value. The code reads the key
afresh. A restart is not necessary.

| Value | Effect |
| --- | --- |
| Key absent | Same as `on`. |
| `on` | The build builds only the candidates, the vouchers that are linked to them and the outlier invoices (see [Mode `on`](#mode-on)). A company that has a hold runs the one check build as `shadow` (see [The hold](#the-hold)). |
| `shadow` | Every new build runs the selector, c2 and the shadow compare, and builds every voucher. Use it as a debug mode or a kill switch that keeps the evidence. |
| `off` | New builds run as before the selector: no selector, no c2 and no compare. A build in progress stops its selector at the next unit (see below). Use it as the kill switch. |
| Any other value, or a site config that the code cannot read | A new build runs as `off`. It queues one `open_selector_failed` alert (`mode_unknown phase=start`) and sets `mode_unknown` = 1 in the summary of the build (the verdict is `no_select`). It also writes `pcal2_open_selector mode_unknown` in the log. A build in progress keeps its mode. |

The build freezes its mode at the start (`select.mode` in the checkpoint). A build that starts in mode `off` has no `select`
block and keeps that for its life. The key can only lower the mode of a build in progress. Each unit reads the key. A lower
value applies at once and stays for the rest of the build (`select.effective`). A higher value never applies to a build in progress.
After a downgrade to `off`, the selector ends, c2 ends and the compare ends. The build finishes as a plain full rebuild.
Its verdict is `incomplete`. A downgrade of a mode `on` build is described in [Mode `on`](#mode-on).

The key does not stop a build that is already in its replay. The units of the selector and of the open pass read the key;
the replay does not. A build whose open pass is done flips as an `on` build and gets its re-proof reconcile, whatever the key
says at that time. To keep a build from becoming an `on` build, set the key before its open pass ends.

#### Mode `on`

Mode `on` is the default. A build that starts with the key absent or `on`, for a company with no hold, freezes mode `on`.

**What an `on` build reads.** The select units run first, as in mode `shadow`. Then the open pass builds the candidates in
the same phase 2 (the phase name stays `invoices`, and its time is part of `phase2_ms`). The build of a chunk adds the
closure of the vouchers: the linked partners (for example the credit note of a return, or the invoice that a payment
settles). The outlier invoices come from phase 1b (c2) as before. The pass ends when the candidate table is empty and the
carry is empty. The phase `others` is skipped. A voucher that is not a candidate gets no row from phase 2. Only its outlier
rows from phase 1b stay. The progress `total` is the number of candidates and `done` stops at `total`. An open-pass unit
stops at its time target and continues in the next unit (see [Where the selector runs](#where-the-selector-runs)).

**The entry rule.** One test decides each unit: the selector is done, it ended with no `select_error`, the build froze the
current `SELECTOR_VERSION` (`select.version`), and the mode of the unit (read from the key at the head of the unit) is `on`.
If the test is false, the unit builds the full pass. The test writes `open_fallback` the first time it is false, and it
never goes back.

**Fallback to the full pass.** Each cause below gives the full pass for that build only. The figures are correct. The loss is
the speed gain. The next build runs `on` again: a fallback is not a hold.

| Cause | `open_fallback` | Notes |
| --- | --- | --- |
| A select error: `Budget`, `DeadResume`, `NullRowsOver`, `CompanyReadTimeout`, `NoProgress` or another class | `error` | Alert `open_selector_failed` with `phase=select`. `select_error` holds the class. Every select error sets `select_error` before the open pass starts. |
| `CandidateLoss` | `error` | The first open unit counts the candidate table and compares the count with the candidates that the select units stored (`candidates`). The unit that reads the end of the table counts it again and compares it with the first count. A difference means that candidate rows were lost (a purge, a restore, a stray delete). The verdict is `failed`. |
| An error in a unit of the open pass | `error` | The reads of the candidates run in their own savepoint. An error that is not a deadline, a deadlock or a lost lock ends the open pass with the class of the error. |
| A dead open unit (a killed worker) | `error` | The open pass allows 2 dead units (`open_dead_resumes`, limit `OPEN_DEAD_RESUMES_MAX` = 2; the select units and the c2 units allow 1). A unit of the open pass is short and its work is kept. The next unit after the second charge ends the selector with `DeadResume`. The verdict is `no_evidence`. |
| `SELECTOR_VERSION` changed during the build | `version` | The build froze the old number at its start. The open pass does not start, and the Build Summary row has the number that the build froze. One ERROR line: `pcal2_open_selector open_fallback reason=version build_version=<n>`. |
| The key lowered the mode during the select units or the open pass | `config` | One ERROR line: `pcal2_open_selector open_fallback reason=config build_version=<n>`. |

If the open pass already had a cursor, the build resets it, and `built` and the progress count again from 0, and it builds the
first page of the full pass in the same unit. `open_units`, `open_built` and `open_ms` keep what the open pass did before it.
The fallback is sticky: an upgrade of the key never applies to a build in progress. A change of the key to `shadow` during the
select units gives a shadow compare for the rest of the build. A change to `off` gives the verdict `incomplete`.
`open_fallback` is not the counter `fallback` (the reason for the walk path). The verdicts of the errors are the
same as in the verdict table: for example `Budget` and `DeadResume` give `no_evidence`.

**The outlier canary.** In mode `shadow` the compare checks the vouchers that the selector missed and the outlier rows.
In mode `on` only the outlier compare runs, for the invoices that the open pass built. It writes no `miss` row, and
`produced` and `missing` stay 0. A difference sets `outlier_diff`, the verdict `miss` and the alert
`open_selector_canary_miss`. The company then has a hold. The canary cannot see a voucher that the selector missed: such a
voucher gets no row in an `on` build and no `miss` row. The re-proof reconcile is the check for this (see
[The re-proof reconcile](#the-re-proof-reconcile)). A canary error ends the canary only (`compare_error`, verdict `failed`).
It does not stop the open pass. The canary covers open invoices only. The rows of the closed invoices come from phase 1b and
are not compared. For this reason a change of phase 1b needs a version bump (see below).

**Counters.** `open_units` (the units of the open pass), `open_built` (the vouchers of its chunks, with the closure),
`open_ms` (the time of its units), `open_unit_max_ms` (the longest unit: it shows the time that one unit holds the writer
lock), `open_fallback` (empty, `error`, `config` or `version`), `held_by` (the word of the hold that made a build that asked
for `on` run `shadow`; empty if there was no hold) and `select_budget_ms` (the time budget of the select units). `built`
counts the vouchers of the phase 2 pass that ran last, in every mode that has a selector. So in an `on` build with no
fallback `built` equals `open_built`. To see how much of the full pass the open pass skipped, compare `built` of the `on`
row with `built` of the latest shadow row of the company. The progress shows at most 100 %: `done` stops at `total` while
the open pass runs.

**`SELECTOR_VERSION`.** Bump `SELECTOR_VERSION` (`constants.py`) for any change of a selector rule, of the set-based phase 1b
(c2 and the old path that it falls back to) or of the outlier build (`outlier_terms_range`, `_outlier_row`, `window.py`).
A bump clears every hold, because the rows of the old version are not read. Bump it with the fix of a real miss, never to
silence one. A build that runs across a bump falls back to the full pass (`open_fallback` = `version`). The first build
after a bump has no row to scale its select budget: it uses the 20 min floor.

**Known gap.** The reconcile does not find the ERR revaluation writers of an owner-less target whose groups net to 0
(`reconcile.py`, `ledger_reads.py`). This gap is in the reconcile of every mode, and mode `on` does not change it. The selector does
find these writers, so an `on` build builds them. The test `test_f1_reconcile_err_writer_gap` pins the gap (it is an expected
failure). A follow-up change closes it.

#### The hold

A sign of a miss holds the company. Of the Build Summary rows of the company (the current `SELECTOR_VERSION`), the newest
row that is a `miss` or a clean `shadow` build decides. If it is a `miss`, the company is held. The next build that asks
for `on` then freezes `shadow`: it is the check build. It builds every voucher and runs the full compare. The counter
`held_by` of that build names the cause (`open_selector.hold_reason`):

| `held_by` | The newest `miss` row is |
| --- | --- |
| `reconcile_miss` | The re-proof row of a full reconcile that repaired a voucher that no later ledger change explains (`mode_effective` = `reconcile`). |
| `canary_miss` | An `on` build whose outlier canary found a difference. |
| `shadow_miss` | A `shadow` build that found a miss itself. The company stays held. |

- **Only a clean check build ends the hold.** A build in mode `shadow` that ends with the verdict `clean` releases the
  company, and the next build runs `on`. A row of any other kind changes nothing: a build with the verdict `no_evidence`,
  `failed`, `incomplete`, `unsupported` or `no_select`, a build that ran `off`, a build that fell back to the full pass, and
  the clean re-proof row of a reconcile. The company keeps its hold and its next build runs `shadow` again.
- **The operator exits.** The key `pcal_v2_open_selector` at `shadow` (the build is then a debug build, and a clean one
  releases the company) or at `off` (no selector runs; the hold stays in the rows and returns when the key returns to
  `on`). A `SELECTOR_VERSION` bump clears every hold, because the rows of the old version are not read.
- **Nothing else is a hold.** A select error, a budget stop, a candidate loss or a key change runs the full pass for that
  build alone. The next build runs `on` again, and it is not held.
- **A build that is already running can supersede a new hold.** A hold that is written while an `on` build is in progress
  does not change that build: it froze its mode at the start. It is rare. The re-proof of that build detects a real miss again.
- **A company that is created again under the same name inherits its rows.** The Build Summary rows are keyed by the company
  name and outlive the company. The hold of the old company applies to the new one, which costs one extra check build at
  most. A rename gives the new name no rows; a merge keeps the rows of the survivor.
- **A hold read error** never stops the start of a build. The build runs `on`, with one ERROR line
  (`pcal2_open_selector hold_read_failed class=<Class>`) and one `open_selector_hold_read_failed` alert
  (`hold_read_failed class=<Class> phase=start`). The re-proof reconcile still follows the build.

For the repair procedure, see [Repair a held company](#repair-a-held-company).

#### The re-proof reconcile

The open pass is proved by the selector alone: no build reads the ledger again to find a voucher that the selector left
out. So a full reconcile of the company follows the flip of a build whose open pass ran. A full reconcile compares
the ledger with the index in both directions and repairs the differences.

**When it runs.**

- **At the flip.** The flip queues one full reconcile at once. The enqueue is direct: it does not go through the scheduler
  tick, which queues at most `RECONCILES_PER_TICK` (4) reconciles for each tick. A re-proof that waited for the tick could
  wait behind other companies. The flip also drops the cursor of a full reconcile that is in progress, so the queued run
  starts fresh after the flip. Usually the run starts within minutes and ends after the time that a full reconcile of the
  company needs.
- **A reconcile that started before the flip.** It read the old index, so it is no re-proof. When it ends, it finds that a
  build was flipped after it started and queues one more full run, with its own continuation (it is not joined to a
  job that was queued before). The new run starts after the flip.
- **Maintenance mode.** The flip, or the end of the old reconcile, marks the full reconcile as due
  (`state.mark_full_reconcile_due`). The tick queues it after maintenance.
- **A flip with deferred parties.** The flip queues the partial reconcile of those parties and no full run, because a repair
  of a deferred party says nothing about the selector. The daily full reconcile is then the re-proof: the delay is up to 24 h.

**What it writes.** The first full reconcile that started after the flip writes one Build Summary row in the transaction of
its last step. It writes the row only when the newest row of the company (this `SELECTOR_VERSION`) is an `on` build with no
`open_fallback` that was flipped before the reconcile started. The row has `mode_effective` = `reconcile`, the verdict `miss`
or `clean`, the counters `reason`, `vouchers` (the vouchers that the run repaired), `late`, `missed`, `rows` and
`differing`, and no `sample`.

**The late rule.** A voucher that has a ledger row (as writer or as target, in any state) that was created or changed after
the ledger watermark of the build start (`ple_start` in the counters of the build) is read again by the replay or the delta
of that build, whatever the selector chose. A repair of it is `late`, and it is not a selector miss. The verdict is `miss`
only when `missed` (`vouchers` less `late`) is more than 0. A re-proof with only late repairs is `clean`. If the read of the
watermark or of the late vouchers fails, no repair counts as late (the repair then reads as a miss) and the run logs the class.

- **Verdict `miss`.** The company has a hold (`reconcile_miss`). The reconcile queues the alert `open_selector_reconcile_miss`
  (counts only). The index is repaired now.
- **Verdict `clean`.** The open pass is proved. The row does not release a hold, and it is not written after an `on` build
  that is a `miss` itself (the canary found a difference): that hold ends with a clean `shadow` build.
- **Later reconciles** write nothing: once the row exists, it is the newest row. A partial reconcile writes nothing. A
  reconcile of a company whose newest build was `shadow` or `off`, or fell back, writes nothing.
- **A failed write.** A failure to write the row never fails the reconcile. It logs `pcal2_reconcile reproof_failed
  class=<Class>`. If this run was the re-proof and it repaired a voucher that no later change explains, the alert goes out with
  `evidence=unwritten` and the company has no hold. A failed read of the re-proof target logs `pcal2_reconcile
  reproof_read_failed class=<Class>` and queues no alert: a normal daily repair never raises a `reconcile_miss` alert from a read error.

Each re-proof writes one `pcal2_metrics op=reproof` line with `verdict`, `vouchers`, `late` and `missed`. It is at ERROR level
for a `miss` (production keeps it) and at INFO level for a `clean` row.

The row is not a build: no rule that reads builds (the budget, the walk fallback, the `on` and `fell_back` counts) takes it
for one. A `reconcile_mismatch` alert on a company whose newest build ran `on` is a selector miss only for the first full
reconcile after the flip; a later one holds nothing, so report it (see [Respond to alerts](#respond-to-alerts)).

#### Failure, resume and maintenance

- **A selector error.** An error that is not a job deadline, a deadlock, a lost lock or a write conflict rolls the unit back to
  its savepoint. The selector ends for the build with `select_error` set to the class name. The build goes on with the
  full pass. The alert is `open_selector_failed`. A read of the company path that runs past `SELECT_COMPANY_STATEMENT_S` is
  one of these errors (`CompanyReadTimeout`).
- **`NoProgress`.** A select unit that does not move the cursor ends the selector with this class. Without it, the walk
  would never end.
- **`Budget`.** The units of the build went past the selector budget (see Phase 2a). The selector ends with this class and the
  verdict is `no_evidence`.
- **`DeadResume`.** A select unit that died (for example a killed worker) is charged once to the selector (`dead_resumes`,
  limit `SELECT_DEAD_RESUMES_MAX`). The charge does not count toward `RESUME_CAP`. The next select unit sees the charge, ends the
  selector with `DeadResume` and the build goes on with the full pass. The same rule holds for a dead c2 unit
  (`C2_DEAD_RESUMES_MAX`). The old path then reads the rest of phase 1b. A dead c2 unit gives no alert. Both cases give the
  verdict `no_evidence`. A dead unit of the company path also makes the next build take the walk (see Two read paths). The failed unit
  was rolled back and left no cursor, so the summary writes `path` = `company` for a select that ended with `DeadResume` or
  `CompanyReadTimeout` before its first commit. The next build reads that word.
- **A c2 error.** c2 ends for the build and the old per-invoice path reads the same range. The alert is `open_selector_failed`
  with `phase=outliers`.
- **A compare error.** The compare ends for the build (`compare_error`). The verdict is `failed`.
- **A mark error.** The replay or the reconcile could not move `miss` rows to `late` (`mark_error`). The alert has `phase=mark`
  and the verdict is `failed`.
- **A summary error.** The step that writes the summary row failed. It rolls back to its savepoint and the flip goes on, but
  the build has no row and the hold read cannot see it. The alert is `open_selector_summary_failed`, a kind of its own: the
  alerts are kept once for each kind, company and build, so an `open_selector_failed` alert of the same build could hide it.
- **A hold read error.** The build runs `on` with no hold check. The alert is `open_selector_hold_read_failed`
  (see [The hold](#the-hold)).
- **Maintenance.** A select unit ends after its current step, like other rebuild units. The checkpoint keeps the cursor.
  The next slice continues from the cursor with no resume charge (see [Stop v2 background work](#stop-v2-background-work)).
  The summary counts these stops in `stopped`.

Every alert message has the class of the error (`class=<Name>`). A database error adds its number (`errno=<n>`): for example
1205 is a lock wait, 1213 a deadlock, 1146 a missing table and 1114 a full disk. The text of an error never goes in an alert,
because a database error text holds the query and a query holds a company name.

The log lines (file log `payment_calendar`) also hold the class name only: `pcal2_select failed`, `pcal2_c2 failed`,
`pcal2_compare failed`, `pcal2_summary failed` and `pcal2_mark_replayed failed`. Most of them are warnings. The production log
level (ERROR) does not write warnings, so these lines show only when the log level of the bench is lowered. The alerts do not
depend on the log level. Use the alert and the Build Summary counters first.


#### Build Summary

The DocType `Jarvis Payment Calendar Build Summary` holds one row for each flipped build. The flip writes it. It is the
evidence of the hold and the measurement of the build. Only Administrator can open it in the desk. A build that has no selector
also gets a row (verdict `no_select`).

| Column | Content |
| --- | --- |
| `company`, `build_version`, `selector_version`, `flipped_at` | The build and the version of the selector rules that the build froze at its start (`SELECTOR_VERSION`; a build that ran across a change of the number keeps the old number, so it is no evidence of the new rules). |
| `mode_frozen`, `mode_effective` | The mode at the start, and the mode at the end after any downgrade. A row that a full reconcile writes after an `on` build has `mode_effective` = `reconcile` and the counters `reason`, `vouchers`, `late`, `missed`, `rows` and `differing` (see [The re-proof reconcile](#the-re-proof-reconcile)). |
| `verdict` | One of the values in the table below. |
| `counters` | Numbers and plain words only, as JSON: `path`, `company_rows`, `company_entries` (the real row count of a walking company, the measure of the selector budget), `fallback` (`walk_after_dead_company` when a dead company path forced the walk), `mode_frozen`, `mode_effective`, `mode_unknown`, `select_error` (the class that ended the selector: `DeadResume`, `Budget`, `NullRowsOver`, `NoProgress`, `CompanyReadTimeout` or another class), `mark_error`, `select_ms`, `select_budget_ms` (the time budget of the build's select: 20 min, or the scaled one; 0 with no selector), `select_pages`, `select_rows`, `rows_examined`, `select_unit_max_ms`, `doubled`, `aggregated`, `null_rows`, `candidates`, `candidate_ple_rows`, `built` (the vouchers of the phase 2 pass that ran last, in every mode that has a selector), `produced`, `missing`, `late`, `deferred`, `misses`, `miss_overflow`, `outlier_diff`, `compare_error`, `c2_units`, `c2_unit_max_ms`, `c2_error`, `c2_dead_resumes`, `hist_ms`, `outliers_ms`, `phase2_ms`, `replay_ms`, `ple_start` (the ledger watermark at the build start, ISO text: the re-proof reads it), `open_units`, `open_built`, `open_unit_max_ms`, `open_ms` (the time of the open pass), `open_fallback` (`error`, `config` or `version`, empty when the open pass ran to its end), `held_by` (`reconcile_miss`, `canary_miss` or `shadow_miss` when a hold made a build that asked for `on` run `shadow`, else empty), `wall_ms`, `busy_ms`, `slices`, `units`, `stopped` and `resumes`. |
| `sample` | The first 50 `miss` keys (`SAMPLE_MAX`), as voucher type and number. This is the only column that holds voucher names. |

The verdict is the first match in this order.

| Verdict | Meaning |
| --- | --- |
| `no_select` | The build has no selector block (mode `off`, an unreadable key, or a site before `migrate`). |
| `incomplete` | The key went to `off` during the build, the selector never finished, or more than 1,000 parties were deferred. |
| `miss` | `miss_overflow` or `outlier_diff` is not 0. |
| `failed` | `mark_error` is set: the `miss` count proves nothing. |
| `miss` | At least one `miss` row remains. |
| `no_evidence` | A select unit died (`DeadResume`) or the selector went past its budget (`Budget`). The evidence has a gap. This is not a failure. |
| `unsupported` | `NullRowsOver`: too many entries with an empty against number. |
| `failed` | Any other selector error, a compare error or a c2 error. |
| `no_evidence` | A c2 unit died. |
| `clean` | None of the above. |

A `miss` verdict queues one alert for the build. In mode `shadow` (a held build or a debug build) it is `open_selector_miss` (the message starts with `shadow_miss`). In mode `on` it is `open_selector_canary_miss` (the message starts with `canary_miss`). The two kinds are separate because one alert is kept for each kind, company and day. The build also writes one `pcal2_metrics op=rebuild_summary`
line with `verdict`, `wall_ms`, `busy_ms`, `path`, `produced`, `misses`, `mode_effective`, `held_by`, `open_fallback` and `open_ms`.

Retention: `pcal_daily` deletes the rows with `flipped_at` older than `SUMMARY_KEEP_DAYS` (400 days). A Company deletion or a
Transaction Deletion Record keeps the rows and sets their `sample` column to empty. The rows are keyed by the company name,
so a company that is created again under the same name inherits them, hold included: its next build is one extra check
build at most. A Company rename purges the index of the old name and empties its samples; the new name has no rows. A
Company merge purges the index of both companies. It empties the samples of the old company only: the survivor keeps its
rows, so its hold and its samples. The 45-day retention drop of an inactive company that still exists keeps the `sample`
column and the rows. A Transaction Deletion Record for the whole site also empties the
`sample` column of every row, in chunks of `DELETE_CHUNK`, in the job `purge_sitewide_job`. The record queues that job when
another company has Index State or any row still has a `sample`.

The purge empties the `sample` column of one company after it locks and deletes the Index State row of the company. A
flip locks the Index State row first, then inserts the summary row, and updates the Index State row last. The purge also
locks the Index State row first. The table has the index
`company_version` (`company`, `selector_version`). It serves the hold read, the budget read and the health counts. The empty-out first
reads the rows of the company (a read that takes no lock). Then it updates the rows that have a `sample`, by name, in
chunks of `DELETE_CHUNK`. So the write locks no row of another company. If a company has no Index State row, the
empty-out is the last write of the purge.

A Company delete reads data before the purge starts. Thus its view can be older than a commit of a calendar job. With
`innodb_snapshot_isolation` ON, MariaDB then refuses the purge with error 1020 and stops the full delete. For this reason
the purge sets the variable OFF with `SET SESSION` while it locks and writes rows, and then sets it ON again. The global
value does not change. The database user of the site needs no special right for `SET SESSION` on this variable.

The view of the delete does not show a summary row that a flip commits during the delete. For this reason, the purge
also updates the summary row of the current build, by its name. It gets the build version from the locked Index State
row. This is a part of the delete: if the delete rolls back, the sample stays. If the current build has no summary row,
this update takes a gap lock. Then a flip of another company can wait, and after the lock wait timeout its slice rolls
back and runs again. If all attempts fail, `error_code` is `WriteConflict@replay`, and `pcal_tick` resumes the build
later. In a Company merge, this lock can deadlock with a flip of the surviving company. If the merge fails, it changed
nothing, so do the merge again.

In two cases a sample can stay until the 400-day retention deletes its row. In the first case, two flips of the company
commit during one delete, and the older sample stays. In the second case, a flip commits during the delete, and then a
different purge removes the Index State row before this purge locks it.

If the view of the delete has no Index State row, the purge empties only the rows that the view shows. The tick purges a
later Index State row of a deleted company, and that purge empties the new sample.

To read the latest rows of a company, run this in `bench --site "$SITE" console`. The query leaves out `sample`.

```python
frappe.get_all(
    "Jarvis Payment Calendar Build Summary",
    filters={"company": "COMPANY"},
    fields=["build_version", "flipped_at", "mode_effective", "verdict", "counters"],
    order_by="flipped_at desc",
    limit=3,
)
```


#### Health report and the hold

`schedule.health()` shows the selector report under `open_selector`: `{mode, on, fell_back, failed, held}`. `mode` is the value of
the key: `off`, `shadow`, `on` or `unreadable`. The four counts come from the newest Build Summary row of each company of
the current `SELECTOR_VERSION`, for the companies that were opened in the last `ACTIVE_FOR` (7 days). They hold no names.

| Count | Meaning |
| --- | --- |
| `on` | Companies whose newest build ran the open pass. |
| `fell_back` | Companies whose newest build asked for `on` and ran the full pass (it has an `open_fallback`). |
| `failed` | Companies whose newest build has the verdict `failed` (a select, c2, compare or mark error). A `failed` build is not a hold. |
| `held` | Companies that are held: the newest row that is a `miss` or a clean `shadow` build is a `miss` (see [The hold](#the-hold)). |

A re-proof row is not a build for `on`, `fell_back` and `failed`. It counts for `held`. A `held` count above 0 needs the procedure in
[Repair a held company](#repair-a-held-company). A `fell_back` or `failed` count that stays high needs a look at the `open_fallback` and
`select_error` counters of the newest rows. If the report cannot be read, `health()` still answers: it logs the class of the
error (`pcal2_health selector_report failed class=`) and shows zero counts. `open_selector.selector_counts(companies=None)`
returns the same counts. Pass a list to read specific companies. `open_selector.hold_reason(company)` returns the hold word of
one company, or `None`.

The alerts name a company by its digest only. `open_selector.selector_companies(companies=None)` maps a digest to the company.
It is for `bench execute` only (it is not whitelisted, so no web caller can read it). It lists the companies that are held,
that fell back to the full pass, or whose newest build failed. Each entry has `company`, `digest`, `mode` and `verdict` (of the
newest build), `open_fallback` and `held_by`.

#### Runbook

Set `SITE` to the target site. Replace `COMPANY` with the company name.

1. Read the mode, the counts and the hold. The commands make no change.

   ```bash
   bench --site "$SITE" execute jarvis.payment_calendar.v2.switches.open_selector_mode
   bench --site "$SITE" execute jarvis.payment_calendar.open_index.open_selector.selector_counts
   bench --site "$SITE" execute jarvis.payment_calendar.open_index.open_selector.selector_counts --kwargs "{'companies': ['COMPANY']}"
   bench --site "$SITE" execute jarvis.payment_calendar.open_index.open_selector.hold_reason --args "['COMPANY']"
   bench --site "$SITE" execute jarvis.payment_calendar.open_index.open_selector.selector_companies
   bench --site "$SITE" execute jarvis.payment_calendar.v2.schedule.health
   ```

   `selector_companies` maps the digest of an alert to a company (see [Health report and the hold](#health-report-and-the-hold)).
   `open_selector_mode` returns `on` when the key is absent, and `None` when the value is not `off`, `shadow` or `on`.
   `hold_reason` returns `reconcile_miss`, `canary_miss`, `shadow_miss` or `None`.

2. Start a manual build. The mode must be `on` or `shadow`. If the key is `off`, the build has no selector and no selector
   evidence. A company that has a hold runs `shadow`. Read `mode_effective` and `held_by` in the Build Summary row to see which mode ran.

   ```bash
   bench --site "$SITE" execute jarvis.payment_calendar.open_index.rebuild.start_rebuild --kwargs "{'company': 'COMPANY', 'reason': 'periodic'}"
   ```

   The command returns the new build version. `None` means that a build already runs, the writer lock is busy, or the company has
   no Index State. For `None`, find the cause before you run the command again:

   - A build already runs: `health()["index_state"]` shows `building` for it. Wait for the flip. Do not start a second build.
   - The writer lock is busy: a delta or another unit holds it. Run the command again after a minute.
   - The company has no Index State: no user has opened the calendar of this company. Open it once (or run
     `jarvis.payment_calendar.open_index.rebuild.start_rebuild` with the reason `first_fill`), then run the command again.

   A first build of a large company can take hours.

3. **Kill switch.** Set the key to `off` to stop the selector (a plain full rebuild, no selector evidence). Set it to `shadow` to
   build every voucher and keep the evidence. When the cause of a problem is unclear, set `shadow` first: it keeps the evidence
   and a clean `shadow` build releases a hold. The key does not stop a build that is already in its replay (see [The switch](#the-switch)). A new build then runs in that mode. A build in progress reads the key at its next
   unit: the change takes effect at the next unit, with no restart. An `on` build that is lowered builds the full pass for the
   rest of the build (`open_fallback` = `config`). A build that is lowered to `off` gets the verdict `incomplete`. To restore
   the default, set `on`, or remove the key with `None` (an absent key is `on`).

   ```bash
   bench --site "$SITE" set-config pcal_v2_open_selector off
   bench --site "$SITE" set-config pcal_v2_open_selector shadow
   bench --site "$SITE" set-config pcal_v2_open_selector on
   bench --site "$SITE" set-config pcal_v2_open_selector None
   ```

   To stop the selector on every site of the bench, set the key in the common site config. A site value takes precedence, so
   a site that has its own value keeps it. Check the sites first.

   ```bash
   bench set-config -g pcal_v2_open_selector off
   bench set-config -g pcal_v2_open_selector on
   ```

   **Dark ship.** The default is `on`, so a release that has the selector builds open-only at once. To ship it dark, set the
   key to `off` for the bench before the release, and release the code. Then enable one internal site: set the key on that
   site (a site value takes precedence over the bench value), start a build (step 2) and check it (step 5). When it is
   proved, remove the bench key. Every other site is then `on`.

   ```bash
   bench set-config -g pcal_v2_open_selector off
   bench --site "$INTERNAL_SITE" set-config pcal_v2_open_selector on
   bench set-config -g pcal_v2_open_selector None
   ```

   To check the change, start a build (step 2) and read the Build Summary row after the flip. Run this in
   `bench --site "$SITE" console`. The query leaves out `sample`. Check `mode_frozen` and `mode_effective` in `counters`, then
   `open_fallback` (`config` means the key lowered an `on` build), `held_by` and `open_units`.

   ```python
   frappe.get_all(
       "Jarvis Payment Calendar Build Summary",
       filters={"company": "COMPANY"},
       fields=["build_version", "flipped_at", "mode_effective", "verdict", "counters"],
       order_by="flipped_at desc",
       limit=3,
   )
   ```

4. After a `migrate` whose ERPNext patches changed the Payment Ledger Entry, start a new build with the `start_rebuild`
   command above. The index of the earlier builds was built from the old ledger.

5. Check an `on` build after a deploy. Read the Build Summary row (query above) and check these counters:
   `mode_effective` = `on`, `held_by` empty, `open_fallback` empty, `open_units` at least 1, verdict `clean`. `open_built` is
   more than 0 when the company has an open voucher: for a company with no candidate (no open voucher at all) the open pass
   ends in its first unit with `candidates` = 0 and `open_built` = 0, and that is correct. `open_fallback` = `error` means a
   select error: read the alert [Read an `open_selector_failed` alert](#read-an-open_selector_failed-alert). `config` means the
   key was lowered, and `version` means that `SELECTOR_VERSION` changed during the build. The re-proof full reconcile of the
   company is queued at the flip (see [The re-proof reconcile](#the-re-proof-reconcile)). It usually starts within minutes. If a
   reconcile of the company was already running at the flip, one more full run follows its end. If the flip had deferred
   parties, or maintenance mode was on, the re-proof can take up to 24 h (the daily full run, or the first tick after
   maintenance). When it ends, read the newest Build Summary row of the company: `mode_effective` = `reconcile` and the verdict
   `clean` mean the build was proved. `open_selector_reconcile_miss` means the open pass left out a voucher (see
   [Repair a held company](#repair-a-held-company)).

6. Revert the code. Do these steps in order. Do not revert the code first.

   1. Set the key to `off` (step 3). A build in progress that froze `on` finishes as a full pass, unless it is already in its
      replay (the key does not stop that build).
   2. Wait until no build runs: `health()["index_state"]["building"]` is 0 (step 1). Code from before the open pass cannot read
      the cursor of an open pass, so a build that is still running breaks after the revert.
   3. Start a build (step 2) and read `mode_effective` = `off` in its Build Summary row.
   4. Revert the code and run `migrate`. The open-only build adds no table and no column for itself, and needs no
      `INDEX_FORMAT` change, so no rebuild is forced.
   5. If you revert to code from before the selector, drop the two tables. That code does not know them, so its purge and
      janitor leave their rows, and its Company purge does not blank the `sample` column. Run the statements in
      `bench --site "$SITE" mariadb`.

      ```sql
      DROP TABLE IF EXISTS `tabJarvis Payment Calendar Open Candidate`;
      DROP TABLE IF EXISTS `tabJarvis Payment Calendar Build Summary`;
      ```

7. Rebuild the companies whose newest build ran `on` (for example after you fix a selector rule, or when the cause of a miss
   is unclear and you set the key to `shadow`). Run this in `bench --site "$SITE" console`. It reads the same rows as
   `selector_counts` and starts one build for each company. A company that has a build in progress gets `None` and is
   left as it is. The key sets the mode of the new builds.

   ```python
   from jarvis.payment_calendar.open_index import open_selector, rebuild

   for company, fact in open_selector._company_facts(None).items():
       mode, _verdict, fallback = fact["build"] or ("", "", "")
       if mode == "on" and not fallback:
           print(company, rebuild.start_rebuild(company, "periodic"))
   ```

#### Read an `open_selector_failed` alert

The Error Log row has the title `jarvis.payment_calendar.open_selector_failed` and one message:
`select failed class=<X> phase=select`, `c2 failed class=<X> phase=outliers`, `compare failed class=<X> phase=compare`,
`mark failed class=<X> phase=mark` or `mode_unknown phase=start`. A failed hold read has its own alert kind,
`open_selector_hold_read_failed`, with the message `hold_read_failed class=<X> phase=start`. A failed summary has
its own alert kind, `open_selector_summary_failed`, with the message `summary failed class=<X> phase=summary`. A database
error adds `errno=<n>` after the class.
The alert is once for each company and build each day. For `phase=select` and `phase=start` the build goes on with the full pass or the default path, so the figures stay correct. In mode `on` a `phase=select` alert gives `open_fallback` = `error`: the build runs slower, with no loss of data. The phase `select` covers the select units and the open pass of mode `on`.

| Class | Action |
| --- | --- |
| `DeadResume` (select) | A worker died during a select unit. Check the worker log and memory. The next build runs `on` again. |
| `NullRowsOver` | The site has more than 100,000 entries with an empty against number. The verdict is `unsupported`, and every build of the company runs the full pass. Run the count below (it reads the index only and writes nothing) and report it to the maintainers. |
| `Budget` | The units of the build went past the selector budget. The verdict is `no_evidence`. Read `select_ms`, `rows_examined` and `select_budget_ms` in the Build Summary row. The cause is a large site that has a small company, or a slow database. Report the numbers to the maintainers. |
| `CompanyReadTimeout` | A read of the company path ran past `SELECT_COMPANY_STATEMENT_S` (60 s). The verdict is `failed`. The next build of the company takes the walk. Report `company_rows` to the maintainers. |
| `mark` (the message has `phase=mark`) | The replay could not move `miss` rows to `late`. The verdict is `failed`. Read the `errno` of the message. This is a `shadow` build: start a new build. |
| `summary` (the alert `open_selector_summary_failed`, the message has `phase=summary`) | The flip wrote no Build Summary row for this build, so the hold read cannot see it. Read the `errno` of the message and start a new build. |
| `mode_unknown` (the message has `phase=start`) | The key `pcal_v2_open_selector` holds a value that is not `off`, `shadow` or `on`. The build ran as `off`. Correct the key (runbook step 3). |
| `hold_read_failed` (the alert `open_selector_hold_read_failed`, the message has `phase=start`) | The build could not read the hold, so it ran `on` with no hold check. The re-proof reconcile still follows it. Read the class and the `errno`, correct the cause, and run runbook step 1 to read the hold of the company. |
| `CandidateLoss` (the alert has `phase=select`, mode `on`) | The open pass found fewer candidate rows than the select units stored: rows were lost during the build (a purge, a restore, a stray delete). The build ran the full pass, so the calendar is correct. The verdict is `failed`. Check what removed the rows (Company purge, janitor, restore), then start a new build. |
| `NoProgress` | The cursor did not move. Report the company digest, the build version and the `counters` of the Build Summary row to the maintainers. |
| Any other class | Read the class and the `errno` of the message and correct the cause, for example a lock wait (1205), a deadlock (1213) or a lost connection. If you need more detail, lower the log level of the bench and read the `payment_calendar` file log (`pcal2_select failed`, `pcal2_c2 failed` or `pcal2_compare failed`): the production level (ERROR) does not write these lines. Start a new build. |

The count for `NullRowsOver` is the same read that the selector makes. It counts up to 100,001 entries of the ledger index
and no table row. Run it in `bench --site "$SITE" mariadb`.

```sql
SELECT COUNT(*) FROM (
  SELECT 1 FROM `tabPayment Ledger Entry`
  FORCE INDEX (against_voucher_no_against_voucher_type_index)
  WHERE against_voucher_no IS NULL OR against_voucher_no = ''
  LIMIT 100001
) AS bounded;
```

A result of 100,001 means that the count is over the limit.

A c2 alert has no effect on the data: the old path read the range. A compare alert gives no `miss` evidence for the build. In mode `on` a
compare error ends the canary only: the open pass goes on and the verdict is `failed`. A `failed` verdict is not a hold, so the next build of a company that has no hold runs `on`. It does not end a hold that exists.

#### Read an `open_selector_miss` alert

The message is `shadow_miss misses=<n> late=<n> deferred=<n> outlier_diff=<n> overflow=<n>` (kind `open_selector_miss`, mode
`shadow`) or `canary_miss` with the same fields (kind `open_selector_canary_miss`, mode `on`), and the initials of the voucher
types of the sample (for example `SI=2`). It has no voucher name. The kind `open_selector_miss` comes from a held build or a
debug build only. For `shadow_miss`, the shadow build made vouchers that the selector did not list, or the outlier rows of
phase 1b differ from the build. Mode `on` would have left these out. For `canary_miss`, the build was an `on` build and the
outlier rows differ (`misses`, `late` and `deferred` are 0 in mode `on`). The index of that build can lack or hold a wrong row
for those invoices. For `open_selector_reconcile_miss`, see [The re-proof reconcile](#the-re-proof-reconcile): the message is
`reconcile_miss missed=<n> late=<n> rows=<n> differing=<n>`. For all three kinds, the procedure is
[Repair a held company](#repair-a-held-company).

1. Read the Build Summary row of the build (query above). `misses` are the `miss` rows that remain. `late` and `deferred`
   are explained misses and do not trigger the alert alone.
2. Report the company digest, the build version, the counts and the voucher types to the maintainers. Keep voucher names out of
   tickets, logs and chat. The names are in the `sample` column, which only Administrator can read.
3. For `outlier_diff` alone, one false difference is possible: an invoice edited before the build start and committed after
   phase 1b read it. The maintainers decide whether a `miss` is false.

#### Repair a held company

One procedure for the three `miss` alerts (`open_selector_miss`, `open_selector_canary_miss`, `open_selector_reconcile_miss`).

**What the hold does.** The company has a hold (see [The hold](#the-hold)). You do not change the key for one company: its next
build runs as `shadow` and builds every voucher, so that build is the repair. The calendar of the company can be wrong for the
vouchers of the sample until that build flips, and for a reconcile alert the reconcile has repaired the index already. Start the
repair build at once:

```bash
bench --site "$SITE" execute jarvis.payment_calendar.open_index.rebuild.start_rebuild --kwargs "{'company': 'COMPANY', 'reason': 'periodic'}"
```

Set the key to `shadow` (runbook step 3) when the cause is unclear, when more than one company shows a `miss`, or when you cannot
tell which company is wrong (use `selector_companies` to map the digest of the alert to a company): the key lowers every company
of the site, and it is the one switch that stops the open pass at once. It does not stop a build that is in its replay.

**The exit.** After the repair build flips, read its Build Summary row: `held_by` names the hold and `mode_effective` is
`shadow`. Run `hold_reason` (runbook step 1). Only a clean check build ends the hold.

1. **The check build is clean.** Its verdict is `clean` and it ran in mode `shadow`: the hold ends and the next build runs
   `on`. A false miss (the maintainers have judged it: for example the one false outlier difference described above) ends the
   same way. No command clears a hold.
2. **The check build is not clean.** The verdict is `miss` again (`shadow_miss`), or `no_evidence`, `failed`, `incomplete`,
   `unsupported` or `no_select`, or the build ran `off`. The hold stays and the next build runs `shadow` again. Read the
   cause in the row and in the alerts and start another build. If the miss is real, the maintainers correct the code and
   bump `SELECTOR_VERSION`. The bump clears the hold of every company.

The operator exits are the key at `shadow` (a clean `shadow` build releases the company) and the key at `off` (no selector
runs and the hold stays in the rows), and the `SELECTOR_VERSION` bump.

If the alert has `evidence=unwritten`, the company has no hold, because the re-proof row was not written. Set the key to
`shadow` (runbook step 3), start a build (runbook step 2), and set the key to `on` again after its flip.

### Check read limits and caches

- A restricted read job has a limit of 50,000 rows per source read (`RESTRICTED_READ_MAX_ROWS`).
  The job counts book rows, Open Item rows and invoice membership rows before access checks. If a
  source read goes over the limit, the job stores an `invalid_request` reply with `retryable: false`
  for up to 300 seconds (`RESTRICTED_TTL_S`). If the view has date filters, try a smaller range. If the read still fails,
  report the company digest and the affected view to the maintainers for a review of the limit.
- A sorted key list holds up to 16 MiB (`KEY_LIST_MAX_BYTES`). Each key record must fit in 192 bytes
  (`KEY_RECORD_BYTES`). If the known row count exceeds the record budget, the request goes directly to
  date paging. If a build hits either limit, it stores a `too_large` marker in the user-bound
  `list-capacity` key for up to 30 minutes (`BOOK_KEY_TTL_S`). The marker prevents another build for that
  selection and lets the list use date paging when totals are available and the user can sort by date.
  Start at the first page when the sort changes. Use a smaller selection if you need a different sort.
- The `candidate-types` Redis cache holds the Open Item voucher types for a company, side, source and
  build at a given writer stamp. It expires after 300 seconds (`CANDIDATE_TYPES_TTL_S`). A change to the
  stamp causes a cache miss. If Redis is unavailable, the read gets the types from MariaDB. If these
  reads become slow, check Redis and how often the index writer changes the stamp.

### Run a job by hand

Set `SITE` to the target site. Replace `COMPANY` and `BUILD` in the commands with the company and the
current building version. The overview command runs as Administrator. It returns `forbidden` before the
switch. `warm.dispatch` requires `TRIGGERS_ENABLED`.

```bash
bench --site "$SITE" execute jarvis.payment_calendar.api_v2.get_overview --kwargs "{'company': 'COMPANY'}"
bench --site "$SITE" execute jarvis.payment_calendar.v2.warm.dispatch
bench --site "$SITE" execute jarvis.payment_calendar.v2.export_job.janitor
bench --site "$SITE" execute jarvis.payment_calendar.open_index.jobs.enqueue_delta --kwargs "{'company': 'COMPANY'}"
bench --site "$SITE" execute jarvis.payment_calendar.open_index.jobs.enqueue_reconcile --kwargs "{'company': 'COMPANY', 'full': True}"
bench --site "$SITE" execute jarvis.payment_calendar.open_index.rebuild.start_rebuild --kwargs "{'company': 'COMPANY', 'reason': 'periodic'}"
bench --site "$SITE" execute jarvis.payment_calendar.open_index.open_selector.selector_counts
bench --site "$SITE" execute jarvis.payment_calendar.open_index.jobs.enqueue_rebuild_slice --kwargs "{'company': 'COMPANY', 'build_version': BUILD}"
```

Deploy `pcal-index-2` outside business hours. Expect a burst of rebuild slices
on the `default` queue. Large rebuilds share one site slot. The old and new builds
can hold up to twice the usual open-item rows until the rebuild finishes and the
janitor clears the old build. Companies with advance-settled claims can show
“Incomplete data” while the old build serves. Reconcile can report
`reconcile_mismatch` once per company after deploy as it removes rows from the
old build. Investigate repeated alerts after the new build starts serving.
Reverting the format also starts a rebuild and can cause the one-time alert.

### Check changes that need a reconcile

The delta reads recent change records. The following six paths can change the ledger or index without
leaving a change record that the delta can use. The affected figure can keep its old value until the next
reconcile. Allow up to 6 hours at the normal schedule. To check a known case sooner, queue a full reconcile.

1. A party rename.
2. Deletion of a document with its linked ledger entries.
3. Deletion of a Loan in Lending, which removes the linked journal ledger rows.
4. A repost that leaves no ledger row.
5. A migration patch that rewrites ledger amounts. The Patch Log marks this change for the reconcile.
6. A direct database edit of a Payment Schedule due date.

### Check the export wait list

A site has two export slots. Each user can have one queued or running export. The site wait list lets
exports take the next free slot in order. From `bench --site "$SITE" console`, read the first 20 entries,
starting at the head. These commands read the list without changing it.

```python
from jarvis.payment_calendar.v2.keys import export_wait_key

frappe.cache.execute_command("LLEN", export_wait_key())
frappe.cache.execute_command("LRANGE", export_wait_key(), 0, 19)
```

The list contains export IDs waiting for a slot. An export that holds a slot can still wait for a `long`
worker. The owner can poll `get_export_status` to requeue an export whose status is `queued` if its current
job is neither queued nor running in RQ. The janitor also does this and can give an expired slot to the
next waiting export. If a wait exceeds 25 minutes or a running export loses its heartbeat for more than
3 minutes, the status poll or janitor can mark it `failed`.

The API checks Export permission on the side's invoice type. The worker checks that permission again
at the snapshot and before publication. The export applies the calendar's row gates and field masks.
The worker sends a refusal notice and records `export_refused` for `export_not_permitted` and `ledger_scope`.

### Export status contract

On Frappe v15 and v16, `get_export_status` can include a string `data.cause` when `data.state` is
`failed`. The client uses it with `data.code` to show the reason for the refusal. Queued, running,
and completed exports omit `cause`. Failed exports also omit it when the status record has no stored
cause, including records from older workers. Clients must accept both forms.

Fixture F55 shows a refusal due to field permissions. Its failed status has
`code: "export_not_permitted"` and `cause: "mask"`.

### Remove an export file

The File row is in `Home/Jarvis Payment Calendar Exports`. The completed CSV is at
`private/files/<slug>-<32 hex>.csv` under the site's directory. The retention is the value of
`delete_background_exported_reports_after` in hours, or 48 hours by default. New File rows use the
name `pcal2-<company digest>-<signature>` to identify the source company. After a User Permission change
or a migration, the revocation job deletes the File row and disk file if the ledger rule refuses access.
If the source company cannot be verified, the job removes the export when a Company permission applies.
A saved link follows standard Frappe download permissions until revocation or retention cleanup deletes the file.

The janitor deletes expired exports with a valid file mark. It also deletes signed orphan CSVs more than
2 hours old from `private/files/` and `.part` files more than 2 hours old from `private/jarvis_pcal_export/`.

For `janitor_path` or `janitor_shared_url`, the janitor leaves the File row and the disk file in place.
Use the following steps for a confirmed export. The same steps apply after a key rotation leaves an expired
export in the folder.

1. Identify the exact export File row by its name and folder. Check its `file_url` and find any other
   File row with that URL.
2. Remove only the confirmed export row. For a bad or shared path, use `frappe.delete_doc("File", row_name,
   ignore_on_trash=True)` as Administrator in the site console, then commit. This skips Frappe's disk deletion.
3. Remove the disk file only if it is the export's own regular file inside `private/files` and no File row
   still uses its path. Keep a shared file for its other row. Leave an unverified path or link in place.

Two exports can have the same `content_hash` and different `file_url` values. They expire on their own.
On v15, a rollback just after a regular File deletion can leave a row whose disk file is gone. The next
janitor run removes the row. On v16, disk deletion runs after commit.

The janitor checks file marks with the current `encryption_key` and the `db_password` fallback. When you
first add an `encryption_key`, marks made with the database password remain valid if that password stays
the same. When you replace `encryption_key`, the fallback still checks password marks. Files signed with
an earlier encryption key can stay past retention, including after a second key change. Remove those
expired exports by hand.

### Revert the v2 index release

Revert the PR. Run `bench --site "$SITE" clear-cache` to remove the cached v2 request hook. Then restart the
web workers. On a production bench that manages its processes, use `bench restart`.

Queued v2 jobs can fail at import because the v2 code is gone. These import errors are harmless. After the
export workers stop, you can delete the site's `private/jarvis_pcal_export/` stage folder.

### Stop DuckDB totals

DuckDB supplies daily and monthly Due and Posting totals when the site and file pass the checks.
Lists, exports and outstanding figures use MariaDB. On a DuckDB miss, the request uses the usual
book source chain. Check `source=duck` or the `month_sources` field for a DuckDB result. Count
`duck_miss` entries by code to see why requests used a different source.

Set `SITE` to the target site. Use the first command for one site. Use the second command for the
bench. The bench command writes to `common_site_config.json`. Remove any site override of the same
key if it prevents the bench value from taking effect.

```bash
bench --site "$SITE" set-config pcal_duckdb_disabled 1
bench set-config -g pcal_duckdb_disabled 1
```

The next request and the next batch of a running job read the new value. The read timer interrupts
an open web read after 3 seconds (`WEB_HOLD_S`). Wait for current jobs and readers to close the files
before you remove them. To start DuckDB again, restore the previous config value at the same scope.
If the key was absent, use `None` as the value to remove it.

### Check DuckDB metrics and alerts

In the `payment_calendar` INFO log, look for `pcal2_metrics` lines with `op=duck_build_slice`,
`op=duck_turn`, `op=duck_parity` or `op=duck_restore`. Use `rows`, `ms` and `outcome` to check
the work and the result. Use the company digest to match the lines. Keep company names, party names
and amounts out of logs and error reports.

| Miss code | Cause |
| --- | --- |
| `disabled` | The site or bench stop key is set. |
| `not_built` | The site has no ready pair, or the pair has an old format, token or setting. |
| `site_not_ok` | A site or file check failed. Find the `op=duck_site_check` line and read its `cause` field. |
| `stale` | The active file is too old or too many turns could not flip the active slot. |
| `unreadable` | The reader could not use the active file, or this host has a host-split flag. |
| `lease_full` | All reader leases are in use, or Redis could not grant a lease. |
| `lock_error` | A file lock or a conflicting DuckDB connection configuration prevented the open. |
| `hold_timeout` | The web read reached its time limit. |
| `replace_cap` | The request hit the change-set or row-budget limit, or it could not encode a change key. |

The site check logs each cause at most once per day per site while Redis is available. If Redis is
unavailable, each process limits its own log lines. The `cause` field gives one of these codes.

| Cause code | Check |
| --- | --- |
| `native_import_error`, `native_import_os_error` | Check that DuckDB imports in the bench environment. |
| `frappe_unsupported`, `frappe_wrapper_missing` | Check the Frappe release and its DuckDB module. |
| `filesystem_unknown`, `network_filesystem` | Check that the private directory is on a recognized local volume. |
| `isolation_not_rr` | Check the MariaDB session isolation level. DuckDB totals require REPEATABLE READ. |
| `index_missing` | Check the standard Deleted Document index for this Frappe release. |
| `low_disk` | Check the free space on the DuckDB volume. |
| `path_error` | Check directory and file access, ownership and mode. |
| `identity_error` | Check the DuckDB runtime and the site settings used by the totals. |

In Jarvis Payment Calendar Index State, compare `duck_bytes` with `duck_published_bytes` to check
file size and growth. Compare `duck_caught_up_at` with the current time to check age. Use turn
outcomes and the company Redis key `duck_flip_misses` to check retries and consecutive misses.
Use `duck_build_progress` and `duck_build_status` to check a build. A successful flip clears the
miss count. The count also expires after 20 minutes without a new miss.

Parity and publish carry the same writer retry deadline across their retries. The first attempt sets
the deadline to `WRITER_RETRY_FOR_S` (1800 s) from its start. At the deadline the job returns
`retry_expired`, queues its expiry alert and ends the retry chain. Publish releases its bench slot.
Any verifying candidate then follows [stale build recovery](#recover-a-build).

| Alert kind | Action |
| --- | --- |
| `duck_unusable` | Check `duck_pair_status`, `duck_reason` and the related alert before you rebuild. A refresh with duplicate Payment Schedule row indices marks the pair unusable with `schedule_idx_duplicate`. Check for two schedule rows with the same `idx` on one invoice. |
| `duck_flip_stalled` | Check the turn retry outcomes and lock activity. Run a turn after the lock becomes available. |
| `duck_low_disk` | Free space on the volume that contains the files and spill directory. Run the job again. |
| `duck_parity` | Check the difference against MariaDB and start a manual build. Include any direct Payment Schedule edits in the check. |
| `duck_restore_rebuild` | Check the new build status and progress. Check the file volume for missing or damaged files. |
| `duck_replace_cap` | Run a turn to reduce the set of invoice changes that the request must apply. |
| `duck_stale` | Check the `long` queue for a stalled turn. Run a turn and check that `duck_caught_up_at` advances. |
| `duck_build_failed` | Correct the failure in `duck_reason` and start a manual build. For `schedule_idx_duplicate`, check for two Payment Schedule rows with the same `idx` on one invoice. Automatic starts wait 24 hours after a build failure. |
| `duck_host_split` | On a multi-host bench, set the bench stop key. Check that the reader and worker use the same local volume. Clear the host-split flag before you start DuckDB again. |
| `duck_rebuild_cap` | Read `duck_reason` first and check the earlier build outcomes for the cause. The limit is three automatic rebuilds per company per day (`AUTO_REBUILDS_PER_DAY`). Start a manual build after you correct the cause, or let the next day's build replace the unusable pair. |
| `duck_lease_full` | Check cache Redis and concurrent reads on the host. Check the related request times if all reader leases stay in use. |
| `duck_lock_error` | Check the file reader and writer activity. Let the current job finish before you run a turn. |
| `duck_read_error` | Check the Error Log and the directory ownership and access mode. Set the site stop key if the error repeats. |
| `duck_parity_retry_expired` | Check for long waits on the company writer lock. After the lock clears, allow a candidate to recover or run an active parity check by hand. |
| `duck_publish_retry_expired` | Check for long waits on the company writer lock. After the lock clears, check that stale build recovery resumes the candidate. |

After you correct the volume, open `bench --site "$SITE" console`. Replace `READER_HOST` with the
hostname of the affected reader. The key is `jpcal2:duck_host_split:<reader-host>` with the site's
database prefix.

```python
import frappe
from jarvis.payment_calendar.duck.gate import host_split_key

frappe.cache.execute_command("DEL", host_split_key("READER_HOST"))
```

Restore the previous stop key value after you clear the flag.

### Run a DuckDB job by hand

Use the target company for `COMPANY`. For an active parity check, get the file name and nonce of the
`duck_active` slot from Index State. Use those values for `FILE` and `NONCE`. A manual build can
start during the automatic backoff. If it returns `running` or `resumed`, check the existing build.

```bash
bench --site "$SITE" execute jarvis.payment_calendar.duck.build.start_build --kwargs "{'company': 'COMPANY', 'reason': 'manual'}"
bench --site "$SITE" execute jarvis.payment_calendar.duck.refresh.run_turn --kwargs "{'company': 'COMPANY'}"
bench --site "$SITE" execute jarvis.payment_calendar.duck.parity.check --kwargs "{'company': 'COMPANY', 'target': 'active', 'name': 'FILE', 'nonce': 'NONCE'}"
bench --site "$SITE" execute jarvis.payment_calendar.duck.parity.janitor
```

Use these commands for manual checks. After the v2 launch, `pcal_duck_turns`, `pcal_parity_due` and
`pcal_duck_janitor` run on the [schedule above](#scheduled-jobs-and-queues).

### Remove DuckDB files

1. Stop DuckDB for the site and wait for open readers and jobs to close the files.
2. In the company's Index State row, get the names from `duck_file_a`, `duck_file_b`,
   `duck_build_file` and `duck_build_file2`. Use only these names for that company.
3. From `bench --site "$SITE" console`, run the commands below for each name marked for removal.
   The helper checks the file path inside `sites/<site>/private/jarvis_pcal/` and removes the
   database and its sidecars. Leave links in place for inspection.
4. Restore the stop key to its prior value. A read that finds a missing active file uses the usual
   book source chain and can queue a restore. Use the manual build command to start a rebuild yourself.

```python
from jarvis.payment_calendar.duck.files import delete_family
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.open_index.constants import LOCK_TIMEOUT_S

with duck_lock("FILE", wait_s=LOCK_TIMEOUT_S):
    delete_family("FILE")
```

A Company deletion, rename or Transaction Deletion Record removes the captured files after commit.
The DuckDB janitor retries locked files when they are old enough and Index State no longer names them.
It also clears old spill directories under `private/jarvis_pcal/tmp/`. Connections to the same database
in one process share a spill directory. Each database uses a separate directory to prevent spill file
collisions. Uninstall removes checked file families and spill files after Frappe removes Jarvis from
the installed apps.

### Revert the DuckDB release

1. From the bench directory, set the stop key for each affected site. Wait for DuckDB jobs and
   readers to release the files.

   ```bash
   bench --site "$SITE" set-config pcal_duckdb_disabled 1
   ```

2. Verify that `SITE` names the affected site. Remove its DuckDB files and spill directory.

   ```bash
   rm -r -- "sites/$SITE/private/jarvis_pcal"
   ```

3. Revert the PR and restart the workers. The revert removes DuckDB cleanup from the uninstall
   hook and the Company purge. Any DuckDB files still on disk need manual removal. The DuckDB columns
   stay in Index State. Queued DuckDB jobs can fail when they try to import the removed code.
