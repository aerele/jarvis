# Agents framework contract (frozen)

These names are frozen. The build lanes code against this page at the same time, so
a lane never renames a DocType, a field, an endpoint or a DTO key. A lane may ADD a
DTO key; it may not remove or rename one. A change to this page needs the plan
owner's approval. `jarvis/tests/test_agents_contract.py` fails when a DocType, a
field or an endpoint named here is missing.

Source: `plans/2026-11-27-agents-framework-build-plan.md`, Task 0, plus two endpoints
the owner approved for the Runs tab (`list_agent_runs`, `retry_run`).

## Identity rule

Every ERP tool call, connector call, memory read and routine step runs as ONE Frappe
user with that user's permissions. Never Administrator, never Guest, never
`ignore_permissions` in a user path. An agent's allowlists only narrow the person's
rights, never widen them.

## DocTypes and fields

Module Jarvis. All names are hash names (`autoname: hash`) unless marked as a child table.

- `Jarvis User Agent` adds: `avatar_shape` (Select: circle, square, hexagon, star),
  `avatar_color` (Data, hex `#rrggbb`), `model_ref` (Data, `provider/model`, blank =
  tenant default), `visibility` (Select: Private, Shared; default Private), `access`
  (Table: Jarvis User Agent Access), `connector_actions` (Table: Jarvis User Agent
  Connector Action), `memory_enabled` (Check, default 1), `skills_json` (JSON list of
  site skill names, max 20), `telegram_enabled` (Check), `telegram_bot_token`
  (Password), `telegram_bot_username` (Data, read only).
- `Jarvis User Agent Access` (child): `principal_type` (Select: User, Role),
  `principal` (Dynamic Link on principal_type).
- `Jarvis User Agent Connector Action` (child): `connector` (Link Jarvis Connector),
  `action` (Data).
- `Jarvis Agent Memory` (unique (agent, user)): `agent` (Link Jarvis User Agent),
  `user` (Link User), `content` (Long Text, max 8192 bytes), `version` (Data).
- `Jarvis Routine`: `agent` (Link Jarvis User Agent), `routine_owner` (Link User),
  `title`, `enabled` (Check, default 0), `version` (Int), `trigger_type` (Select:
  manual, schedule, document_event), `cron` (Data), `timezone` (Data),
  `skip_holidays` (Check), `holiday_list` (Link Holiday List), `event_doctype` (Link
  DocType), `event` (Select: after_insert, on_update, on_submit), `event_condition`
  (Code, a field filter JSON, not Python), `max_items` (Int, default 50),
  `max_model_calls` (Int, default 60), `golden_json` (JSON), `steps` (Table: Jarvis
  Routine Step), `next_run_at` (Datetime).
- `Jarvis Routine Step` (child): `step_no` (Int), `step` (Data, a registry name),
  `params_json` (JSON), `out` (Data), `label` (Data, plain words).
- `Jarvis Routine Run`: `routine` (Link Jarvis Routine), `routine_version` (Int),
  `run_user` (Link User), `trigger` (Select: manual, schedule, document_event,
  dry_run), `status` (Select: queued, running, waiting_approval, completed, failed,
  stopped), `current_step` (Int), `dedupe_key` (Data, unique), `state_json` (JSON,
  the named outputs so far), `approval_request` (Link Jarvis Approval Request),
  `exceptions_json` (JSON), `model_calls` (Int), `error` (Small Text), `started_at`,
  `finished_at` (Datetime).
- `Jarvis Routine Run Step`: `run` (Link Jarvis Routine Run), `step_no`, `step`,
  `status` (Select: ok, error, skipped, waiting), `input_json`, `output_json`,
  `model_used` (Data, `provider/model` reported by the runtime), `run_as` (Link
  User), `duration_ms` (Int).
- `Jarvis Channel Link` (unique (channel, account, sender_id)): `channel` (Select:
  telegram), `account` (Data, the agent_id the bot belongs to), `sender_id` (Data),
  `user` (Link User), `status` (Select: active, revoked), `linked_at` (Datetime).
- `Jarvis Channel Link Code`: `code_hash` (Data, unique, sha256 of the code), `user`
  (Link User), `agent` (Link Jarvis User Agent), `expires_at`, `used_at` (Datetime).
- `Jarvis Approval Request` adds: `routine_run` (Link Jarvis Routine Run) and the
  `source` option `Routine`.

The two composite unique indexes are created in each DocType's `on_doctype_update`
(`agent_user`, `channel_account_sender`).

## Row access

- `Jarvis Agent Memory`, `Jarvis Routine Run`, `Jarvis Routine Run Step`, `Jarvis
  Channel Link`, `Jarvis Channel Link Code`: role permission System Manager only. The
  API reads and writes them with `frappe.db` / `frappe.qb` after `may_use` or an owner
  check (system-context comment on each), never `get_doc(...).save(ignore_permissions=True)`.
- `Jarvis Routine`: `Jarvis User` READ only with `if_owner`, plus a
  `permission_query_conditions` hook and `has_permission` on `routine_owner = session user`;
  System Manager gets no access to other people's routines. Every write goes through `jarvis.agents.routine_store`, which sets
  `doc.flags.from_agents_api = True` before insert or save. Without that flag (and
  without System Manager) the controller sets `routine_owner` to the caller. On every
  path: a new routine is saved with `enabled = 0`; `routine_owner` never changes after
  insert; `version` and `next_run_at` keep their stored values (the server writes them
  with `frappe.db.set_value`); a write from inside a tool call is refused; the
  routine's `agent` must pass `access.may_use(agent, routine_owner)` when the routine
  is added, moved to another agent or switched on (a person who lost access can still
  switch it off or delete it); `max_items` is held to 1..50 (empty = 50), `max_model_calls` to
  1..60 (empty = 60); `event_condition` must be a JSON object; a schedule needs a valid
  cron (and a holiday list when `skip_holidays`); a document event needs
  `event_doctype` and `event`; every step needs a step name (Task 5 checks it against
  the registry).
- Every DocType above also has a `permission_query_conditions` hook on its person
  field (`user`, `run_user`, `routine_owner`; a run step is visible through its run's
  `run_user` or its own `run_as`), System Manager included, Administrator exempt. So
  the agent's own `get_list` / `query` tools never reach another person's memory,
  routines, runs, run steps or links.

## Write paths

- `Jarvis Routine` rows are written only through `jarvis.agents.routine_store`:
  `save_routine(values: dict, *, owner: str, name: str | None = None) -> str`
  (insert or update for `owner`, returns the name; a new routine is saved off),
  `set_enabled(name: str, enabled: bool, *, owner: str) -> None` (the only way to
  switch a routine on) and `delete_routine(name: str, *, owner: str) -> None`. Each
  raises `frappe.PermissionError` when the stored `routine_owner` is not `owner`.
  The callers check the session user and `may_use` first.
- `Jarvis Routine Run`, `Jarvis Routine Run Step`, `Jarvis Agent Memory`, `Jarvis
  Channel Link` and `Jarvis Channel Link Code` rows are written with `frappe.db`,
  `frappe.qb` or `new_doc` + `insert(ignore_permissions=True)` in system context,
  after an owner or `may_use` check, each with a system-context comment.
- Row-level `has_permission` hooks on all six doctypes allow only Administrator or the
  person on the row (`user`, `run_user`, `routine_owner`; a run step uses its run's
  `run_user`). System Manager gets no pass.
- `Jarvis Routine Run.dedupe_key` is NULL (`None`), never `""`, when a run has no key:
  the unique index treats two empty strings as a clash.
- The telegram bot token is never returned by any DTO and never logged.

## Door and access

`jarvis.agents.access` and `jarvis.agents.door` (Task 1). Every use path calls
`may_use` (or `door.admit`, which calls it); every edit path calls `may_edit` (the
prototype `user_agents.get_owned` is the same rule). Neither keeps a cache: each call
reads the agent row, its `access` rows and `User.enabled` fresh, and roles come from
Frappe's roles cache, which Frappe clears on a role change. So an unshare, a removed
role, a disabled user or a disabled agent stops the next call at once.

- `access.may_use(agent_name: str, user: str) -> bool`: True when the user is enabled,
  has Jarvis access and is not Administrator or Guest; the agent is enabled; and the
  user owns it, or `visibility` is Shared and the user (principal_type User) or one of
  the user's roles (principal_type Role) is in `access`. Principals Administrator,
  Guest and All never count.
- `access.may_edit(agent_name: str, user: str) -> bool`: True for the owner only (an
  enabled person with Jarvis access).
- `access.row_allows(row, user) -> bool`: `may_use` on a row already read (`name`,
  `owner`, `enabled`, `visibility`). `access.reaches(row, user) -> bool` is the same
  without the enabled check, for a caller that then says why a switched off agent
  cannot run (it must still refuse a disabled agent).
- `door.admit(agent_name: str, user: str, *, kind: str, budget: dict | None = None) -> AdmitReceipt`.
  `kind` is one of `chat`, `routine`, `channel`. Order: the site switch
  (`enable_user_agents`, else `frappe.PermissionError`), the plan gate
  `user_agent_scheduler.entitlement_code(user)` (else `frappe.ValidationError` with
  its sentence), `may_use` (else `frappe.PermissionError` "You cannot use this agent.
  Ask its owner to share it with you."), then the person's daily budget (else
  `frappe.ValidationError` "You have used your runs of this agent for today. Try
  again tomorrow."). Only an admitted call counts against the budget. `admit` does
  not check the runtime sync; a caller that needs the agent on the runtime also calls
  `user_agents.refuse_unusable`.
- `door.check(agent_name: str, user: str, *, kind: str, budget: dict | None = None) -> None`:
  the same gates as `admit` without counting, and a refusal when the person's budget
  is already used. For a step that only prepares work (opening an empty chat).
- `AdmitReceipt` (frozen dataclass): `agent` (row name), `agent_id`
  (`agent-u-<10 hex>`), `user` (the person the run acts as), `kind`, `run_slot_token`
  (an opaque random string for this one admission; the caller stores it on its run
  log row to match a run with its admission).
- Budget: `budget = {"max_runs": int}`, default 200 runs per agent PER PERSON per site
  day, so a shared user never uses up the owner's or another person's runs. The
  counter is the Redis key `jarvis:agent_runs:<agent name>:<user>:<yyyymmdd>` (site
  scoped through `frappe.cache.make_key`, listed in `persistent_cache_keys` so the
  5-minute full cache clear keeps it), created with its 2-day TTL and raised in one
  MULTI/EXEC block (`SET key 0 EX ttl NX`, then `INCR`), compared after the
  increment, so two admits at the limit cannot both pass. An admit over the limit
  decrements before it raises, so only admitted calls count. When Redis is down
  `admit` and `check` fail closed with `frappe.ValidationError` "Jarvis cannot check
  your runs right now. Try again in a minute."
  `door.runs_today(agent, user)` reads it. `door.refund(receipt)` gives one run back
  (never below zero, never raises) for work rejected after `admit`.
- What one run is: ONE CHAT TURN (each message sent or retried in a chat bound to the
  agent). `send_message` and `retry_message` first gate with
  `user_agents.refuse_send(conv_doc)` (`door.check`, nothing counted; `send_message`'s
  own plan gate answers first). The run is counted by `refuse_send(conv_doc, count=True)`
  (`admit`) where the turn is really accepted: in `send_message` right before the user
  message commits (a later overload rejection refunds), in `retry_message` after every
  check and just before `_retry_errored` (refunded when it refuses). So a send
  rejected as busy, empty, over a model pin or by a client retry uses no run.
  `run_user_agent_now` admits, then refunds when `start_run` fails. One routine run
  (counted under the run's `run_user`) and one channel message call `admit`. Opening
  an empty chat (`start_user_agent_chat`) calls `check`, not `admit`.
  The prototype schedule sweep (`user_agent_scheduler`) is the owner's own and does not
  pass the door.
- Session keys: every session of a user agent starts `agent:<agent_id>:`
  (`user_agents.SESSION_RE`): web chat `:dashboard:`, and channels such as
  `agent:agent-u-0123456789:telegram:direct:<sender>`. `tool_refusal` applies to all
  of them and allows a tool when the session user may use the agent and the owner
  picked the tool. Keys without the `agent-u-` prefix (normal chat, role profiles,
  marketplace agents `agent:agent-<slug>:`) are not touched.
- Use paths that accept a shared user: `user_agents_api.start_user_agent_chat`,
  `run_user_agent_now` (a shared user passes their own prompt; their run is not
  stamped on the card), `user_agents.refuse_send`, `mint_for_conversation`,
  `tool_refusal`, and `Jarvis Routine` ownership. A chat or run opened by a shared
  user is that user's conversation and session, so every tool call runs as them.

### Accepted risk: a shared agent runs the owner's instructions

A shared agent runs its OWNER's instructions (brief) with the SHARED user's ERP
permissions and memory (owner decision: each person uses their own permissions and
memory). An owner can therefore write instructions that steer what the agent does
with another person's rights. Accepted, with these mitigations, which must hold:

- The shared user's session can call only the tools on the agent's allowlist
  (`tool_refusal`, tested in `TestAgentDoor.test_tool_refusal_allows_shared_user` and
  `test_tool_refusal_applies_to_telegram_key`), and every tool runs as the shared user,
  never the owner (`TestAgentDoor.test_shared_user_chat_runs_as_that_user`).
- Every ERP write still stops at the confirm card for THAT user: the write tools go
  through the same `call_tool` confirmation gate as any chat, and nothing in the
  agents framework skips it (the user's own per-chat auto mode or "confirm all"
  applies, as in any of their chats). Routine writes always pass a gate step (Task 5).
  Not covered by a Task 1 test: the gate is the existing chat path, unchanged here.
- The shared user can read the agent's brief and tool list before and while using
  it: `get_agent` (Task 2) MUST return them, read-only, to anyone who `may_use` the
  agent. Until Task 2 ships, the prototype `get_user_agent` is owner-only.
- No role-based refusal of shares is added: who to share with is the owner's call.

## Value grammars

Both planes check the same grammars: the bench in `jarvis.agents.contract` (used by
`Jarvis User Agent.validate`), the admin in `push_user_agents`.

- `avatar_shape`: one of circle, square, hexagon, star (empty = circle).
- `avatar_color`: empty or `^#[0-9a-fA-F]{6}$`.
- `model_ref` / sync `model`: empty (bench only) or
  `^[a-z0-9][a-z0-9_-]{0,39}/[A-Za-z0-9][A-Za-z0-9._:@-]*(?:/[A-Za-z0-9][A-Za-z0-9._:@-]*)*$`,
  the model part after the provider at most 128 characters. One provider segment, then
  one or more model segments (`openrouter/vendor/name` is valid); no segment is empty or
  `..`. Task 2 adds the check against the models the workspace offers.
- `skills_json` / sync `skills`: at most 20 distinct names, each
  `^[a-z0-9]+(?:-[a-z0-9]+)*$` and at most 64 characters (the skill slug grammar; no
  `/`, `\` or `..`).
- sync `telegram`: exactly `{token, account}`, `token` matches
  `^[0-9]{1,20}:[A-Za-z0-9_-]{20,100}$`, `account` is the entry's own agent id. The token
  never appears in an error.
- `access`: `principal_type` User or Role; never Guest, All or Administrator; a User must
  exist and be enabled when added; a Role must exist; no duplicates. `visibility =
  Shared` is refused while `allow_shell` or `allow_browser` is on.
- `connector_actions`: the connector exists, the action is not empty, no duplicates
  (Task 2 adds the may-give check).
- `telegram_bot_username` is server-kept (a save never changes it); every write to the
  card from inside a tool call is refused, the bot token included.

## Sync payload keys (bench to admin to fleet)

Added per entry of the `user_agents` list:

- `model: str | None` (`provider/model`)
- `skills: list[str]`
- `telegram: {token, account} | None`

A key is sent only when it has a value (like `browser`): a control plane without the
matching change refuses unknown keys. Until Task 2 (model, skills) and Task 6
(telegram) fill them, the bench sends none of them. Fleet capability keys:
`user_agent_model`, `user_agent_telegram`. CONTRACT_VERSION numbers are assigned at
merge time.

## Envelope

Every endpoint below is `@frappe.whitelist(methods=["POST"])` +
`@require_jarvis_user` and returns `{ok: true, data}` or throws. Endpoints that are
not built yet raise `NotImplementedError`.

## DTOs

- `AgentDTO` = prototype `_shape(row)` (`jarvis.chat.user_agents_api._shape`) plus
  `{avatar: {shape, color}, model_ref, visibility, access: [{type, principal}],
  connector_actions: [{connector, action}], skills: [str], memory_enabled, telegram:
  {enabled, bot_username, linked}, is_owner, can_edit, routines_count}`.
- `RoutineDTO` = `{name, agent, title, enabled, version, trigger: {type, cron,
  timezone, skip_holidays, event_doctype, event, event_condition}, steps: [{step_no,
  step, label, params}], last_run: {name, status, finished_at} | null, next_run_at, apps_by_itself (0 or 1, W45)}`.
- `RunDTO` = `{name, routine, status, current_step, trigger, run_user, started_at,
  finished_at, error, steps: [{step_no, step, status, model_used, run_as,
  duration_ms, output_summary}], exceptions: [...], approval_request}`.

Every RunDTO carries `steps`, in lists too (`list_runs`, `list_agent_runs`).

## Endpoints

One module per owning task, so lanes never edit the same file.

`jarvis.agents.api_agents` (Task 2: agents, access, models, connector actions, skills):

| Endpoint | `data` |
|---|---|
| `list_agents()` | `[AgentDTO]`: the agents the caller owns or may use |
| `get_agent(name)` | `AgentDTO` |
| `create_agent(agent_name, avatar_shape, avatar_color)` | `AgentDTO` |
| `update_agent(name, **fields)` | `AgentDTO` (owner only) |
| `delete_agent(name)` | `{name}` (owner only) |
| `set_access(name, visibility, access)` | `AgentDTO`; `access` = `[{type: "User" \| "Role", principal}]` |
| `list_models()` | `[{ref, label, is_default}]`, `ref` = `provider/model` |
| `list_connector_actions_for_pick()` | `[{connector, connector_label, action, action_label}]` |
| `list_skills_for_pick()` | `[{name, title, description}]` |

`jarvis.agents.api_memory` (Task 4):

| Endpoint | `data` |
|---|---|
| `get_my_memory(agent)` | `{agent, content, version, bytes, max_bytes}` |
| `set_my_memory(agent, content, base_version)` | same shape; compare and set on `base_version` |
| `clear_my_memory(agent)` | same shape, `content` empty |

`jarvis.agents.api_routines` (Task 5: routines, runs, steps, copy):

| Endpoint | `data` |
|---|---|
| `list_routines(agent)` | `[RoutineDTO]`: the caller's own routines plus the owner's routine templates when shared |
| `get_routine(name)` | `RoutineDTO` |
| `copy_routine(name)` | `RoutineDTO`: a shared user's own disabled copy |
| `set_routine_enabled(name, enabled)` | `RoutineDTO` (routine owner only) |
| `set_routine_apps_by_itself_off(name)` | `RoutineDTO` (routine owner only; off only, no value, no card) |
| `delete_routine(name)` | `{name}` (routine owner only) |
| `run_routine_now(name)` | `RunDTO` of the queued run |
| `list_runs(routine, limit=20)` | `[RunDTO]`, newest first |
| `list_agent_runs(agent, limit=50)` | `[RunDTO]`: the caller's runs of every routine of one agent, newest first (Runs tab) |
| `get_run(name)` | `RunDTO` |
| `retry_run(name)` | `RunDTO` of the NEW run; only a failed or stopped run; a retry never commits twice (Task 5 owns the dedupe rule) (Retry button) |
| `list_steps()` | the step registry `[{step, label, kind, params_schema}]`; returns `[]` until Task 5 |

`jarvis.agents.api_channels` (Task 6):

| Endpoint | `data` |
|---|---|
| `start_channel_link(agent)` | `{code, expires_at, bot_username}` |
| `unlink_channel(agent)` | `{agent, linked: false}` |

The prototype `jarvis.chat.user_agents_api` endpoints stay and keep working.

Shapes the plan gave are copied as written (the DTOs, `start_channel_link`). The
`data` shapes of `list_models`, `list_connector_actions_for_pick`,
`list_skills_for_pick`, the memory endpoints, `list_steps`, the delete and unlink
endpoints, and `list_agent_runs` / `retry_run` were picked in Task 0 so the UI lane can
mock them; they are frozen the same way.

## Amendments 1 (2026-11-27, after the UI lane; frozen)

These close the gaps the UI lane found. Backend lanes build to them; the UI adapts.

- `update_agent(name, **fields)` accepts exactly: `agent_name`, `instructions`,
  `enabled`, `avatar_shape`, `avatar_color`, `model_ref`, `tools` (list of tool names),
  `connector_actions` (`[{connector, action}]`), `skills` (list of skill names; the
  DocType field is `skills_json`, the API key is `skills`), `memory_enabled`,
  `telegram_enabled`, `telegram_bot_token` (write only, never returned). Any other key
  is refused. Owner only.
- `AgentDTO` also carries `instructions` and `tools` for anyone who may use the agent
  (read only for non-owners: the accepted-risk rule), and `enabled`.
- New endpoint `jarvis.agents.api_agents.get_agent_limits()` ->
  `{feature_enabled, can_create, owned, max_per_owner}`. The UI disables "+" when
  `can_create` is false.
- New endpoint `jarvis.agents.api_agents.search_share_targets(txt, limit=10)` ->
  `[{type: "User" | "Role", principal, label}]`: enabled users with Jarvis access and
  roles, never Guest, All or Administrator. Any agent owner may call it. The UI uses
  it for the share dialog instead of `search_users` / `search_link`.
- `RoutineDTO` also carries `routine_owner`, `is_owner` (the caller owns this routine)
  and `is_template` (the agent owner's routine shown to a shared user: no Switch, only
  "Copy to my routines", which calls `copy_routine`).
- `RunDTO` also carries `routine_title`; each step also carries `label`, `error`
  (plain one-line copy or null) and `input_summary`.
- `list_agent_runs` and `list_runs` return ONLY the caller's own runs, for every role.
  A System Manager does not see another person's runs (privacy rule from "Row
  access"); administrators troubleshoot through the Error Log entry linked from a
  failed step.
- Retry shows on `failed` runs only in the UI; the endpoint also accepts `stopped`.
- The budget sentence is "You have used your runs of this agent for today. Try again
  tomorrow." (per person per agent per day).

## Amendments 3 (Task 6, Telegram identity link)

Additive only; nothing above changes.

- Plugin endpoints (signed exactly like `call_tool` through `_plugin_auth.validate_plugin_request`,
  whitelisted `allow_guest` only so the signature is the authentication, like `vouch_session`):
  - `jarvis.api.channel_session(channel, account, sender_id, session_key=None)` returns
    `{linked: true}` after writing the `Jarvis Chat Session` row for the signed session key, or
    `{linked: false, hint}` with no row. The session key is the signed `X-Jarvis-Session` header;
    it must equal `agent:<account>:telegram:direct:<sender_id>`, and a body `session_key` that
    differs is refused. Every linked message passes `door.admit(agent, user, kind="channel")`.
  - `jarvis.api.channel_link_claim(code, channel, account, sender_id)` returns `{ok, message}`;
    `message` is shown to the sender. The signed key must be the sender's own key.
- Module `jarvis.agents.channels` holds the rules: `send(user: str, agent: str, text: str) -> bool`
  (outbound Bot API `sendMessage` to the person's linked sender; never raises; no error text of
  the call is logged), `linked_user`, `link_refusal`, `is_linked(agent_id, user)` (for
  `AgentDTO.telegram.linked`), `validate_card`, `telegram_payload`.
- `tool_refusal` also refuses a Telegram key whose sender is not linked to the session user now.
- Link rules: one active link per (channel, account, sender_id) and one per (user, account); a
  relink to another person rewrites the link and drops the key's session row.
- Card: a new `telegram_bot_token` must match the sync token grammar and may serve one agent
  only; Telegram on needs a token. `telegram_enabled` and `telegram_bot_token` are sync fields
  (a change sets the card Pending). `telegram_bot_username` is filled from the Bot API `getMe`
  on the first `start_channel_link` and cleared when the token changes.
- Redis: `jarvis:chlink:<channel>:<account>:<sender>` (sender to user, 300 s, may be cleared) and
  `jarvis:chlink_tries:<channel>:<account>:<sender>` (5 tries per hour, in
  `persistent_cache_keys`).
- doc_events: `User.on_update` (disabled user) and `Jarvis User Agent.on_update` / `on_trash`
  drop session rows and cached lookups; access is still checked on every call without them.
- Sync and admin: `telegram` is sent only for an enabled agent with Telegram on and a valid
  token. The admin refuses a push with `telegram` unless the fleet reports the capability key
  `user_agent_telegram` (code `user_agent_telegram_unsupported`, 409). Fleet code
  `telegram_policy_unreadable` (502) is on the admin allowlist.
- Fleet render (only while an agent has a bot): `channels.telegram.accounts.<agent_id>`
  `{enabled, tokenFile, dmPolicy: "open", allowFrom: ["*"], groupPolicy: "disabled"}`, a binding
  `{agentId, match: {channel: "telegram", accountId: <agent_id>}}`, `session.dmScope =
  "per-channel-peer"`, `commands.ownerAllowFrom = ["telegram:0"]` (no command owner) and
  `commands.allowFrom.telegram = []` (no Telegram commands). The first and the last bot restart
  the runtime; other bot changes hot reload.

## Amendments 4 (Tasks 2 and 4, 2026-11-27)

Behaviour the Task 2 and Task 4 builds fixed. Nothing above is renamed or removed.

Card and API (`jarvis.agents.api_agents`, DTO built in `jarvis.agents.card`):

- `list_models` calls the workspace pool (`llm_task_client.pool_model_refs`), primary first
  (`is_default`), `label` is `<model> (<provider>)`. Pool unreadable: `[]`. `update_agent`
  refuses a non-blank `model_ref` that is not in that list (and refuses it while the pool is
  unreadable). The pool is asked only when `model_ref` changed.
- `list_skills_for_pick` returns `{name, title, description}` (`title` = the slug); it lists
  the enabled site skills the caller may read, admin-held ones left out. The plan said
  `use_when`: the contract field `description` is the one built.
- `skills` must name site skills the owner may read (checked when `skills_json` changes).
- A connector action the owner gives must be on a connector the owner can read, with the
  action switched on. Checked for new rows only, so a later change on the connector does not
  block an unrelated edit; the broker still refuses a switched-off action.
- A `connector_actions` row names the connector by its document name (Link). The broker
  compares the row `_resolve_row` chose, so a person's own connector of the same key does not
  widen the list. An owner with a Personal connector of the same key as a Shared one picked
  for the agent is refused at call time (the Personal row wins the resolve).
- `update_agent` drops the transport key `cmd`; any other key outside the Amendments 1 list is
  refused with a plain sentence. `allow_shell` and `allow_browser` stay on the prototype
  endpoints; the card invariant (never both Shared and shell or browser) is enforced on save,
  so it holds for both directions on every endpoint.
- A person who only uses an agent gets `instructions` and `tools` read only, plus `access: []`,
  `schedule.prompt: ""`, an empty `last_run` and no sync error text (keys kept, values emptied).
  `routines_count` and `telegram.linked` are the caller's own.
- `list_agents`, `get_agent`, `create_agent`, `update_agent`, `delete_agent`, `set_access`,
  `list_models` and the pick lists refuse while `enable_user_agents` is off (`list_agents`
  answers `[]`, `get_agent_limits` answers `feature_enabled: false`).
- `search_share_targets` needs the caller to own at least one agent (PermissionError
  otherwise); half the room goes to people, half to roles.
- Enabling an agent that has no tool, no shell and no memory is refused: the runtime refuses
  such an entry for the whole push.

Tool allowlist and sync:

- `memory_enabled` adds `recall` and `remember` to the runtime allowlist and to
  `tool_refusal` (`user_agents.effective_tools`), never to `tools_json` (they stay unpickable).
  The picks are cut to 62 when memory is on, so the 64 cap holds.
- `model_ref`, `skills_json` and `memory_enabled` are sync fields. `model` and `skills` go in
  the entry only when they have a value. Fleet capability key `user_agent_model` (gates both
  `model` and `skills`); `CONTRACT_VERSION` numbers were not changed. Admin refuses a push
  with `model` or `skills` to a host that does not report the key
  (`user_agents_unsupported_fleet`).
- Fleet keeps `model` and `skills` in the container-writable `agent.json` sidecar and checks
  both again on every read (a bad value is dropped). Rendered entry: `model: {primary}` and
  `skills: [...]`; absent keys render byte for byte as before.

Connector calls for an agent (`connectors/broker._gate`, so `call` and `precheck`):

- Every call made for a user agent is checked: a web or channel session (key parsed with
  `user_agents.SESSION_RE`) or a routine run. An action not on the agent's list answers
  `{ok: False, error: {code: "action_not_on_agent"}}`. A malformed key, a deleted agent and an
  agent with no connector actions fail closed. Other sessions are unchanged.
- Routine seam for lane B: the runner sets `frappe.flags.in_agent_routine = True` (already in
  the plan) AND `frappe.flags.agent_routine_agent = <Jarvis User Agent name>` around every
  step. With the first flag and no agent name the broker refuses (fail closed).
  `user_agents.agent_context()` is the one reader of both seams.

Memory (`jarvis.agents.memory`, `api_memory`, `tools/_agent_memory`):

- `memory.read(agent, user) -> {content, version}`, `memory.write(agent, user, content,
  base_version) -> {version}`, `memory.clear`, `memory.delete_for_agent`. `version` is the
  16-hex hash of the text (the `remember` rule); the empty memory is `memory.EMPTY_VERSION`.
  A stale base raises `MemoryConflict`; no base passes only while the stored text is empty;
  with no row the text is inserted. Cap 8192 bytes (`MemoryTooLarge`).
- `set_my_memory` throws (a plain sentence, ValidationError) on a stale base, no base while text
  is stored, or text over the cap; it also throws while the agent has `memory_enabled` off.
  `get_my_memory` and `clear_my_memory` work with memory off. A person who lost access can
  still clear a row they already have; every other call needs `may_use`. No user argument
  exists: the person is always the session user, so an owner cannot read a shared user's row.
- In an agent session (web or channel) `recall` and `remember` use that row and never fall back
  to `Jarvis User Memory`. Memory off, an unknown agent, a person who lost access, a routine
  run, and a scheduled run of an agent (`agent_initiated` with `user_agent`) are refused.
  `recall` is also refused in a routine run. `remember` keeps its conflict reply (`saved:
  false, conflict: true, content, version`).
- Deleting an agent deletes everyone's memory row of it.
- The plugin needs no source change: session-start injection already calls `recall` with the
  session key, which now answers with that person's memory of that agent.

## Amendments 5 (Task 3, triggers)

`jarvis.agents.triggers`. Routines fire only when `enabled = 1`, as `routine_owner`.
Both triggers call `jarvis.agents.runner.start(routine, *, trigger, run_user, context)`
with `context["dedupe_key"]` set; the runner uses it as the run's `dedupe_key`.

- Schedule: `next_run(cron, tz, after, holiday_list=None, skip_holidays=False)`; naive
  datetimes in the site time zone, cron on the wall clock of `tz` (empty = site time
  zone). `run_due_routines` (every 5 minutes, at most 25 routines per tick) moves
  `next_run_at` first, then starts. Dedupe key `<routine>:<yyyymmddHHMM of the slot>`;
  context also has `slot`. A missed slot runs once, then the schedule continues from now.
  `next_run_at` is set server side when a routine is saved enabled or its schedule changes
  (cleared when off). An unknown `timezone` is refused on save.
- Document event: hook `on_doc_event` on `after_insert`, `on_update`, `on_submit`; the
  routine's `event` must equal the method. Skipped during install, patch, migrate and
  import, and while `frappe.flags.in_agent_routine` is set. Dedupe key
  `<routine>:<doctype>:<name>:<method>:<doc.modified>`; context also has `doctype`,
  `docname`, `event`. The owner must pass `frappe.has_permission(doctype, "read", doc)`.
- `event_condition` grammar: a JSON object, one entry per field name (a plain identifier,
  no dots, no child tables). All entries must match (AND). An entry is either a bare
  value (same as `=`) or an object of tests, all of which must hold:
  `{"=": v}`, `{"!=": v}`, `{"in": [..]}`, `{"not in": [..]}`, `{">": v}`, `{">=": v}`,
  `{"<": v}`, `{"<=": v}`, `{"changed": true|false}`. Values compare as numbers for
  number fields, as dates for date fields, else as text; `>`, `<` on an empty field is
  false; an empty field equals null or "". `changed` uses `doc.has_value_changed`
  (true on insert). An empty condition always matches. Anything else (unknown operator,
  `in` without a list, an empty test object, a dotted name, bad JSON) does not fire the
  routine and goes to the Error Log (fail closed).
- Readable fields only: a condition may name only a field the `routine_owner` can read on
  `event_doctype`, or the routine firing would leak its value. The field must exist in the
  DocType meta (or be one of `name`, `owner`, `modified_by`, `creation`, `modified`,
  `docstatus`), must not be Password, hidden, a layout or table field, or start with `_`,
  and its permlevel must be in `meta.get_permlevel_access("read", user=owner)`. Checked at
  fire time (a bad field is a `ConditionError`: no fire, recorded) and on save of an enabled
  routine by `triggers.validate_condition(doctype, condition, owner)`, which also requires
  that the owner has read permission on `event_doctype` and raises `frappe.ValidationError`.

## Amendments 2 (Task 5, routines; additive)

Nothing above is renamed or removed. Task 5 adds:

- `Jarvis Routine Run Step` adds `label` (Data, the routine step's label at run time),
  `error_code` (Data), `error_message` (Small Text, one plain line, the RunDTO step
  `error`) and `error_log` (Link Error Log, the traceback; System Manager reads it in
  Desk). A step error never stores a traceback in the row.
- `Jarvis Routine Run.state_json` reserves keys that start with `__`: `__steps__` (the
  routine's steps copied at start, so an edit never changes a running or approved run),
  `__committed__` (keys `<step_no>:<item>` of written items), `__approved_by__`,
  `__origin__` (the first run of a retry chain), `__limits__`. `context` holds what the
  trigger passed, without `dedupe_key`. Output names match `^[a-z][a-z0-9_]{0,39}$`.
- Runner: `jarvis.agents.runner.start(routine, *, trigger, run_user, context=None) -> str`,
  `execute(run)`, `resume(run, decided_by=None)`, `retry(run, by) -> str`,
  `reap_stuck_runs()` (scheduler, every 10 minutes), `decide_gate(request, decision,
  approve) -> dict`. `start` returns the existing run for a known
  `context["dedupe_key"]` (checked before `door.admit`, so a duplicate uses no budget);
  a race on the unique index rolls back and calls `door.refund(receipt)` when the door
  has it. A retry's `dedupe_key` is `retry:<old run>`, so a second retry of the same run
  returns the first retry. Manual runs have a NULL key.
- `approvals_api.decide` hands a request with `routine_run` set to `runner.decide_gate`
  before any chat path. Only the request named by `Run.approval_request` counts, only the
  routine owner (who is the run person) decides, and only while the run is
  `waiting_approval`. Approve sets the run `queued` and enqueues `resume`; reject stops
  the run. The gate request is created with no conversation, owner = run person, and a
  read share to that person (the generic permission hook needs it). A run whose request
  is dismissed is stopped by the reaper.
- Save rules (`step_registry.check_steps`, run again at start and retry; every execute
  and resume re-checks the tools with `refused_tool` and the run person with `may_use`):
  write and notify steps come after a `gate.approval`; a write step reads the output the
  gate showed (`values_from` / `input_from` = the gate's `input_from`), lists the fields
  it writes, and every written field (`fields`, `name_from`, `to_from`, `subject_from`,
  `body_from`) is in the gate's `show`. `check.rule` takes `required_fields`,
  `no_price_promises` and `max_length:<n>`; `names_and_numbers_from_input` is a
  `think.json` validator only.
- Step params beyond the plan: `erp.list` `order_by`; `erp.get` `name` or `name_from`
  (`out.key`), `fields`; `erp.create_draft` `fields`, `defaults`; `erp.update`
  `fields`; `erp.send_email` `input_from`, `doctype` and `name_from` (the tool needs the
  record the mail is about); `notify.owner` `input_from` (`{count}` and
  `{title}` in `template`); `check.rule` `fields`.
- Statuses: a used-up `max_model_calls` ends the run `stopped`; a rejected gate ends it
  `stopped`; a step error, lost access or a missing tool ends it `failed`.
- While a step runs, the runner sets `frappe.flags.in_agent_routine = True` and
  `frappe.flags.agent_routine_agent = <Jarvis User Agent row name>` and puts both back
  in a `finally` (lane A's `user_agents.agent_context` reads them).
- `delete_routine` on a routine that has runs: Frappe refused (`LinkExistsError`). Fixed
  in Amendments 6.

## Amendments 6 (runner loose ends)

Nothing above is renamed or removed.

- `routine_store.delete_routine` deletes the owner's runs of the routine, their run steps
  and their gate approval requests (with the shares) in the same transaction, then the
  routine. It refuses with "This routine has a run in progress. Wait for it to finish or
  stop it first." while a run of it is queued, running or waiting_approval.
  `routine_store.run_in_progress(routines)` is the yes/no.
- `api_agents.delete_agent` deletes the caller's own routines of the agent through
  `routine_store.delete_routine` first. It changes nothing and refuses with "Other people
  still have routines on this agent. Unshare it first." when another person has a routine on
  it, or with the in-progress sentence above when a run is in progress.
- `Jarvis Approval Request`: `Routine` is a server-only source and `routine_run` a
  server-only field, like Intake. Only server code that sets `flags.jarvis_server_write`
  (the gate step) can create such a request or set the field; a client insert or save is
  refused. `decide_gate` keeps its own checks.
- A request with `source = Routine` is visible and actionable to exactly one person: the
  `run_user` of its `routine_run`. No role passes, System Manager and Administrator
  included. This holds on `get_approval` (`can_act` is 1 only for that person; a DocShare
  never opens it), `list_approvals`, `list_approvals_page` and the pending counts (one
  shared visibility predicate), and `_may_act_on(conversation, doc)`. Every other approval
  path is unchanged.
- `dismiss_approval` of a routine request: the run person only; it calls
  `runner.stop`, so the run stops at once. `restore_approval` of a routine request is
  refused ("This run was stopped, so the request cannot be restored.").
- New `jarvis.agents.api_routines.stop_run(name)` -> RunDTO. The run person only
  (PermissionError otherwise); a queued, running or waiting_approval run becomes `stopped`
  ("You stopped this run."), a pending gate request is dismissed, waiting steps become
  skipped, and no later step runs (`_drive` and `resume` check the status; a stopped run is
  never finished as completed). A finished run raises "This run is already over." Backed by
  `runner.stop(run, by)`.
- `RunDTO` gains `approval`: null, or for a run in `waiting_approval`
  `{name, status, can_act, items}`. `items` is read from the gate request's stored table of
  shown fields, one `{field: shown text}` per row, at most 50. `can_act` is 1 (the run
  person is the routine owner).

## Amendments 7 (runner security fixes)

Nothing above is renamed or removed. Model: every read step runs as `run_user`; a write
happens only after the gate is approved by the routine owner and runs as that approver;
what the approver saw is exactly what is written; a bad or injected model output is never
written; nothing commits twice.

The gate's write plan (`jarvis.agents.steps.plan`):

- At the gate, for every item and every write step after it (up to the next gate), the exact
  tool arguments are built once from the item's shown values plus the step's fixed params
  (`doctype`, `defaults`). Write fields are always a subset of `show` (save rule, Amendments
  2), so the arguments come only from what the card shows.
- Caps, checked before the gate: an email subject (`subject_from`) at most `SUBJECT_MAX = 200`
  characters; an email body (`body_from`) or a written field whose DocType field is long text
  (Small Text, Text, Long Text, Text Editor, Markdown Editor, HTML Editor) at most
  `BODY_MAX = 5000`; every other shown value at most `FIELD_MAX = 500` (a non-text shown value
  is measured as JSON). A written value is text, a number, a yes/no or empty; a recipient may
  also be a list. A field capped by two write steps gets the smaller cap.
- Shown exactly: a shown value with `<`, `>` or a line starting with three backticks goes to
  the exceptions ("... which the approval card cannot show exactly."). Frappe's HTML filter
  rewrites `<` and `>` in `context_md` on insert, and the SPA Markdown reads a backtick line
  as the end of a code block, so either would make the card differ from what is written.
- Recipients: one address or a list of at most `MAX_RECIPIENTS = 10`; each is a plain address
  (no comma, semicolon, line break, space, quote or display name) and must equal
  `frappe.utils.validate_email_address(value)`.
- Provenance: a recipient must be an address found in the fetched record(s) THAT item came
  from; a write target (`erp.update` `name_from`, the record an email is about) and every
  Link or Dynamic Link value an item writes (`erp.create_draft`, `erp.update`) must be the
  `name` or a Link field value of those records. Fixed params (`doctype`, `defaults`) are the
  owner's and pass. Trigger `context` values carry no provenance.
- Lineage, in run state `__sources__` (`{ref: [[[fetched ref, index], ...] per item]}`): an
  item of an `erp.list` / `erp.get` output is its own source; a `for_each` think answer keeps
  its unit's sources; `check.rule` keeps the sources of the items it passes; a whole-input
  think answer, and each record of a list of records in it, takes the sources of the input
  item it shares the most values with (`checks.best_match_index`), none when it shares none.
- An item that fails a cap, the address rule or the provenance rule goes to the run's
  exceptions with one plain sentence and is not offered. With nothing left, no request is made
  and the write steps write nothing.
- The snapshot is stored in run state `__gate__` keyed by the gate's `step_no`:
  `{run, request, items: [{shown: {field: value}, writes: {step_no: {tool, args}}}], will,
  digest}`. `digest` is sha256 over the request name, the run, the items and the sha256 of the
  request's `context_md`.
- The card (`context_md`) states what approving does, one line per write step (`will`):
  "Will send N emails about <DocType> records.", "Will create N <DocType> drafts with these
  fixed values: k = v, ...." (or "Will create N <DocType> drafts."), "Will update N
  <DocType> records: <fields>." Then every item's shown values in full, each in a
  three-backtick `text` block (the SPA renders a block's content as escaped literal text), so
  Markdown in a value is shown as text. Labels (the title, field names, the DocType) show `<`
  and `>` as single angle quotes; labels are never written. A copier's own gate shows the
  copied defaults the same way.
- Write steps (`erp.create_draft`, `erp.update`, `erp.send_email`) never read items: they
  replay the snapshot of the gate before them after checking that the request is Approved,
  names this snapshot's run, was decided by the run's approver, and the digest still holds
  (`plan.approved`). Otherwise the step fails ("This step needs an approval first." or "What
  was approved does not match what this step would write, so nothing was written."). A run
  approved before this change has no snapshot and fails closed. Committed keys are
  `<step_no>:<snapshot index>`.
- `RunDTO.approval` (supersedes the Amendments 6 table parse): `{name, status, can_act, items,
  will}`; `items` = `[{<field>: <full value>, ...}]`, the snapshot's `shown` values (the same
  data the write steps use), at most 50; `will` = the plain-words lines above.

Save rules (`step_registry.check_steps`; it runs when a routine is saved with changed steps or
agent or is switched on, and at start and retry; every execute and resume re-checks only the
tools with `refused_tool` and the run person with `may_use`):

- `erp.list` and `erp.get` need an explicit `fields` list; an entry containing `*` is refused.
- A think step whose output reaches a write step, directly or through `check.rule`, must carry
  the `names_and_numbers_from_input` validator.
- `erp.create_draft` / `erp.update` `fields` and `defaults` keys may not be system fields
  (`name`, `owner`, `docstatus`, `creation`, `modified`, `modified_by`, `idx`, `doctype`,
  anything starting `parent` or `_`; `naming_series` is allowed; the write steps also drop
  them at run time for a run started before this rule). A default is text, a number, a yes/no
  or empty, text at most 500 characters and without `<` or `>`.
- Step numbers are unique (`step_no`, or the row's place when empty).

The validator `names_and_numbers_from_input` also refuses, under a key the input item lacks,
any email-like value (an address anywhere in the record, or a key with `email`, `mail_to`,
`to`, `cc`, `bcc`, `recipient(s)`) or name-like value (`name`, `*_name`, `*_id`) that is not
a text of the matched input item.

Runner:

- Caps: a step output kept in state at most `MAX_OUTPUT_BYTES = 256 KB` serialized, else the
  step fails "This step returned too much data. Narrow the filters or the fields."; the same
  cap on a whole-input think step's input (refused before any model call).
- `Jarvis Routine Run` adds `job_token` (Data, hidden) and `heartbeat_at` (Datetime). A job
  sets a fresh `job_token` and `heartbeat_at` when it claims the run; `heartbeat_at` moves at
  every model call, after every committed item and after every step. Before every write,
  `StepContext.hold_run` locks the run row (`for_update`) and requires `running` and this
  job's token, so a reaped, stopped or re-claimed run never commits (the step records
  `run_ended` and leaves the run's status as the reaper or the person set it).
- `reap_stuck_runs` fails a `running` run only when `heartbeat_at` (or `modified` on a row
  without one) is older than 30 minutes, re-read under the row lock; `waiting_approval` is
  never reaped as stuck. A run `queued` or `waiting_approval` untouched for `EXPIRE_DAYS = 7`
  stops ("Nobody acted on this run for 7 days, so it stopped.") and its pending request is
  dismissed.
- `retry` carries `model_calls` over (a run stopped for its model budget cannot retry into a
  fresh one), the gate snapshots of gates before the failed step, and the lineage of the kept
  outputs.
- `start` and `retry` allow at most `MAX_STARTS_PER_HOUR = 30` starts per routine per clock
  hour (Redis `jarvis:agent_routine_starts:<routine>:<yyyymmddHH>`, `SET NX EX 3600` then
  `INCR`, persistent across the cache clear, fails closed), counted before `door.admit`. A
  `document_event` start while a run of the routine is `queued` or `running` raises
  `frappe.ValidationError` (triggers swallow it). Any failure after `door.admit` (the insert,
  the enqueue) refunds exactly once inside `runner._insert_run`, so `triggers._start` needs no
  refund of its own.
- `start` (missing or not your routine) and `retry` (missing or not your run) raise
  `frappe.PermissionError` with one sentence each: "Routine not found." / "Run not found.".
- After every committed write the record (and a sent email's Communication) gets the Redis key
  `jarvis:agent_routine_touch:<doctype>:<name>` for `TOUCH_TTL_SEC = 120` (persistent);
  `triggers.on_doc_event` starts nothing for a record that carries it.
- Notification Log subject and content are `frappe.utils.escape_html`d (routine titles and
  `notify.owner` templates are text).

Triggers: `triggers.event_doctype_denied(doctype)` refuses every DocType of module Jarvis and
Notification Log, Email Queue, Error Log, Version, Comment, Communication, Activity Log,
Access Log, Scheduled Job Log, Route History and DocShare (File is allowed), in
`validate_condition` (save of an enabled routine) and at fire time.

Run row guard: `status`, `state_json`, `approval_request`, `model_calls`, `current_step` are
read only in the DocType. `Jarvis Routine Run.validate` refuses any insert, and any save that
changes `routine`, `run_user`, `status`, `state_json`, `approval_request`, `model_calls`,
`current_step`, `dedupe_key`, `job_token` or `heartbeat_at`, unless server code set
`doc.flags.from_runner` (the runner's insert; its updates use `frappe.db`). A System Manager
editing their own run from Desk or a generic tool is refused (`frappe.PermissionError`).

## Amendments 8 (set-aside rules)

Nothing above is renamed or removed. An item that cannot be written is set aside early, with
a plain reason, and the run goes on.

- Before the first model call of a `think.json` step with `for_each` whose output reaches a
  gate and a write step (directly or through `check.rule`), each fetched record is checked
  for the fields the later write needs: `to_from` of `erp.send_email` and `name_from` of
  `erp.update` (only a key the record has; null, empty text, an empty list or object is
  empty). An item with an empty field goes to the run's exceptions and costs no model call:
  `{step_no, item, input, errors: ["Sales Invoice ACC-SINV-2026-00005 has no contact email.
  Add one to the sales invoice, then run again."]}` (DocType, record name and the field's label
  from meta; "Item N" when the record has no name).
- A null field is never sent to the model: the item's input leaves out keys whose value is
  null (nested too).
- A think step failure for one item (route error, timeout, refused or unreadable call) sets
  that item aside ("The model did not answer for <DocType> <name>. Try the run again later.")
  and the next item runs. When every item of the step failed this way, the run fails with "The
  model did not answer for any of the N items. Try the run again later." (a specific message
  such as "needs a newer agent server" is kept). An item with an invalid answer after the one
  retry goes to the exceptions as before. A used-up `max_model_calls` still ends the run
  `stopped`.
- When the gate has nothing to offer (no item left, or nothing fetched) no request is made, the
  run ends `completed`, `Run.error` holds the plain line "Nothing to approve. N items were set
  aside." ("Nothing to approve." with none set aside, "1 item was" for one) and the owner gets
  a notice "Routine <title> finished" with the same line. `RunDTO.exceptions` already carries
  every set-aside item, so the run view shows them.

## Amendments 10 (Telegram review fixes)

Additive; fixes from the security review of the Telegram link.

- Plugin `before_agent_run` treats a run as a Telegram run when the provider is `telegram`, OR
  the session key has the Telegram shape, OR it is any user agent channel key (not `:dashboard:`).
  A run with no provider (agent to agent send, heartbeat, cron, internal run) now needs a
  matching `senderId` and `accountId` and a live link, or it is blocked (fail closed).
- Plugin hook registration order: `before_tool_call`, `before_agent_run`, then `before_dispatch`
  inside a try/catch (one warning line). A runtime that rejects `before_dispatch` keeps the two
  security hooks; `before_agent_run` alone enforces the link, so `capabilities.json`
  (`telegram_sender_guard`) stays a static file. Only the `/link` command and the plain reply
  are lost on such a build.
- `link_refusal` (the per tool call check) reads the `Jarvis Channel Link` row fresh (status
  `active`, same user) and the agent's `telegram_enabled`; it never trusts the 300 s cache.
- `Jarvis Channel Link` `on_update` and `on_trash` drop the session rows and the cached lookup
  of the row's sender (and of its sender before an edit). A Desk status change to `revoked`
  or a delete cuts the sender off at once.
- Strict key shape in `tool_refusal`: an `agent:agent-u-` key is valid only as
  `agent:<id>:dashboard:<non-space text>` or the full Telegram direct key
  `agent:<id>:telegram:direct:<sender>`; anything else is refused as invalid. A key that is not
  already lower case is refused before any session row lookup (the lookup is case-insensitive).
  `agent_context` answers no agent for a non-canonical key. Every id and key regex uses
  `fullmatch` (a trailing newline never passes).
- Code tries: the per-sender counter (5 per hour) is set with its TTL in one MULTI/EXEC block
  (`SET key 0 EX ttl NX`, `INCR`), as in `door.py`. New per-bot counter
  `jarvis:chlink_tries:<channel>:<account>` (same persistent prefix) counts failed claims
  ("not valid" answers): at 50 per hour every claim on that bot gets "Too many tries" for the
  rest of the hour. Good claims are not counted.
- The refusal text of `door.admit` shown to a Telegram sender has HTML stripped and is cut to
  200 characters.
- Scheduler: `jarvis.agents.channels.purge_link_codes` (daily) deletes `Jarvis Channel Link
  Code` rows used or expired more than one day ago.

## Amendments 9 (builder card and caps)

Nothing above is renamed or removed. The person sees exactly what a builder save writes, and
what is written is exactly what was shown.

- One final form per call. `builder.precheck(tool, args)` runs every save check and returns
  the call in its final form: text cleaned, `tools` / `skills` / `connector_actions` parsed
  (a JSON string too) and de-duplicated as the controller stores them, a new agent with every
  setting named (`instructions` = the default brief when none is given, `enabled` explicit),
  an update with only the keys it changes, a routine with its concrete `steps`, `trigger` and
  `title` (no `template` or `answers` left). The gate replaces the call with this form before
  the card is built; the form is what is sealed (the pending-action seal binds the call and a
  hash of the card) and what Confirm runs. The save re-runs every check on it; the form is a
  fixed point, so the write equals the card. No card means no park: a save whose card cannot
  be built is refused, never shown as the one-line summary.
- A new agent is still switched on unless `enabled=false` (a routine needs an agent that is
  on); the card always says On or Off.
- `save_agent` card: `{kind: "agent", action: "create" | "update", agent, name,
  current_name, shared_with, enabled, model, model_changed, memory, tools: {changed, count,
  read, write}, connector_actions: {changed, count, items: [{connector, label, action}]},
  skills: {changed, count, items}, instructions: {changed, text}}`. `name` is the name after
  the save, `current_name` the stored name of the agent an update changes, `shared_with` the
  number of people and roles a Shared target lists. `model` is `"Workspace default"` when
  none is set. `write` lists every tool that is not a plain read (`collaboration_tools`
  read and in neither `api._WRITE_TOOLS` nor `api._GATED_WRITES`); unknown tools count as
  writes. On an update a list that does not change carries only its count; `instructions`
  carries the full text (up to 12000 characters, never clipped) only when it changes.
- `save_routine` card: `{kind: "routine", title, agent, agent_name, agent_owner, trigger:
  {type, text, cron, timezone, next_run, doctype, event, condition}, steps, will, max_items,
  max_model_calls, enabled: false}`. `agent_owner` is the agent owner's full name when it is
  not the caller. `next_run` is the first run if the routine were switched on now, on its own
  clock. `steps` is one plain line per step in order. `will` is one line per write step,
  worded by `steps.plan.will_line` without a count ("Will send emails about Quotation
  records.").
- Labels the model writes (`agent_name`, `title`, step `label`): control and format
  characters removed (line breaks, bidi and zero-width marks), spaces collapsed, capped at
  140 characters; text with `<` or `>` is refused ("The title cannot contain angle brackets. Remove
  them and try again."). A non-text `agent`, `agent_name`, `title`, step `out` or `label`, or
  trigger `type`, `cron`, `timezone`, `holiday_list`, `event_doctype`, `event` is a plain
  refusal.
- Template answers: a number question takes a whole number within its `min` / `max`
  (`low_stock_alert.threshold`: 0 to 1,000,000); a yes/no, a fraction, an endless or huge
  number is refused with one sentence.
- A routine on an agent that is missing or not shared with the caller reads the same: "This
  agent was not found, or it is not shared with you."
- At most `routine_store.MAX_PER_AGENT = 20` routines per owner per agent, checked on every
  insert in `routine_store.save_routine` (the page's copy and the builder) and before a
  builder card is parked: "This agent already has 20 of your routines. Delete one first."

## Amendments 11 (card, memory and trigger review fixes)

Nothing above is renamed or removed. These change behaviour only where they say so.

Triggers (`jarvis.agents.triggers`, `runner.start`, the Routine controller):

- A routine that is off does not start from a trigger. `runner.start` reads `enabled` fresh
  and refuses (`PermissionError`, "This routine is switched off.") for the `schedule` and
  `document_event` triggers; "Run now" and a dry run on an off routine stay open to its owner. The document-event path also
  reads the row (enabled, type, doctype, event, condition, owner) with one `get_value` before
  it starts anything, so a stale cache cannot start a routine.
- The cached trigger map is `{doctype: [(routine name, owner, event)]}`: no condition text.
  The condition is read from the routine's row only when doctype and event match.
- Limits, checked on save (Routine controller, `triggers.parse_condition`) and again at fire
  time: `event_condition` at most 4096 bytes, `in` / `not in` lists at most 100 values, at most
  3 container levels (field, tests, list), plain JSON (a `RecursionError` on parse is a plain
  refusal). At most 20 ENABLED document-event routines per owner; switching on the 21st is
  refused. The count starts when a routine starts to count (new, switched on, or retyped), so a
  routine already on stays saveable.
- Operand types are checked per field type, on save and at fire time: number fields take a
  number (or numeric text), Check fields take true / false / 0 / 1, date fields take parseable
  date text, other fields take text or a number. A list, dict or bool in the wrong place is a
  `ConditionError` (no fire). `null` is allowed only for `=` and `!=`. `changed` needs a bool.
- The dedupe key of a document event is `<routine>:<sha256 hex>` of doctype, name, method and
  `modified` joined by NUL, so a long record name cannot overflow the 140 character column. The
  schedule key keeps its readable form.
- A refused or skipped start never reaches the person saving the document. `on_doc_event` and
  `run_due_routines` cut `frappe.message_log` back to its length on entry. The Error Log gets
  at most one row per routine and title per hour (Redis TTL key). The routine OWNER gets one
  Notification Log per routine per day: "Your routine <title> did not start: <reason>."
- The deny list adds Prepared Report, Integration Request, Webhook Request Log, Energy Point
  Log, View Log, Deleted Document, Submission Queue, Email Flag Queue, Unhandled Email, RQ Job,
  Error Snapshot, Data Import Log, Notification Settings, Session Default, and every DocType
  with `istable` or `issingle`.

Card, sync and sharing:

- Capabilities: the site cannot ask a host what it supports before a push, so the sync reads
  the typed 409. `user_agents_unsupported_fleet` (keys `model`, `skills`) and
  `user_agent_telegram_unsupported` (key `telegram`) do not fail the push any more: every
  agent that carries the refused key is sent again without it, the rest go through in the same
  push. Each such agent is marked Failed with the sentence for the code (it runs with the
  workspace defaults, or with no bot), and its row is Synced again on the next push that the
  host accepts. At most 6 attempts per run.
- `model_ref` is checked against the pool at payload time. A model the pool no longer offers
  is left out of the entry and the row is Synced with `sync_error = model_not_offered` and a
  plain message. An unreadable pool drops nothing.
- Deleting an agent also deletes the routines of people who can no longer use it (unshared,
  disabled, deleted), through `routine_store.delete_routine` in system context. Routines of
  people who still have access block with the existing sentence; a run in progress blocks.
- Unsharing switches the enabled routines of the person who lost the agent off at once and
  sends one notice per routine (`jarvis.agents.lifecycle.on_agent_update`, a `Jarvis User
  Agent` `on_update` hook).
- `list_agents` judges the person once and takes the shared candidates from one query.
- `list_models` needs the caller to own an agent or be allowed to create one (under the owner
  cap). `search_share_targets` answers `[]` for fewer than 2 characters and allows 30 searches
  per person per minute (`TooManyRequestsError`).
- `list_routines` answers "Agent not found." for a missing agent and for one not shared with
  the caller. A person who lost the agent but still has routines on it sees their own.

Row access:

- `Jarvis User Agent` has `permission_query_conditions` and `has_permission` hooks: the owner
  (every ptype), people the agent is shared with while it is on (read and select only), and
  Administrator. System Manager gets no pass. Why: v1 is owner only
  (`user_agents.get_owned`), and nothing legitimate reads these rows as System Manager. The sync
  job, the card API, the scheduler and the channel code read in system context, and admin never
  reads the rows over Frappe (it receives the pushed payload).
- The Jarvis User role reads `if_owner`, which Frappe applies before the hook, so over REST a shared
  person still cannot read the row: they read the card through the Agents API. The hook's shared
  read only matters for a role without `if_owner`.
- A confirmed `call_connector` card of a chat bound to a user agent is checked at confirm
  time (`api.dispatch_confirmed(..., conversation=)`, `broker.confirm_denial`): the person must
  still be allowed to use the agent (`agent_not_usable`) and the action must still be on its
  list (`action_not_on_agent`). A confirm has no plugin session key, so the broker gate alone
  never saw it.

Memory and users:

- The `Jarvis Agent Memory` controller refuses text over 8192 bytes, so a Desk write cannot
  pass the API cap. `set_my_memory` retries a deadlock or lock timeout once, then says so in a
  plain sentence. A duplicate first insert is retried inside `memory.write`.
- Unsharing keeps the person's memory row (they may be shared again). `clear_my_memory` still
  works for a person who lost access and has a row.
- Deleting a User deletes their memory rows, their name in other agents' share lists, channel links, link codes, routines (through
  `routine_store`, with their runs and gate requests) and any leftover runs and run steps
  (`jarvis.agents.lifecycle.on_user_trash`, a `User` `on_trash` hook, which runs before
  Frappe's link check). A routine with a run in progress stops the delete with a plain sentence.
  These doctypes are NOT added to `ignore_links_on_delete`: that hook is keyed on the holding
  doctype, so it would also let an agent be deleted from Desk with routines still pointing at it.

## Amendments 12 (one thread per agent per person)

An agent chat is one continuous conversation, not many.

Definition. The THREAD of (agent, person) is the `Jarvis Conversation` that the person owns,
with `user_agent` = the agent's `agent_id`, `agent_initiated` = 0 and status Active. If older
extra chats of that kind exist (made before this rule), the thread is the most recently active
one (`last_active_at`, then `creation`) and the others are left alone. Conversations made by
the scheduler or by `run_user_agent_now` (`agent_initiated` = 1) are never the thread. Telegram
sessions are separate and untouched. There is no new field: the thread is found by query
(`user_agents.thread_of`).

`start_user_agent_chat(name)` is get-or-create. Same gates as before (`require_enabled`,
`get_usable`, `refuse_unusable`, `door.check`). Reply:

    {"conversation": str, "agent_id": str, "agent_name": str, "agent": str, "created": bool}

`agent` is the `Jarvis User Agent` row name. `created` is false when the thread already existed.
A shared user gets their own thread, owned by them, with a session key that maps to them.
Two calls at once (two tabs) end with one thread: the agent row is locked `FOR UPDATE` (held to
the end of the request), the thread is read again with a locking read, and the unit runs again
through `txn.replay_on_conflict` if snapshot isolation refuses the read. A Redis lock was not
used: it is released before the request commits, so the second call would not see the thread.

`reset_user_agent_chat(name)` (POST, same gates and same reply, `created` always true) archives
the caller's current thread and creates a fresh one. LOGGED in `activity_actions`.

`get_conversation`: `conversation` always carries `user_agent` (agent id or ""),
`user_agent_row` (row name, or "" when the agent is gone or the caller no longer reaches it),
`user_agent_name` (the agent's name for the owner and for a shared user while the share holds,
"" otherwise; a switched off agent still shows both) and `agent_thread` (true only for the
caller's thread). A normal chat gets empty strings and false and costs no extra query.

`list_conversations(refresh=False, include_agent_threads=0)` leaves threads out (a conversation
with `user_agent` set and `agent_initiated` = 0), so the root chat never lists or auto-opens one.
`search_conversations` follows the same rule. Agent-initiated chats stay listed.
`create_or_focus_empty` already skips agent-bound rows. Left as they were: `get_usage`
(a usage sum), `clear_chat_history` (the account wide wipe the person asked for; a new thread
is created on the next start), the dashboards list (other origin), `list_shared_with_me`
(a thread cannot be shared).

Protection. `archive_conversation` and `rename_conversation` of the thread are refused with:
"This is your chat with <agent name>. It stays with the agent. Delete the agent to remove it."
Star is allowed. Sharing was already refused for every agent chat (`sharing._set_shares`:
"Chats with your own agents cannot be shared yet."), so nothing changed there. An older extra
chat that is not the thread behaves like a normal chat. Deleting the agent
(`Jarvis User Agent.on_trash`) archives every Active non-agent-initiated conversation bound
to it, so none sits orphaned in the root list.

## Amendments 13 (ability levels, apps, create in the UI)

Nothing above is renamed or removed. A person picks what an agent can do, never single
tools. An explicit tool list stays as the level "Custom".

Field and migration:

- `Jarvis User Agent.ability_level` (Select: Read only, Can make changes, Custom; no
  default). Blank, missing or unknown reads as Custom (`user_agents.level_of`), so a row read
  without the field never gains a tool. `ability_level` is a sync field.
- Patch `v2_33_user_agent_ability_custom` sets every blank row to Custom. `tools_json` is
  not touched: no existing agent gains a tool.
- On insert with no level: Custom when `tools_json` is given (even an empty list, so a
  Desk or REST insert with an explicit list keeps exactly it), else Read only
  (`create_card` and the builder give no list). On a save
  of an existing agent that changes the tool list but not the level: Custom. An explicit tool
  list always means Custom, on every path (the Agents API, the builder, the prototype
  `user_agents_api`, Desk, REST). The prototype `create_user_agent` always saves Custom.

The derived tool set (`user_agents.effective_tools`, the one place; `ability_tools` is the same
list without the memory pair):

- Read only: every pickable pure read (catalogue kind `read`, in neither `api._WRITE_TOOLS` nor
  `api._GATED_WRITES`) plus `call_connector`, which the broker limits to safe reads at this
  level, plus `propose_routine` and `save_routine` (own web thread only, see below), plus
  the five file tools `download_pdf`, `export_excel`, `export_query`, `report_pdf` and
  `export_document` (`user_agents.EXPORT_TOOLS`). ASSUMED (decision, 2026-11-29): they only
  turn data the caller can already read into a file and change nothing in the ERP, so both
  levels get them. Gating is unchanged: audited file writes (`api._WRITE_TOOLS`), never
  gated (no card), and a channel session still refuses them (not pure reads).
- Can make changes: Read only plus the curated writes `add_comment`, `update_comment`,
  `add_tag`, `remove_tag`, `assign_to`, `unassign_from`, `attach_to_doc`, `create_doc`,
  `update_doc`, `submit_doc`, `send_email`. Every one is pickable and in `_GATED_WRITES`
  (parks a confirm card).
- Custom: `tools_json`, as before.
- `recall` and `remember` are added while `memory_enabled` is on. The derived set must fit
  `MAX_TOOLS` with memory on (`TestAbilityLevels` fails when a new tool breaks it). On the
  test site: 38 pure reads, Read only 46 tools, Can make changes 57 (59 with memory).
- The runtime allowlist (sync `tools_allow`), `tool_refusal`, the builder card and
  `step_registry.check_steps` / `refused_tool` all read `effective_tools`.
- ASSUMED (left out of Can make changes on purpose; Custom can still pick the pickable ones):
  `delete_doc`, `share_doc`, `unshare_doc`, `cancel_doc`, `amend_doc`,
  `apply_workflow_action`, `run_import`, `run_method`, `follow_document`,
  `unfollow_document`, and the never-pickable `update_wiki`, `create_custom_skill`,
  `create_dashboard`, `create_dashboard_chart`, `stage_*`, the four builder tools and every
  `_BRAKE` tool except `call_connector`.
- "Asks you first" holds on the web: every write of the level parks a card in an agent's
  web session. It does not hold where the person chose an uncarded mode for that chat (per
  chat auto mode, a typed "confirm all"), as in any of their chats (the accepted risk above).

Channels (Telegram): a gated write in a session with no conversation parks a conversation-less
token (15 minute Redis token bound to the person, pushed to their open browser), which the
Telegram sender never sees, and whose confirm skips the agent re-check (`confirm_denial` needs
a conversation). So in every channel session `tool_refusal` refuses any tool that is not a pure
read or a memory tool with "Open Jarvis to make changes. On Telegram this agent can only
read." This applies to Custom agents too; `call_connector` is refused there.

Routines from the agent's own thread (the "New routine" button and greeting put "Help me add
a routine to this agent." into the agent's own web chat):

- `propose_routine` and `save_routine` are pickable (group "Routines"), in both levels, and in
  a Custom agent only when listed. `propose_agent` and `save_agent` stay unpickable
  (`user_agents.AGENT_BUILDER_TOOLS`) and are refused in every agent session and routine run:
  an agent never creates or changes agents, itself included.
- `tool_refusal` refuses the two routine tools on a channel key ("An agent adds routines only
  in its own chat in Jarvis, not here."). `builder.refuse_agent_session(routine=True)` allows
  them only in an agent's own web (`:dashboard:`) session with a known agent; channel sessions
  and routine runs are refused.
- `agent` is optional on both tools (the Python signatures; the plugin schema still marks it
  required and must follow). The routine's `agent` is forced to the session's agent when none
  is given or it names the agent by row name or `agent_id`; any other agent is
  refused with "I can only add routines to myself. Open the other agent to change it."
  (`builder._own_agent`, inside `_routine_draft`, so `propose_routine`, the park precheck and
  the card all apply it). The routine is owned by the session user (a shared user's own thread
  gives a routine owned by them), the full Amendments 9 card is parked, it is saved off, the
  Amendments 7 save rules and `check_steps` run against THIS agent's effective tools (a write
  routine on a Read only agent gets the level sentence), and the 20 per agent cap holds.
- The `save_routine` body never runs in an agent session (`_begin()` without `routine`): it
  runs only from the person's confirm (`dispatch_confirmed`, no session key). `save_routine` is
  in `_BRAKE`, so auto mode, "confirm all", a macro or a skill run still park the card.
- Security trade: a prompt injection inside an agent thread could make the agent propose a
  routine on itself. A human must still confirm a card that shows every step, the trigger and
  what each write will do, and the routine is saved switched off; it cannot touch another agent.

Refusal copy in `tool_refusal`: Custom keeps "This agent is not allowed to use the X tool. Its
owner can add the tool on the Agents page."; a Read only agent asking for a curated write gets
"This agent can only read, so it cannot use the X tool. Its owner can set it to Can make
changes on the Agents page."; any other tool outside a level: "This agent cannot use the X
tool."

Routines: `check_steps` on a level agent: a routine needing a write on a Read only agent is
refused with "This routine changes or sends things. Set the agent to Can make changes first."
(Custom keeps "Step N needs the X tool. Add it to the agent first."). The runner's per-execute
check uses the same words (`step_registry.missing_tools_sentence`).

Connected apps (`connectors/broker._agent_action_denial`, used by `call`, `precheck` and
`confirm_denial`):

- The connector row is the one `_resolve_row` resolves for the calling PERSON: their own
  Personal row, else a Shared one. Another person's Personal row is never resolved, so a shared
  user of an agent uses their own connections, never the owner's.
- Custom (or blank): unchanged, the action must be on the agent's `connector_actions` for that
  row.
- Read only and Can make changes: no per-agent picking. A safe read (`broker.is_safe_read`:
  the child row is allowed, `read_only` and not `destructive`; the same predicate
  `api._connector_call_is_safe_read` uses) is allowed at both levels. Any other action is
  allowed only at Can make changes in a web session, where `call_connector` parks a card
  (`_BRAKE`); refused with `action_needs_change_level` at Read only, `action_not_in_routine` in
  a routine run (no card there) and `action_needs_web` in a channel session.
- The connector's own allow bit (`policy.action_decision`) is checked first, so an action
  switched off on the connector stays refused at every level. A missing agent fails closed.
- `confirm_denial` applies the level as it is at confirm time (a level lowered after the park
  refuses the confirm).

Endpoints (`jarvis.agents.api_agents`):

- `create_agent(agent_name, avatar_shape, avatar_color, job="", ability="read", enabled=1)`
  -> AgentDTO. `ability` is `read` or `change` (anything else refused). `job` is cleaned like a
  label (control and format characters removed, spaces collapsed, no `<` or `>`), at most
  2000 characters. The brief is `api_agents.JOB_BRIEF` around the job (rules: ask before you
  change or send anything; answer only from data you read; say plainly when you cannot do
  something), or `DEFAULT_BRIEF` when the job is empty. `enabled=1` switches it on at once
  (the controller's runnable checks and caps apply). Supersedes the Task 0 signature.
- `update_agent` also accepts `ability` (`read` or `change`). Passing `tools` sets Custom,
  whatever `ability` says.
- `list_my_apps()` -> `{apps: [{connector, label, connected: true}], catalogue_route}`: the
  caller's connectors a call would resolve (`list_connector_actions._resolve_connectors`) that
  are ready (`connectors.readiness`: passing test, an allowed action, the caller's own sign-in
  for a sign-in app). `catalogue_route` is `/?settings=connectors` (router relative): the
  connector catalogue is the Settings pane opened by its deep link, not a router path.
  SKIPPED (read) in `activity_actions`; listed unrelated in the share endpoint manifest.

AgentDTO adds: `ability` (`read`, `change`, `custom`), `ability_label` (Read only, Can make
changes, Custom), `can_change` (the level is Can make changes; for Custom: its tools include a
write), `abilities` (plain lines: "Read your ERP data", then "Add comments and tags", "Assign
records and attach files", "Create, update and submit records", "Send email" each only when
its tools are in the set, "Look things up in your connected apps" or "Use your connected apps",
and "Asks you before it changes or sends anything" at Can make changes; Custom: "A custom set
of N tools"). `tools` is the effective list without the memory pair (also in the prototype
`_shape`).

Builder (`save_agent`, `propose_agent`): both take `ability`. The final form of a new agent
names `ability` and no `tools`, or for Custom `tools` and no `ability`; an update names
`ability` only when it is given without `tools`. The `save_agent` card adds `ability`,
`ability_label` and `ability_changed`; its `tools` section lists the effective tools grouped
read and write as before (a level change counts as a tools change). The interview answer adds
`ability_levels`. The save results add `spa_route`: `/agents?agent=<agent row name>` for
`save_agent` (plus `ability`) and for `save_routine` (the routine's agent; plus `agent`). The
tool result reaches the receipt as `result.data.spa_route`.

## Amendments 14 (unread mark)

Nothing above is renamed or removed. The strip marks an agent whose reply the person has not
looked at yet, and the app sidebar marks Agents when any agent has one.

The server keeps no "seen" marker for a person's own thread (`seen_marker` exists only on a
conversation share, and a thread cannot be shared), and the unread mark needs none: the page
keeps a seen-at per agent in the browser. So `list_agents` does not return an `unread` flag.
AgentDTO adds two read-only keys, the CALLER's own, in no extra query per agent:

- `thread`: the name of the caller's thread with the agent (`user_agents.thread_query`'s
  pick), or `""` when they have none.
- `last_reply_at`: when that thread's latest finished assistant message was last written
  (`Jarvis Chat Message.modified`, `role` assistant, not hidden, not streaming), or `null`.

`card._threads` reads both for all agents of the list with ONE query (conversation left
joined to its assistant messages, grouped by conversation). No schema change.

Client rule (`lib/agentUnread.js`): an agent is unread when its thread is not on screen and
either the shell store marked that conversation unread (the global notifier does it when a run
ends off-screen; opening the thread clears it) or `last_reply_at` is later than the seen-at kept
for the agent in localStorage. An agent with no seen-at yet is treated as seen (a new browser
shows no dots). The Agents screen refreshes `list_agents` when the page regains focus and every
60 s while it is open.


## Amendments 15 (plain confirm cards)

Nothing above is renamed or removed. A real-browser test found cards and refusals that spoke in
tool language. Three fixes, all in the product's words.

Confirm cards of everyday writes (`confirm_card._change_card`, kind `change`, added to
`CARD_KINDS` and rendered by both PendingCards):

- Tools: `add_comment`, `update_comment`, `add_tag`, `remove_tag`, `unassign_from`,
  `attach_to_doc`. `assign_to` keeps kind `assign` (assignee, note, records), `submit_doc` keeps
  kind `verb` (with its consequence line), `create_doc` and `update_doc` keep `create` and
  `update`, `send_email` keeps `email`. A tool with no card keeps the one-line fallback; its
  headline is the tool's plain label (`actionSummary.plainSummary`), not the raw id.
- Payload: `{kind: "change", headline, doctype, count, targets, extra, rows: [{label, value}],
  text?: {label, body}, old_text?: {label, body}}`. `headline` is a plain sentence ("Add a
  comment on Sales Order SAL-ORD-2026-00005", "Add the tag vip to 3 Customers"). `targets` lists
  every record of a batch (`names`); `extra` is 0. `text.body` is the exact text of the sealed
  call, whole (the card scrolls it), hidden characters shown as markers. `old_text` is an edited
  comment's stored text, only when the caller may read that comment. Labels from the call have
  control and format characters removed, spaces collapsed, and are capped at 140 characters.
- The card is built from the very `args` the gate seals and Confirm runs. The seal's card hash
  covers it: an edited card is `tampered`.

The create-agent card (Amendments 9 and 13 `agent` card, additive keys):

- A level save (`ability` of `read` or `change`) shows `ability_label` and `ability_lines`, the
  same lines as `AgentDTO.abilities` (both come from `card.level_lines`), and NO tool names:
  `tools.read`, `tools.write`, `tools.files` and `tools.routines` are empty and `tools.count` is
  the level's tool count. The server derives the tools from the level, so the level fully
  determines them, and the sealed call carries the level, never a tool list: what is shown is
  what is saved.
- A Custom save (explicit `tools`) has `ability_lines: []` and lists names in four groups:
  `read` ("Can read"), `files` ("Makes files": the PDF and Excel tools), `routines` ("Adds
  routines to itself": `propose_routine`, `save_routine`) and `write` ("Can change or send").

What an agent says about its limits:

- `user_agent_sync.ABOUT_YOU` (one block per level, under 500 characters, no dashes) is added to
  the synced instructions when the body is built (`body_for`), before the owner's instructions,
  so an agent saved earlier gets it on its next sync with no data patch. Read only says it can
  only read and that the person can switch it to Can make changes in its settings. Can make
  changes lists what it can do, that it acts right away without asking in words (Jarvis shows the
  confirm card before anything is written), and that it cannot create or change agents. Custom gets a neutral line with no settings hint. All say: never mention tool names.
- `tool_refusal` for a tool outside a level: Read only "This agent can only read. The person can
  switch it to Can make changes in its settings."; Can make changes "This agent cannot do that.
  The person can ask for it in the main Jarvis chat." Custom keeps "This agent is not allowed to
  use the X tool. Its owner can add the tool on the Agents page."
- On a channel key (Telegram), any tool that is not a pure read or a memory tool gets "Open
  Jarvis to make changes. On Telegram this agent can only read." first, whatever the agent's
  picks (it used to lose to the Custom per-tool sentence).

## Amendments 16 (labels in the run view)

- `RunDTO.approval` gains `labels`: `{fieldname: label}` for every key the approved `items`
  show, so the run view reads like the form. The label is the field label of the DocType of the
  fetch step that produced the items (found through `input_from` and any `check.rule` steps);
  `name` is the DocType's own name; a key the DocType does not have (or no known DocType) gets
  its name made readable (underscores to spaces, first letter upper case). `items` keeps its
  keys and values exactly as the gate stored them: the approved snapshot does not change, the
  labels only sit beside it. The SPA falls back to the same readable form when `labels` has no
  entry.
- A refusal of `start_user_agent_chat` (and the other uses of `refuse_unusable`) for an agent
  that is on but still syncing (Pending) is raised as `UserAgentNotReadyError`, a subclass of
  `UserAgentUnavailableError`. Its class name is the stable `exc_type` the SPA reads to keep
  asking every 3 s for up to 2 minutes and open the thread by itself. Switched off, Failed and
  deleted keep `UserAgentUnavailableError`: they do not mend by themselves.
- Agent wording: the brief `create_agent` writes and the synced brief no longer tell the agent to
  ask before it changes anything. A change is asked for by the person, done right away, and
  confirmed on the card.

## Amendments 17 (the computer)

Nothing above is renamed or removed. An agent can open a private computer (a web browser and a
shell) for the person using it, on a separate computer pool shared by every tenant (design
`plans/2026-11-30-agents-remote-computer-design.md`, section 11). Off by default at both levels.

Switches and fields:

- Site config (operator values, never DocType fields, so a tenant's System Manager cannot point the
  site at another server and Desk never shows the credential): `computer_enabled` (1 to offer the
  computer), `computer_pool_url` (http or https with a host, anything else counts as not set),
  `computer_pool_token` (this site's bearer for the pool), `computer_view_base` (for example
  `/computer-view`, the start of the take-control link). The site offers the computer
  (`computer.available()`) only while user agents are on, `computer_enabled` is 1 and both pool
  values are set. A site config change is not seen by any hook: after one, run
  `jarvis.chat.user_agent_sync.on_computer_switch_changed` once (it closes every open computer when
  the computer is no longer offered and re-syncs the agents that have it). It runs by itself when
  `enable_user_agents` changes.
- `Jarvis User Agent.computer` (Check, default 0, a sync field). Switching it on is refused while
  the site does not offer the computer, and on every save while the agent's other tools leave no
  room for the nine computer tools under `MAX_TOOLS` (`user_agents.computer_fits`). Switching it
  off, and deleting the agent, closes every person's open computer with it (the pool is told after
  the commit; its reaper is the backstop). No patch: a default 0 Check needs none.
- `Jarvis User Agent.computer_sites` (Small Text, owner-editable through `update_agent`, a list or
  text): the websites the computer may open, one host per line, at most 50, stored normalised
  (scheme, path and port dropped, lower case). `example.com` matches only that host; `*.example.com`
  matches its subdomains, not `example.com` itself. No IP address, no local name, no `*` elsewhere.
  An EMPTY list opens NO site. A change closes every open computer of the agent, so the next open
  carries the new list. AgentDTO adds `computer_sites` (list) for every person who may use the agent.

Identity and gates. The computer tools take no user or agent argument. The person is the session
user that `call_tool` resolved from the session key, the agent is the session key's agent
(`agent_context`). A computer action runs only when all hold, checked in the tool body
(`computer._context`) before any pool call, and earlier in `tool_refusal` with the same words:

1. the session is a user agent's WEB session (`:dashboard:`); a channel key (Telegram) gets "The
   computer works only in your chat with this agent in Jarvis, not here." ahead of every level
   sentence; a routine run, a plain API call and a scheduled run's chat (`agent_initiated`) are
   refused the same way;
2. the conversation of the session key is the person's own;
3. the agent has `computer` on, else "This agent has no computer. Its owner can turn it on in the
   agent's settings."; and the site offers the computer, else "The computer is not available on this
   site.";
4. the person may use the agent (`access.row_allows`, fresh read);
5. the computer tools fit under the cap.

`effective_tools` adds the nine as a reserved block after the level tools (or the Custom picks) and
before the memory pair, only while `computer_on(row)` and they fit: the computer gives way, never a
level tool. The tools are never pickable and never stored in `tools_json` (`REFUSED_TOOLS` in the
shared chat policy, so never run in a shared chat). LIMIT: "Can make changes" has 57 tools (59 with
memory) on the test site, so 9 more is over the 64 the bench, admin and fleet all enforce. Until
the three caps are raised, only "Read only" agents (46 + 2 + 9 = 57) and small Custom agents can
have the computer.

Pool key: (tenant = site name, person = `sha256("jarvis-computer-person:" + user + ":" + User.creation)[:32]`,
agent_id). The user id never reaches the pool. The User row's creation time makes the key stable
for one account and different for a user deleted and created again with the same id, so a new
account never reaches an old account's computer.

Losing the person or the agent closes the computer at once (rows closed, then the pool is asked to
destroy each one after the commit with `computer.release_lease`; a failed release is logged without
the lease or credential and never blocks the caller; the pool's idle reaper is the backstop):
a deleted User (`lifecycle.on_user_trash`, before the rows are deleted), a User disabled or without
Jarvis access (`computer.on_user_update`, a `User` `on_update` hook), an unshare or removed role (the
agent's `on_update`, person by person with `access.row_allows`), the agent switched off or its
`computer` switched off, the agent deleted, and the site no longer offering the computer
(`on_computer_switch_changed`, also run when `enable_user_agents` changes).

Allow list at the pool (contract addition to the slice API): `POST /v1/computer/acquire` carries the
optional field `allow: ["example.com", "*.wikipedia.org"]`, the agent's `computer_sites`. The pool
enforces the INTERSECTION of it and its own operator list for the browser and the shell; the pool is
the enforcing wall. No argument of any tool can change the list (identity and the list come from the
session's agent row).

Web addresses (`computer_browse`): the pool's egress guard (allow list, public addresses only,
checked after DNS) is the enforcing check; the site's checks are an early refusal only and never
resolve DNS. In this order, each refusal "That address cannot be opened on the computer." unless
noted:

1. the raw input is refused when it is longer than 2000 characters, or holds a backslash, `%5c` /
   `%5C`, any control character or whitespace (below 0x21, and 0x7f), or more than one `@`;
2. it must parse as http or https (else "That is not a web address I can open..."), with a host, no
   user info, and a port that is absent, 80 or 443;
3. the host is lower-cased, loses one trailing dot, and is refused when it is an IP literal in any
   form (`ipaddress`, plus every `inet_aton` IPv4 form: short, decimal, hex, octal), `localhost`, a
   name ending `.localhost`, `.local` or `.internal`, or the site's own host (site name, `get_url()`,
   `host_name`); it is then IDNA-encoded and must match
   `^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$` (no single label, no
   underscore);
4. a host not on the agent's `computer_sites` gets "That site is not on this agent's list of allowed
   sites.";
5. the URL sent to the pool is REBUILT from the parsed parts (`scheme://host[:port]` + quoted path +
   query, the fragment dropped), never the raw input.

Tools (names never shown to users; step labels in `computer.STEP_LABELS`):

| Tool | Args | Result `data` |
|---|---|---|
| `computer_open` | `files?: [File name]` (max 20, 50 MB, each readable by the person) | `{state: "ready", reused, files: [names in /work], work_folder: "/work", note}` |
| `computer_browse` | `url` (http or https) | `{url, title}` |
| `computer_look` | | `{url, title, text, note}` (text = page outline with `[ref]` marks, max 12000) |
| `computer_act` | `action: click \| type \| press`, `ref?`, `text?`, `key?` | `{ok, url, title}` |
| `computer_screenshot` | | `{kind: "file_pages", source: "computer_screen", pages: [{page: 1, mime: "image/png", data_b64}], note}` |
| `computer_shell` | `command`, `timeout_s?` (1 to 120, default 60) | `{exit_code, stdout, stderr}` (each max 8000) |
| `computer_file` | `op: list \| read \| write`, `path`, `content?` (text, max 1 MB) | list `{path, entries}`; read `{path, size, text, cut}` or `{path, size, binary: true}`; write `{path, written: true}` |
| `computer_save` | `path`, `file_name?` | `{file, file_name, file_url, size, message}` |
| `computer_close` | | `{closed: true}` |

A refused call (a gate, a bad argument, "The computer is not open. Open it first.") is an error
envelope. A pool answer that is not a success is a SUCCESS envelope `{done: false, message}` (plus
`closed: true` for a computer that is gone), so its audit row and the close of a gone computer are
kept: 429 "The computer is in use right now. Try again in a few minutes.", 423 "You are in control of
the computer right now. Hand it back and I will continue.", 404 "The computer was closed because it
was idle or its time ran out. Open it again to continue.", anything else or no answer "The computer
is not available right now." While the person holds control the agent's actions get the 423 sentence
without a pool call.

Answers of the running pool (2026-11-30) and how the site maps them: request bodies are strict (an
unknown field is a 400), so the site sends only the contract fields plus `allow`; a 400
`ref_not_found` is "That part of the page is not there any more. Look at the page again.", any other
400 is "The computer could not do that."; a browser answer `ok: false` (a page that did not open,
`back` with no history) is "The page could not be opened." with the pool's `error` kept in `error`
for the model; a page or title that starts "Blocked by the workspace browser policy" (the egress
guard) is "That site is not on this agent's list of allowed sites."; `timeout_s` is held to 120 on
the site side (the pool refuses more); file calls are held while the person has control, like the
browser and the shell, so a save waits for the hand back. An acquire that answers `allow_ignored:
true` (the pool still holds a computer opened with an older sites list) is followed by a release and
one fresh acquire, so the computer always carries the agent's current list. `take_control` sets the
holder to the person first, then mints the view token (the viewer works only while the person holds
control; the token opens it once within 60 s, then a cookie keeps it).

RC16 (ASSUMED by the build lead, 2026-11-30): opening the computer needs ONE confirm from the
chatting person per computer session; the actions after that are not asked one by one.

- `computer_open` is in `_WRITE_TOOLS`, `_GATED_WRITES` and `_BRAKE`: it always parks a card, also in
  auto mode, after "confirm all", in an armed macro and in an approved skill run. At park the gate
  turns the call into its sealed form (`computer.precheck`): `{files, agent, conversation, sites,
  seal}`. `agent`, `conversation` and `sites` come from the session and the agent row, never from the
  model; `files` are checked as the person (no content read); `seal` is an HMAC (site encryption key)
  over (person, agent, conversation, sites, files). The plugin declares `files` only.
- Confirm (`confirm_tool`, the person only: the existing owner and single-use checks) runs the sealed
  call: the seal must match the confirming person and the exact lists, every gate runs again, the
  conversation must be the person's own web chat with the agent, and the agent's sites list must
  still equal the sealed one, else "The agent's list of sites changed since you were asked. Ask to
  open the computer again." Files are read and copied only then.
- A live session means the person already confirmed: `computer_open` with no files while a live
  computer exists for (agent, person) runs without a card and reuses it. A new computer after a
  close, a reap or a sites list change asks again; `computer_open` with files asks again for them.
- The other eight tools refuse with "Open the computer first." when there is no live computer.
  Routine and scheduled runs are refused (no person there to confirm).
- Card (kind `change`, rendered by the existing PendingCards):
  `{kind: "change", headline: "Open the computer?", doctype: "", count: 1, targets: [], extra: 0,
  rows: [{label: "This agent can open these sites:", value: "<one site per line>" | "No sites"},
  {label: "Files that will be copied to the computer:", value: "<one file name per line>" | "None"}],
  text: {label: "Before you confirm", body: "What the agent reads in the ERP can be typed into these
  sites."}, sites: [str], files: [file names], digest: "<first 16 hex of the seal>"}`. It is built
  from the sealed call, so the gate's card hash covers exactly what is sent.

`computer_save` is not a record write: it inserts a PRIVATE File owned by the person and attached to
nothing (the export pattern, `_export.envelope._insert_own_file`), at most 10 MB. It is in
`api._WRITE_TOOLS` (audited), not `_GATED_WRITES`: no confirm card, like the export tools. Attaching
the file to a record is `attach_to_doc`, which still asks.

Rows (both System Manager only at the role level, row hooks person-only with no System Manager
pass, `permission_query_conditions` on `person`, like `Jarvis Agent Memory`):

- `Jarvis Computer Session`: `agent` (Data, the agent row name, not a Link so the history survives
  a delete), `agent_id`, `person` (Link User), `lease`, `state` (ready, closed), `control` (agent,
  person), `live_key` (unique, set while open, NULL when closed: one open computer per (agent,
  person); a second open at the same moment collides on insert and keeps the first row), `started_at`,
  `last_used_at` (every action), `closed_at`, `close_reason`.
- `Jarvis Computer Action` (the audit, one row per action): `session`, `agent`, `person`, `action`
  (open, browse, look, act, screenshot, shell, file, save, close, take_control, hand_back), `target`
  (the web host, the first 200 characters of a command or path, never page text or typed text),
  `duration_ms`, `ok`.
- Both are server state: the role permission is System Manager READ (and report) only, and the row
  hook allows only `read`, only for the row's person (Administrator exempt), so no create, write,
  delete, share or import through Desk, REST or `frappe.client`. The server writes them with
  `ignore_permissions` after its access check. `lease` is read only and not copied. A row is used
  only when its `live_key`, `agent` and `person` all match the agent and person of the call.
- TRUST LIMIT of this slice: the pool trusts one bearer per site, so which lease belongs to which
  person is enforced on the ERP side only. A per-tenant credential check on the pool (a lease bound
  to the site that acquired it) is a release item.
- Deleting a User deletes both (`lifecycle.on_user_trash`).

Chat receipts of the computer tools keep no page text, typed text, command output, file content or
screen picture (`computer.receipt`, called from `source_receipts.source_receipt`).

Endpoints (`jarvis.agents.api_computer`, POST, `require_jarvis_user`, `{ok, data}`; the person is the
session user; `may_use` as for a chat, except that a person may always close their own open computer):

| Endpoint | `data` |
|---|---|
| `get_computer(name)` | `{available, enabled, state: "off" \| "closed" \| "ready", control: "agent" \| "person", url, title}` |
| `take_control(name)` | `{view_url, expires_at, control: "person"}`; `view_url` = `computer_view_base` + `/view/<one-use token>/` |
| `hand_back(name)` | the `get_computer` shape |
| `close_computer(name)` | the `get_computer` shape (`state: "closed"`) |

`name` is the `Jarvis User Agent` row name. `take_control`, `hand_back` and `close_computer` are LOGGED
in `activity_actions`; `get_computer` is SKIPPED (read).

Persona: while the computer tools reach the agent, the synced brief adds one line (it replaces the
no-shell line): "You have a private computer for this person, with a web browser and a shell, that
starts logged out; never type a password or a payment detail, and the person can take over the
computer at any time. Keep the computer open while the conversation continues. Close it only when
the person says they are done or asks you to close it; it also closes by itself after 10 idle
minutes." The `computer_open` result `note` ends with the same keep-open sentences
(`computer.KEEP_OPEN`). Agents get the new line on their next sync.

AgentDTO adds `computer` (bool, the agent's switch) and `computer_available` (bool, the site offers
the computer). `update_agent` accepts `computer`.

Live-test fixes (2026-11-30). Result shapes that changed, for the plugin owner:

- **A refused open fails the card.** When the pool answers busy or out of reach, `computer_open`
  returns `{done: false, message, instruction}` as before (`instruction`: "The computer could not
  be opened. Do not open it again now. Tell the person this in one plain sentence."). On the CONFIRM
  path the card now settles as FAILED: `_execute` turns the `done: false` answer into the error
  envelope `{ok: false, error: {code: "ComputerNotOpenedError", message: <the plain sentence>,
  detail: <instruction>}}` (`computer.not_done_failure`). The person reads the sentence on the card's
  chip ("The computer is in use right now. Try again in a few minutes."), and the model gets
  "... FAILED. <sentence> <instruction>" in the failed-confirm continuation, which already says do
  not retry. The audit row of the try is kept (nothing is rolled back).
- **No second card right after.** After a busy or unreachable answer, `computer_open` for the same
  agent and person answers at once, without parking a card, for `OPEN_PAUSE_S` (60) seconds:
  an error envelope whose message is the same sentence plus "Do not open it again now. Tell the
  person this in one plain sentence." A good open ends the pause (`clear_open_refusal`).
- **`computer_save` keeps the person's name.** `file_name` is the name asked for (`date.txt`), or
  `date (2).txt`, `date (3).txt` when the person already holds a private file of that name. Another
  person's file of the same name does not count. The stored File's `file_name` is that name; Frappe's
  random part stays in the path only.
- **Step words.** Every tool name shown to a person comes from `frontend/src/lib/toolLabels.js`
  (the finished-turn list, the live step line, the card headline, a shared chat); a tool without an
  entry reads "Working". `recall` reads "Checking what I remember" and `remember` "Saving a note to
  memory". The open-computer receipt chip reads "Opened the computer", "Could not open the computer"
  or "Did not open the computer".
- **Plugin text** (the plugin repo owns it): the `computer_open` description ends "Keep the
  computer open while the conversation continues. If it says it could not open the computer, do not
  try again now: tell the person in one plain sentence." The `computer_close` description reads
  "Close the computer only when the person says they are done or asks you to close it. Do not close
  it after a task: the next request in the conversation uses it. It also closes by itself after 10
  idle minutes."

### Round 2 (design section 14: RC19 to RC23)

Nothing above is renamed or removed. Every new endpoint is POST, `@require_jarvis_user`, refused
inside a tool call (`refuse_in_tool_dispatch`), and returns `{ok: true, data}` or throws. The person
is always the session user; the agent is the only argument that names anything.

**Watch and preview (RC20, RC22)** in `jarvis.agents.api_computer`:

- `get_computer(name)`: adds `can_watch: bool` (the caller's own computer with the agent is open).
- `watch(name)` -> `{view_url, expires_at, control: "agent" | "person"}`: a view only link (pool
  `view-token` with `{mode: "watch"}`); who is in control does not change. Audited (`watch`).
- `take_control(name)` -> `{view_url, expires_at, control: "person"}` as before; asks for
  `{mode: "control"}`.
- `get_preview(name)` -> `{image: "data:image/png;base64,...", at}` from the pool's
  `GET /v1/computer/{lease}/preview`: one pool call per 2 s per (person, agent); over 600 KB or not
  a PNG is refused. Not audited, never stored.
- Closed: "The computer is not open. Ask the agent to open it first." A stranger, or a shared
  person without their own open computer, makes no pool call.

**Websites (RC19), fail closed.** Agent field `computer_sites_mode`: `list` (DocType default) or
`any`. Only the exact value `any` widens. Every agent saved before this change is `list` and keeps its
list (empty = no site): patch `v2_34_computer_sites_mode` sets blank rows to `list`, idempotent. `any`
is set only by an explicit choice: `create_agent` when it turns the computer on for a NEW agent with
no list (owner RC19), or the owner through `update_agent(computer_sites_mode="any")`. An update that
sets a non-empty `computer_sites` without a mode sets `list`. Every other insert (the builder's
`save_agent`, which cannot switch the computer on; imports; Desk) gets `list`. In `any` mode the
early address checks all stay (IP literals, local names, this site's hosts, odd characters, ports
other than 80 and 443, the rebuilt address); acquire sends `allow: ["*"]`; the sealed open carries
`sites: ["*"]`, so a mode change between park and confirm asks again. A mode or list change closes the
agent's open computers. Open card: row "This agent can open:" with "Any public website" or the list,
key `sites_mode`. Persona: "its allowed sites" (list) or "public websites" (any). AgentDTO:
`computer_sites_mode`.

- `list_computer_activity(name, limit=50)` -> `[{at, kind, target, ok}]`, the caller's own rows,
  newest first, at most 200. `kind`: open, close, browse, look, act, login, shell, file, save (a
  screen picture reads as look; watch and control rows are left out). `target`: the website for
  browse and login, else "" (never a command, path or typed text).

**Computer by default.** `create_agent(..., computer=None)`: left out, a new agent gets the computer
when the site offers it and the nine tools fit (Read only yes, Can make changes no); `0` off; `1`
keeps the plain refusal. `get_agent_limits()` adds `computer_available`.

**Saved logins (RC23).** DocType `Jarvis Site Login` (person, host, username, secret, label,
last_used), unique (person, host, username). Role row System Manager read only; the row hook allows
only `read` of a row to its person (System Manager gets no pass); every write is the server's. The
password lives only in Frappe's encrypted store; the `secret` column holds `********`; the
controller refuses `get_password` for everyone, so `frappe.client.get_password` cannot read it.

- `list_site_logins()` -> `[{name, host, username, label, last_used, created}]` (`created`: when the
  login was first saved; a Replace keeps it).
- `save_site_login(host, username, password, label=None, card=None, conversation=None)` ->
  `{name, host, username, label, last_used, created, continued}`. Without `card`: the host is checked like a
  browser address, https only. With `card` (the token of the caller's own WAITING `login_request`
  card): the host is the card's sealed one; a differing `host`, a card of another person, of another
  chat, or an answered card is refused; then the card is answered and the agent's turn continues
  ("The person saved a login for <host>. Sign in now." is the continuation's receipt line);
  `continued` says so. Password at most 256.
- `delete_site_login(name)` -> `{name}`; the stored password goes too; a deleted user loses all.
- **Per agent and asked first (security review 2026-12-02, B4).** A login is used only by the
  agents its person allowed (`Jarvis Site Login Agent`: login, person, host, agent, `no_ask`). One
  saved from an agent's card or Logins tab (`save_site_login(..., agent)`, required without `card`)
  is allowed for that agent only; `allow_site_login(name, login)` allows another (the person's
  click in that agent's Logins tab). Logins saved before this rule have no agent. Every sign-in
  parks a `login_consent` card "Sign in to <host> as <user name>?" (host read from the browser),
  answered ONLY by `confirm_site_login(card, conversation, remember)` from the person's own app
  (a Confirm click, a typed yes, a batch or a tool call runs nothing); `remember` = "Do not ask
  again for this site and this agent" (`no_ask`), undone by `ask_before_sign_in(name, login)`. A
  login this agent may not use parks the `login_request` card (save in the popup). An
  impersonated session cannot save, allow or confirm.
- **One-time cards.** The sealed call carries `kind`, `login_name`, `card_id` (random), `lease`
  and `parked_at`, all under the seal. `act` refuses any of them without the request flag that
  only `save_site_login` / `confirm_site_login` set. A consent card types at most once (its
  `card_id` is used up under the counter row lock), only on the box it parked on (same lease),
  only while the page is on the sealed host, and within 15 minutes.
- **Limits (S1, S2).** Every attempt that sends the password counts, whatever the box answers, per
  person and site across all agents: 3 an hour, 10 a day, then "tell the person to take control";
  60 s pause after a failure (a box refusal, an error, or `still_on_login` after the submit).
  Counted in `Jarvis Site Login Limit` (one row per person and site), read LOCKED inside
  `txn.current_reads` and written in the same lock before the password is read, so the cache
  clear cannot reset it and two parallel sign-ins cannot both pass. The look clean-up window
  after a sign-in runs while the attempt is open and 10 s after it ENDS.
- **Exact host only.** A login saved for `example.com` is used only on `example.com`: never on
  `sub.example.com`, `examp1e.com` or `example.com.evil.net`. The lookup key is the host the pool
  reports for the top page at the moment of the sign-in (https only; in `list` mode it must be on
  the agent's sites), and the pool checks it again before typing (`host_mismatch`).
- `computer_act` gains `action: "login"` with `username_ref`, `password_ref`, `submit` (default
  true). The ERP picks the chatting person's most recently used login for that host and sends the
  pool `{action: "login", host, username_ref, password_ref, username, password, submit}`. Model
  answer: `{ok: true, signed_in_as, host, note?}`, never the page address; or `{done: false,
  message}` with a fixed sentence: `host_mismatch` -> "The page changed before I could sign in. I did
  not type the password."; `not_a_password_field`, `not_a_username_field`, `fields_not_in_one_form`,
  `cross_origin_form` -> "I could not sign in on this page. I did not type the password."; `ok:
  false` -> "The sign-in did not work. Look at the page to see why."; http page -> "This page does not
  use https, so I will not sign in on it." Never the pool's own text, never a retry. After a failure
  no second try with the password on that (person, agent, host) for 60 s ("The last sign-in on this
  site did not work a moment ago..."); after 3 failures in a row the next sign-in parks a new request
  card (the tool itself refuses a fourth try even if no card could be parked). For 10 s after a
  sign-in, `computer_look`, `computer_browse` and `computer_act` drop input values from what they
  return and mask the saved password in the text, title and address. Audit row: kind `login`, target `<host>` or `<host> <pool code>`, ok.
- No saved login (or 3 failures): the gate parks a sign-in request (not in `_GATED_WRITES`, so no
  armed, skill or auto mode runs it). At most one waiting request per (person, agent, host) and 3 per
  chat per 10 minutes; else a plain refusal and no card. The model gets the parked result with
  `preview.note`: "The person is being asked to sign in to <host> in a popup in Jarvis on the web.
  Wait for them and end your turn: do not ask for the password in the chat and do not type it. You
  will be told when the login is saved." Card DTO (`preview.card`, on the pending item with its
  usual `token`):
  `{kind: "login_request", headline: "Sign in to <host>", host, origin: "https://<host>",
  page_title_untrusted, agent, agent_name, conversation, digest, rows: [{label: "Website", value:
  origin}], text: {label: "Sign in", body}, doctype: "", count: 1, targets: [], extra: 0}`.
  `host` and `origin` come only from the pool's page report; `page_title_untrusted` is page text
  (control and format characters dropped, at most 120). No secret on it. Confirm, a typed "yes", a
  batch approval or a direct execute refuse with "Use the Sign in button to add your login." and run
  nothing; the card stays. Discard is the usual dismiss. Only `save_site_login(card=...)` answers it.

**Operator switch: saved logins are OFF by default.** Site config key `computer_logins_enabled`
(1 to switch on; missing or 0 is off; read by `computer.logins_enabled()`, and
`computer.logins_available()` also needs `computer.available()`). While it is off:

- `computer_act` with `action: "login"` answers `{done: false, message}` with "Signing in for the
  person is not switched on here. Ask the person to take control of the computer and sign in
  themselves." before any pool call; no card is parked, nothing is typed. `login_needs_request` is
  false, so no request card can exist.
- `save_site_login` is refused ("Saved logins are not switched on for this workspace.");
  `list_site_logins` returns `[]`; `delete_site_login` still works.
- `get_agent_limits()`, the AgentDTO and `get_computer` carry `logins_available: bool` (switch on and
  the site offers the computer). The SPA never opens a sign-in dialog when it is false.
- **Logins tab (2026-12-02).** Agent settings always have a "Logins" tab, for every person who may
  use the agent, owner or shared. It lists
  the viewer's OWN logins (site, user name, saved date) with Replace (same site and user name, a new
  password) and Delete, and "Add login"; empty: "No saved logins yet.". While `logins_available` is
  false the tab stays and shows only "Saved logins are not switched on for this site yet." (no list
  call, no Add). A login saves in its own popup, never with the settings' Save. The Computer tab is
  the owner's only and no longer holds the logins.
- Persona: the sign-in sentences are replaced by "When a site needs a login, a code or a payment,
  stop and ask the person to take control. Never ask for a password in the chat and never type one
  yourself." The `computer_open` note drops the sign-in action too.
- After flipping the key run `jarvis.chat.user_agent_sync.on_computer_switch_changed` once (like the
  other computer keys): it marks every agent with the computer Pending and queues one push, which
  re-renders the persona line.

Plugin (the plugin repo owns it): `computer_act` schema adds `"login"` to `action` and the optional
string args `username_ref`, `password_ref` and boolean `submit`; it never declares `username`,
`password`, `host`, `agent`, `conversation`, `seal` or `page_title`. Description sentence: "To sign in
on a page, use action login with the refs of the user name and password fields; the person's saved
login is typed for you. Never ask for a password in the chat and never type one yourself. A one-time
code or a payment needs the person to take control. If it says signing in is not switched on, ask
the person to take control." It also declares `additionalProperties: false`.

**Pool round 2 (ERP side).** Sign-in answer `{ok, submitted, url, title}`: `submitted: false` adds the
note "I typed the login. Press the sign-in button on the page."; `username_ref` is optional (the user
name is sent only with its ref); `not_a_post_form` reads as "I could not sign in on this page. I did
not type the password." and `login_failed` as "The sign-in did not work. Look at the page to see why.",
both with the 60 s pause and the three failure rule. A screenshot answer `{masked: true}` returns no
image, only `{masked: true, note}`. `get_preview` returns `{image, at, masked}` (pool header
`X-Masked`). `take_control` sets control and asks for the link again once on 423 `agent_in_control`,
then answers "The agent is working on the computer right now. Try again in a moment."; `watch` on 429
`too_many_viewers` answers "Too many windows are watching this computer. Close one and try again.";
`watch` no longer extends the computer's idle time. Acquire 400 `any_public_disabled` answers "Opening
any public website is not switched on here. Ask your admin, or choose 'Only these sites' for this
agent." (and the usual could-not-open instruction for the model).

## Amendments 18 (send refusal codes)

Nothing above is renamed or removed. A refused `send_message` on an agent thread used to answer
every cause with `reason: "agent_unavailable"`, which hid the Agents panel even for a used-up
budget. It now answers one code per cause, with the plain sentence of the refusal in `message`:

| `reason` | Cause | Thread |
|---|---|---|
| `agent_deleted` | The agent was deleted. | Locked: the panel goes, the thread stays readable. |
| `agent_unshared` | The person can no longer use the agent (unshared, or not theirs). | Locked, as above. |
| `agent_off` | The agent is switched off, or custom agents are off on the site. | Notice, panel stays. |
| `agent_not_ready` | The agent is on but still syncing (`UserAgentNotReadyError`). | Notice, panel stays. |
| `budget_used` | The person used all their runs of the agent today. | Notice, panel stays. |
| `busy` | Any other refusal: the plan gate, the run counter unavailable, a failed sync. | Notice, panel stays. |

The old `agent_unavailable` is no longer sent. The SPA still treats it as `agent_deleted`, so
an older server keeps working. The mapping is `door.refusal_code`; the SPA side is
`refusalLocksThread` in `lib/agentThread.js`.

## Amendments 19 (reliability fixes: one run at a time, approval age, budget on scheduled runs, access re-check, link limits)

- **One run of a routine at a time (R6).** `runner.start` refuses a new run while the routine
  has a run in `queued`, `running` or `waiting_approval`, for every trigger, and `retry` does the
  same. The routine row is locked (`for_update`) before the check and the run row is inserted in
  the same transaction, so two starts in parallel cannot both pass. A refusal raises
  `runner.RoutineBusy` (a `ValidationError`) with "This routine is already running. Wait for it
  to finish, or stop it first." "Run now" shows it. A schedule or document-event start that hits
  it is skipped (`triggers._start`): one log line, no notice, no Error Log row. The dedupe key
  check still comes first, so a repeated slot returns its first run. The never-twice key stays
  `<step_no>:<index>` inside one run lineage (retries copy it); making it hold across separate
  runs needs a stored per-routine key and is not part of this change.
- **An approval has an age (R7).** `steps.plan.APPROVAL_MAX_AGE` is 24 hours from the approval's
  `decided_at`. A write step refuses an older approval ("This approval is more than 24 hours old.
  Approve again."). `retry` of a `stopped` run never reuses a gate snapshot, and neither does a
  retry whose approval is older than 24 hours: it starts again at the gate, which asks again
  (outputs from the gate on are dropped, committed keys are kept, so nothing is written twice).
  A retry of a `failed` run within 24 hours is unchanged.
- **Scheduled agent runs use the daily budget (R9).** The schedule sweep calls
  `door.admit(agent, owner, kind="routine")` before `start_run`, and `door.refund` when the run
  does not start. At the limit the run is skipped: the card shows code `budget_used`, a log line is
  written and the owner gets the usual notice ("Scheduled run skipped: this agent has used all its
  runs for today. It will run again at its next scheduled time.").
- **Access is checked before every routine step (R10).** `runner._drive` calls `access.may_use`
  for the run person before each step, not only at the start. Unshared, disabled agent or disabled
  person: the run fails with "The run person cannot use this agent now, so the run stopped." and
  no later step runs.
- **Telegram link limits (R11).** Each sender keeps its limit of 5 tries per hour. The bot-wide
  counter of failed claims is now a flood guard only: `channels.MAX_ACCOUNT_TRIES` is 500 per hour
  (was 50), so a few strangers cannot lock out a person holding a valid code. The refusal says
  when to try again: "Too many tries. Try again in N minutes, then get a new code in Jarvis."
  (`channels.TOO_MANY` is now a template; N is the time left on the counter that blocked).

### Round 3 (fixes after the round 2 browser test)

Nothing above is renamed or removed.

- **Concurrency.** `hand_back`, `take_control` and `close_computer` read the session row with a row
  lock inside the request and replay once or twice on a snapshot conflict (`jarvis.chat.txn`), so two
  calls at once both answer normally. A repeat is a success with the same answer shape: a second hand
  back writes and audits nothing, a second close finds nothing open. The pool's `control` call is
  idempotent. The viewer window sends one hand back per close (one call in flight, shared by the X,
  the unmount and the late take-over) and shows "Could not hand back. Click Hand back on the Computer
  card." when it fails.
- **Who holds control.** The pool decides. `get_computer` makes the row follow the pool's `control`
  (under the row lock). The agent's computer tools no longer refuse on the row: they call the pool
  and its 423 is the refusal ("You are in control of the computer right now..."); the row then follows.
  A refusal because the person is in control writes no activity row (it never reached the page).
  The pool gives control back by itself: the last control window closed for `control_grace_s` (30 s,
  a reload reconnects inside it), or no control window opened within `control_claim_s` (120 s) of the
  take-over; it revokes the take-over links and logs `control_returned reason=viewer_gone` (or
  `never_connected`). An open viewer in control mode falls back to watch mode with "Control went back
  to the agent."
- **`get_preview` after the close** answers `{ok: true, data: {image: null, at: null, closed: true}}`
  (no error status, no pool call) for a closed computer or one the pool lost. The Computer card stops
  its picture timer before it sends the close, and stops it when a picture answer says `closed`.

## Amendments 20 (core tools and extras)

Owner decision of 2026-11-30 (`plans/2026-11-29-agents-architecture-proposal.md`, section 10).
"The lesser tools the more accuracy": the two broad levels (46 and 57 tools) become a small core
plus per-agent extras. Supersedes the tool lists of Amendments 13 (`CURATED_WRITES` is gone).

**The core** (one source: `user_agents.CORE_READ`, `CORE_CHANGE`; `level_tools` returns them):

| Level | Tools |
|---|---|
| Read only (6) | `get_schema`, `get_list`, `get_doc`, `query`, `run_report`, `get_report_filters` |
| Can make changes (12) | the 6, and `create_doc`, `update_doc`, `delete_doc`, `submit_doc`, `cancel_doc`, `run_method` |
| Custom | the owner's picks, unchanged. No extra applies to a Custom agent |

Every change tool is in `api._GATED_WRITES`: each call stops at the confirm card. The six reads
are pure reads, so Telegram keeps them and refuses the six changes with the existing sentence.

**Extras** (`ability_tools(row)` = core + `addon_tools(row)`; `effective_tools` adds memory and
the computer as before). Level agents only. Stored as Check fields on `Jarvis User Agent`,
saved by `update_agent` (`UPDATE_KEYS`), shown in the AgentDTO and in `SYNC_FIELDS`:

| Extra | Field | Tools | Default |
|---|---|---|---|
| Memory | `memory_enabled` | `recall`, `remember` | on (unchanged) |
| Computer | `computer` | the nine `computer_*` tools | off (unchanged, its logic is not touched) |
| Routines | `routines_enabled` | `propose_routine`, `save_routine` (own web thread only) | on |
| Connected apps | `apps_enabled` | `list_connector_actions`, `call_connector` | on, and given only while the site has an enabled connector (`user_agents.connectors_available`) |
| Files and exports | `files_enabled` | `read_file`, `export_excel`, `download_pdf` | always on (Amendments 32) |

The allowlist is built from the agent row and the site, never from the person chatting (one list
per agent is pushed). The broker still decides per call which apps the person has connected, and
it still keeps writes to Can make changes. A connector added, removed or switched on or off sends
the level agents with the apps switch back to Pending and queues one push
(`user_agent_sync.on_connector_changed`, `doc_events`). A row read without a switch field gets the
default (`addon_on`). `DOMAIN_TOOLS` is an empty hook for role-domain packs (`{domain: (tools)}`),
used only when a row names a `domain`; no domain is built yet. No data patch: the new Check fields
have their defaults on every existing row.

**Existing agents.** The feature is unreleased. Agents at Read only and Can make changes get the
new lists at their next sync, and no row is moved to Custom. Custom agents are untouched. A saved
routine that uses a tool its agent no longer has (for example an e-mail step) stops at the next
check with the plain sentence for the level.

**Coverage with the core** (decision T2: no dedicated tools for comments, tags, assignments).
Each row was run as a person without the System Manager role.

| Job | How the core does it | Allowed? |
|---|---|---|
| Add a comment | `create_doc` on `Comment` with `reference_doctype`, `reference_name`, `content` (and `comment_type` "Comment") | Yes. A Comment is create-restricted to System Manager by its DocPerm, so `create_doc` takes a narrow path: only those four keys, type "Comment" only, and READ on the record (what `add_comment` checked). The author is the session user, never a value from the call |
| Edit a comment | `run_method` `frappe.desk.form.utils.update_comment` (name, content) | Not usable: the agent cannot read comments (`get_list` on Comment needs System Manager), so it cannot find the name. Future add-on `get_comments` |
| Read comments | none | No. Add-on later: `get_comments` |
| Add or remove a tag | `run_method` `frappe.desk.doctype.tag.tag.add_tag` / `remove_tag` (tag, dt, dn) | Yes. Frappe checks WRITE on the record inside the tag helper |
| Assign | `run_method` `frappe.desk.form.assign_to.add` (`args`: doctype, name, assign_to list, description) | Yes. Checks READ, shares with the assignee, notifies. `create_doc` on `ToDo` with a reference also works as a plain task: it now needs READ on the record it points at, and does not share or notify |
| Unassign | `run_method` `frappe.desk.form.assign_to.remove` (doctype, name, assign_to) | Yes |
| Attach a file to a record | none safe: a `File` create does not check write on the target | No. Add-on later: `attach_to_doc` (with the files extra) |
| Send an e-mail | none | Not in the core. Future add-on `send_email`. `run_method` can technically reach `frappe.core.doctype.communication.email.make`; the persona says the agent is not set up for it, and the confirm card shows the call. See the open question in the report |
| Apply a workflow action | `run_method` `frappe.model.workflow.apply_workflow` (doc, action) | Yes. `_workflow_edit` passes it on purpose; Frappe checks the transition, role and self-approval |
| Amend | none: `create_doc` refuses `amended_from` | No. Future add-on `amend_doc` |

**`run_method` for a level agent** (security review, `tools/_level_methods.py`). A confirm card is
not a guard on its own, so an agent at Can make changes may call only `LEVEL_METHODS`, judged
inside `run_method` (and again when the card is parked and when it is confirmed, from the agent the
conversation is bound to) against the resolved function, never the model's text. The agent comes
from the session key (or the routine run flag), never from an argument; an agent that cannot be
found is refused. Read only has none. Anything else gets the T3 sentence.

| `LEVEL_METHODS` entry | Why it is there |
|---|---|
| `frappe.desk.doctype.tag.tag.add_tag`, `remove_tag` | tags; Frappe checks write on the record |
| `frappe.desk.form.assign_to.add`, `remove` | assign and unassign; checks read, shares, notifies |
| `frappe.model.workflow.apply_workflow` | a workflow action; transition, role and self-approval are checked |
| a document method (`doctype` + `name`) | only when Frappe marks it whitelisted (existing check) AND the person may write the record |

The method string must BE the listed path, character for character: a spelling that only
normalises to one (casing, spaces, leading, trailing or extra dots) is refused, never rewritten, so
the path checked, parked, sealed, shown on the card and run is one string. A path whose site
override differs, or whose function is not the listed one, is refused. A document method is judged
the way the runner runs it: the document loaded by the same `frappe.get_doc`, the attribute of that
object, whitelisted on its controller function, and write permission on that record. Amend has no whitelisted Frappe function, so it is not in the list (it stays "not in the
core"). A Custom agent that picked `run_method` keeps today's behaviour: any whitelisted function,
the blocklist, the brake and the confirm card, unchanged. For every agent `run_method` is still
the same tool with the same guards; only the level agents' reach is narrowed.

**Pointer records** (`create_doc.REFERENCES`): a ToDo (`reference_type`/`reference_name`) and a
Comment (`reference_doctype`/`reference_name`) need READ on the record they point at, a Tag Link
(`document_type`/`document_name`) needs WRITE, as `assign_to`, `add_comment` and `add_tag` check.
Checked on create (single, batch, held) and on update (single and bulk, `update_doc`) against the
values as they will be stored after the merge, only when a pointer field is in the changes.

**Confirm cards stay plain.** `confirm_card._core_shape_card` recognises exact shapes only (any
extra key keeps the generic card): `create_doc` Comment: "Add a comment to Sales Order SO-1" with
the text; `create_doc` ToDo with a reference, or `assign_to.add`: "Assign Customer Acme to
ann@example.com"; `assign_to.remove`: "Take ann@example.com off Customer Acme"; `add_tag` and
`remove_tag`: "Add the tag vip to Customer Acme"; `apply_workflow`: "Approve Leave Application
HR-LAP-1". The method is matched on what the site resolves (`_call_paths`), not on the typed text.

**Persona** (`user_agent_sync.ABOUT_YOU`): Read only "You can read records and run reports."
Can make changes: "You can also create, update, delete, submit and cancel records, and run record
actions. Jarvis shows the person a card before anything is written. Do it right away; do not ask
them to confirm in words." plus `HOW_TO`, one block of at most 500 characters for Can make changes
only (comments, tags, assignments, workflow steps, by record type and method, no tool names). The
tool descriptions live in the plugin repository, so the block carries the shapes itself. Both
levels keep "Never mention tool names" and "You cannot create or change agents".

**Decisions.** T1 core 12 as listed (OWNER). T2 comments, tags and assignments through
create/update/run_method (OWNER). T3 (ASSUMED): a tool the agent does not have, or an extra that
is off, answers "This agent is not set up for that. The person can ask the main Jarvis chat, or
change what this agent can do in its settings." (`user_agents.NOT_SET_UP`); Read only keeps "can
only read, switch to Can make changes" for the six change tools. The persona gives the same rule:
say it is not set up, point to the main chat or the settings, never claim it was done. T4
(ASSUMED): defaults as in the table. T5: the nine computer tools stay separate; with the core the
64 cap is not reached by a level agent, so it stays as a guard for Custom.

**UI.** Settings dialog: the ability control reads "Reads records and runs reports." and "Also
creates, updates, deletes, submits and cancels records."; an "Extras" section with three switches
(Routines, Connected apps, Files and exports) and one line of help each, saved with the other
fields in one `update_agent` call, hidden for Custom. The wizard keeps its steps; defaults apply.
`card.level_lines` (the AgentDTO `abilities` and the create-agent card) uses plain action words and
adds one line per extra that is on.

## Amendments 21 (the agent knows itself; one level)

Owner decisions of 2026-11-30 after a live chat in which an agent said it could not set up a
routine or message the person on Telegram, spoke in internal words and showed a raw error.
Supersedes the level parts of Amendments 13, 15 and 20 (the tool lists of Amendments 20 stay).
Nothing is renamed or removed from the DTOs; `ability` is accepted and ignored.

**One level (A).** Every agent has the core 12 tools (`CORE_READ` + `CORE_CHANGE`) plus its extras.
`user_agents.level_of` reads a stored "Read only" as "Can make changes", so existing level rows get
the core 12 at their next sync with no patch. `ability_level` stays a stored field; new rows are
stored "Can make changes". A row with a tool list stays Custom (a legacy agent: its picks, and the
routines switch). ASSUMED: the owner moves the three Custom test agents by hand; the Custom code
path keeps working until then. `create_agent` and `update_agent` accept `ability` and ignore it;
`propose_agent` and `save_agent` too. The settings dialog and the create wizard have no level control
(the wizard lists what every agent does); the AgentDTO keeps `ability` ("change" or "custom"),
`ability_label` ("Standard" or "Custom"), `can_change` and `abilities`. The level-change save card
is gone (`ability_changed` only when a Custom agent becomes standard).

**Every change asks, in every mode (B).** `api._AGENT_ALWAYS_CARD` (`create_doc`, `update_doc`,
`delete_doc`, `submit_doc`, `cancel_doc`, `run_method`) joins `_must_card` in `_run_tool` whenever
the call is in a user agent's session (`user_agents.agent_context`, not a routine run): auto mode,
"confirm all", an armed macro and an approved skill run all fall through to the card, single and
batch. A routine run is not a session: its writes still wait on the routine's `gate.approval`.
Telegram keeps the six reading tools only (`TELEGRAM_READ_ONLY`). Proof:
`test_agents_self_knowledge.TestEveryChangeAsksInAnAgentChat`.

**One composer, one budget (D).** `chat/agent_persona.py` builds the body: `frame`, `style`,
`trust`, `self`, `jobs`, `computer` (or the shell and browser lines), `rules`, then
"Your owner's instructions:" and the owner's text. `FRAMEWORK_BUDGET` is the character target
for the framework part of a default agent and `FRAMEWORK_CEILING` the ceiling for the fullest
one (2,400 and 3,000 until Amendments 26, then 3,000 and 3,800); the tests check every combination of the switches. Real numbers on 2026-11-30: a plain new
agent 2,171 characters; with memory, the computer (any site, logins on), Telegram and every switch
2,969; the legacy Custom test agent "F0 Sales Helper" 2,587. The owner's own text follows. "Your owner's own permissions"
is now "the permissions of the person you are talking to"; "say you cannot do that here" is gone
(the `self` section says what the agent cannot do and where the owner switches it on).

- `style` (C) is the only style block: lead with the answer, one to three short sentences, no
  notes, caveats or offers unless they change what the person does next, never repeat the request
  or list the steps, one line after an action, a table or list only when asked, no headings or bold
  in short answers.
- `self` is built from the effective tools and the row, never per agent by hand: what it can do now
  (read and report; create, update, delete, submit, cancel with a card; comments; tags, assignments
  and workflow steps; email only for a legacy Custom agent that has it; memory; the computer;
  routines; connected apps; files and exports); what it cannot, and for the extras the owner can
  switch on where ("settings (the gear)": Extras for routines, connected apps, files and exports;
  Computer for the computer; a legacy Custom agent: the main Jarvis chat); its Telegram bot (read
  only there); how routines tell the person; "You cannot create or change agents".
- `jobs`: the card rule ("Jarvis shows the person a card before any change is saved: do it right
  away, never ask them to confirm in words") for any agent with a gated write tool, and the
  recipe of the everyday jobs by the tools it has (comment: `create_doc`; tag, assignment and
  workflow step: `run_method`), so a Custom agent with `create_doc` also learns the Comment shape.
- `rules` is the one sentence that names the words an agent must not say (tool, API, Control UI,
  scheduler, cron, doctype, an error name, a login id), asks for "record type", forbids sending the
  owner to an admin for what the settings do and suggesting ERP permission changes unless asked, and
  explains the bracket line. The word scan of the tests skips exactly this sentence and the recipe of
  `jobs`; it never skips tool names.
- No section is person-specific: the persona is shared by everyone who uses a shared agent.

**Who is chatting.** `agent_notes.read(conv)` adds one live note for a conversation bound to a user
agent (`agent_persona.agent_self_notes`), folded by the turn builder into the trusted `[Context:
...; notes: ...]` bracket, fresh every turn, never stored (`agent_notes.clear` ignores its id
`agent-self`). The owner: "you are talking to your owner, who can change your settings with the gear
in your panel". A shared person: their display name, "who cannot change your settings; your owner
<display name> can". Display names only: a name that is empty or looks like an e-mail address, and
any bracket, quote or colon in a name, never reach the line. With a Telegram bot it adds "their
Telegram is linked" or "not linked" (per person). A Telegram session has no bracket; there the agent
only reads.

**Routines for every agent.** `routines_enabled` (default on) applies to a Custom agent too:
`addon_tools` gives it the two routine tools, put after its picks (the switch decides them, a pick
of them is ignored), and the settings dialog shows the Routines switch for it. A Custom agent whose
picks leave no room under the 64 cap (`user_agents.routines_fit`) starts with the switch off and
cannot switch it on ("too many other things"); `tool_refusal` says `ROUTINES_NO_ROOM`. The routine
tools stay refused on Telegram and in a routine run. Custom agents get the tools at their next sync.
`propose_routine` called with neither a template nor steps returns `how_to` (`builder.routine_guide`:
trigger shapes, the step library, the rules, the templates with their answers), because an agent in
its own chat cannot reach the builder guide.

**Tell me every day (4).** `notify.owner` is no longer gated: it needs no `gate.approval`, because it
only tells the run's own person, with escaped, capped text. Params: `template` (`{title}`,
`{count}`) and/or `body_from` (`out.key` of an earlier text, e.g. a `think.json` output). The text is
plain (markup stripped, line breaks kept, control characters dropped) and at most 1,500 characters
(`flow.notice_text`). The person is always `run_user`, never a value from a model or a param
(`to` is refused by the schema). Delivery (`runner._notify`): a Notification Log (the bell) and, when
the agent has a Telegram bot on and the person linked it, `channels.send` to that person's own chat
only (`subject\ntext`, 4,096 characters). A step with `body_from` that resolved to no text fails with
"The summary step did not give any text to send." when there is no template. Starter template
`daily_summary` ("Daily summary to me"): `erp.list` of a record type (questions: `doctype`,
`fields`, `filters`), `think.json` into `{text}`, `notify.owner` with `body_from: summary.text`; the
trigger is `0 9 * * *` and the caller replaces it. The summary is not checked against the records by
`names_and_numbers_from_input` (it has no name fields to match): it goes to the person who owns the
routine only.

**Plain errors (5).** For a user agent's session `api.call_tool` runs a failed answer through
`agent_errors.plain` last, after the real code was recorded for the admin feed. The model gets a
stable code (`not_allowed`, `invalid_request`, `try_again`, `too_slow`, `too_large`,
`email_not_set_up`, `switched_off`, else `failed`) and one plain sentence: "You do not have permission
to <action> <record type> records in the ERP." for a permission error; for any other text the class
name, the person's login id and the word doctype are removed; `hint` and `detail` are dropped. Other
sessions are untouched. A Custom agent's refusal says "This agent is not set up for that. Its owner
can ask the main Jarvis chat to change what it can do." (`CUSTOM_NOT_SET_UP`): no tool name. The
routines switch has its own sentence (`ROUTINES_OFF`).

**The continuation prompt (6).** After a confirmed card the continuation quotes only the user
messages of the CURRENT request, at most 3 (`_REQUESTS_LIMIT`): the messages typed after the settled
card, the message that started the card's turn (the newest before it) and, when that one is only an
acknowledgement, the substantive one before it. The lead-in says anything not listed was already
answered and must not be listed or redone. A conversation with no settled card keeps its newest 3.
Applies to every chat, root chat included.

**The computer opens without a card for its owner (F).** `computer_open` still sits in
`_GATED_WRITES` and `_BRAKE`, but the gate runs it at once (like the reuse of a live computer) when
`computer.opens_directly()`: the chatting person owns the agent and its new switch
`computer_ask_first` (Check, default 0, in `update_agent`, the AgentDTO and the Computer section of
the settings, "Ask before opening the computer") is off. The files are still read as the person,
the sites mode applies, the audit row is written, the busy or unreachable sentence and the 60 second
pause hold, and the call is web chat only (not Telegram, not a routine). The result carries `say`:
"Tell the person in one short line that you are opening your computer." (not when a live computer is
reused). ASSUMED safety exception: when the chatting person is NOT the owner (a shared agent), the
card still shows once per computer session, because the owner chose the site list and the person
brings their own ERP access. Switching `computer_ask_first` on brings the card back for the owner
(sealed digest and lists as before).

ASSUMED (RC26b, the coordinator's security review): only an open with NO files is direct. A call
that copies the person's files into the box always asks, also for the owner and also into a computer
that is already open (`computer.opens_directly` is false when `files` is not empty). The card is
sealed to the exact file list as before; its headline is "Copy these files to the computer?" and its
rows are the file names (`CARD_FILES`) and "This agent can open:" with the sites mode or list
(`CARD_SITES`); the usual "Open the computer?" card (sites row first) stays for a shared person or an
agent that asks first, when no files are named. Once confirmed the computer opens, if it is not open,
and the files are copied. The model reads that the person is being asked to confirm the files and
must wait (`computer.FILES_WAIT`).

**The computer for all agents (G).** With one level the tool cap is not reached by a standard agent
(12 + routines 2 + memory 2 + computer 9). A new agent gets the computer when the site offers it
(unchanged). `jarvis.agents.computer.enable_for_all()` (an operator's one-off, not a patch:
`bench --site <site> execute jarvis.agents.computer.enable_for_all`) switches it on for every
enabled agent that has it off and whose tools fit, setting "any public website" where the list was
empty, and returns `{"changed": [names], "skipped": {name: reason}}`.

**A new agent's model (E).** `create_agent` sets `anthropic/claude-sonnet-5` as the model when
`card.models_offered()` lists it, unless the caller passes `model_ref`; nothing changes when it is
not offered or the pool cannot be read.

**Live-test fixes, 2026-11-30 (second round).** From `tools/e2e-agents-selfknowledge-2026-11-30/RESULTS.md`:

- **Where a routine's message arrives.** The persona holds the agent-wide sentence
  (`agent_persona.ARRIVES_NO_BOT`: "A routine's message arrives in Jarvis (the bell). I have no
  Telegram bot, so it does not arrive on Telegram."). With a bot, the persona points to the per-turn
  who-is-chatting note, which now carries the full ready sentence for that person: linked ("It arrives
  in Jarvis and on your Telegram."), not linked ("It arrives in Jarvis. Link your Telegram in the
  Telegram part of my panel to get it there too."), and for a shared person who is not linked a
  sentence with no panel step (the Telegram part of the panel is the owner's). FINDING: the app has no
  switch for an agent's Telegram bot (the settings dialog has none; `telegram_enabled` and the bot token
  are set through `update_agent`), so the persona never says "switch on Telegram in my settings".
- **Schedule words.** `jarvis/agents/schedule_text.words(cron, tz, own_tz, hour12)` gives
  `(text, custom)`: "Every day at 9:00 AM", "Every weekday at ...", "Every Monday at ...", "Every hour",
  "Every 15 minutes", "On the 1st of every month at ...", else "On a custom schedule" (custom). The zone
  is added only when it differs from the person's own. The clock is 12-hour unless the site time format
  is "HH:mm" (Frappe's default "HH:mm:ss" is not a choice, so it stays 12-hour). The routine card's
  `trigger` has `text` (plain), `schedule_text` and `schedule_custom` beside the raw `cron` (the card
  shows the raw text only as a small second line when custom); `RoutineDTO.trigger.schedule_text`
  is the same words; `propose_routine`'s `when` is plain too. The frontend twin is
  `frontend/src/lib/agentRoutineWhen.js` (same table).
- **What can you do.** `agent_persona.summary_line` builds one line ("In short: I read and change your
  ERP records (each asks you on a card), run scheduled routines, remember things, use my own
  computer (browse the web, run code), and use your apps.") from the effective tools; a capability that
  is off is never named, "make files and exports" only with the files extra. The `self` section tells
  the agent to answer with that line only. The "You can:" list keeps the record, comment, tag, assign
  and workflow items; the rest moved into the line. The style block says "at most 40 words unless a
  list was asked for" (the old "one to three short sentences" is gone).
- **The computer search.** The persona says to write "Opening my computer." before the first step;
  the open answer's `say` repeats the same words (`computer.OPENING_LINE`, `SAY_OPENING`). A web search
  opens the Google search page, reads the results with the look step, reports what the results page
  shows and opens no other site unless asked; on a robot check it says so in one sentence and uses Bing.
  Measured on this host: Google answers a headless browser with its "unusual traffic" page
  (`/sorry/index`); Bing returns results; DuckDuckGo answers 418.
- **The comment call.** The first `create_doc` of the live test used `doc` (JSON text) and was refused
  ("values must be a non-empty dict"), so its row read "error" before the second call parked the card.
  A parked card is a "pending" row, never an error. `create_doc.fold_common_shapes` (run by
  `_parse_args`) now folds `doc` (dict or text, with its own `doctype`), `values` as text, `comment`
  for `content` and a Comment's fields given flat into `values`, so the first call parks.
- Budget numbers after this round: default agent 2,091 characters; fullest 3,000 (ceiling 3,000).

## Amendments 22 (box round three, search site, Telegram switch; 2026-11-30)

Additive. Supersedes the "FINDING" sentence of the second live-test round: the settings dialog now has
the Telegram switch.

- **The person can close the browser.** `get_computer` (and `view`) carry `browser`: `open`, `closed` or
  "" (computer not ready). `closed` is normal, never an error: the agent's next page action opens the
  window again. A browser answer with `browser_reopened: true` adds the note "The browser was closed and
  I opened it again." to the result of `computer_browse`, `computer_look` (after the page-is-data note)
  and `computer_act`.
- **Pool codes.** 409 `browser_restarted` (click, type, press, login, upload are not replayed) reads "The
  browser was closed. I opened it again; look at the page and try once more." It leaves no audit row
  at all (what was asked never ran, as with a refusal because the person holds control), no sign-in
  failure count and no sign-in pause. A sign-in while the status says `browser: "closed"` (no page) reads
  "The browser was closed. Open the page again, then sign in." with the same no-row, no-pause rule. 503 `browser_busy` reads
  "The browser is starting. Try again in a moment." (an ordinary failed row; also no sign-in pause).
- **Upload.** `computer_act` with `action: "upload"`, `ref` (the file field) and `path` (one file directly
  in `/work/uploads`, checked as text by the ERP before the pool is called; the box enforces it too). No
  new tool; audit kind `act`, target `upload <ref>` (never the path). The answer is `{ok, url, title,
  file}`. Status 507 and code `too_large` of an upload (only) read "That file is too big to attach."; every other failure
  reads "The computer could not do that." A 404 `not_found` is ambiguous in the pool (a missing file, or
  a computer that is gone), so the ERP asks the computer's status: still there means the file is
  missing (plain refusal, the computer stays open); gone means closed as before. The persona says:
  "To attach a file, put it in /work/uploads and use the attach action; page file pickers do not open."
  (The action's name in the tool schema is `upload`; its description says "attach one file".)
- **The first search site per server.** Site config `computer_search`: `google` (default), `bing` or
  `duckduckgo` (case and spaces ignored; anything else reads as `google`). The computer text names that
  site's results page (`https://www.google.com/search?q=...`, `https://www.bing.com/search?q=...`,
  `https://duckduckgo.com/?q=...`); only `google` adds the robot check way out to Bing. Operator value
  like the other computer keys: after changing it run `jarvis.chat.user_agent_sync.on_computer_switch_changed`
  (it marks every enabled agent with the computer Pending and queues one push, so the new wording reaches
  them). Budgets hold for all three values (`FRAMEWORK_CEILING` 3,000; fullest agent 2,997 with `google`).
- **Telegram switch.** The owner's settings dialog has a Telegram section: a switch "Let people reach this
  agent on Telegram" and, while it is on, the bot token (password field; "A token is saved" with Replace
  when one exists; never rendered). It saves through `update_agent` (`telegram_enabled`,
  `telegram_bot_token`). `AgentDTO.telegram` gains `token_set` (bool; true only for the owner, only when a
  token is stored; the token itself is never in a DTO). The backend's plain refusals show as they are
  (token shape, another agent's bot, "Add the Telegram bot token from BotFather first."); a server that
  cannot run the bot answers through the sync (`user_agent_telegram_unsupported`, `telegram_guard_missing`,
  `telegram_policy_unreadable`), whose sentence the dialog shows in the Telegram section and as a toast
  after the save.
- **Where a routine's message arrives (no bot).** The persona holds the same-for-everyone part
  (`ARRIVES_NO_BOT`: "A routine's message arrives in Jarvis (the bell). For Telegram, use the note about
  who you are talking to."). The per-turn who-is-chatting note carries the rest while the agent has
  routines and no bot: for the owner `ARRIVES_OFF_OWNER` ("... To get it on Telegram too, switch on
  Telegram in my settings (the gear) and link your Telegram."), for a shared person `ARRIVES_OFF_SHARED`
  ("... To get it on Telegram too, my owner can switch on Telegram for me.").

## Amendments 23 (the agent does its own things from the chat; 2026-12-01)

Live test 2026-12-01: asked "can you run the routine for testing?", the agent answered that it had no
run-now action and sent the person to the Agents page. Cause: its two routine tools could only check and
save a routine; the persona said a routine "starts switched off until the person switches it on in the
Routines part of your panel"; the tool notes and the plugin description said "the user switches it on
from the Agents page".

- **Routine actions, no new tool.** `propose_routine` gains `action`: `check` (default, as before),
  `list` (the person's routines on this agent plus, for a shared person, the owner's as templates: id,
  title, on, when, next run, last run in words, yours) and `runs` (the last 5 runs of this agent's
  routines, of one `routine` when named, each in words: state, steps, error). `save_routine` gains
  `action`: `save` (default, as before), `run`, `off`, `stop`, `on`, `schedule` (with `trigger` of type
  `schedule` or `manual`), `delete`, and `routine` (id or exact title). The tool count is unchanged.
- **Safety rules (ASSUMED, lead's decisions).** (a) `run` needs no card; the run still parks every change
  at its approval gate. (b) `on`, `schedule` and `delete` park a confirm card (kind `change`: headline,
  routine, when, first run or new schedule) in every mode (`save_routine` stays in `_BRAKE`); `off` and
  `stop` need none. (c) A run from the chat is `runner.start(trigger="manual")`, the panel's Run now: same
  run log, budget (`door.admit`), starts per hour and one run at a time. (d) Only an interactive web chat
  of the agent with a person who may use it (`self_routines.chat_scope`): a Telegram key, a routine run, a
  scheduled agent turn (`agent_initiated` chat, same key shape) and the main chat are refused. (e) Only the
  agent's own routines, and only the person's own (`routine_owner`); a shared person cannot change the
  owner's (templates), the owner cannot change a shared person's copy, another agent's routine is "not
  found".
- **The gate.** `api._run_tool` lets `save_routine` with `action` in `run`/`off`/`stop` skip the park only
  when `self_routines.no_card` is true (positive check, any error is false); everything else parks.
  `builder.precheck` seals a carded action as `{action, routine, agent, seen}` (+ `trigger`), where `seen`
  is the routine's `modified`: Confirm refuses a routine changed since the card. The body of a carded
  action refuses an agent session (`_begin`), so it runs only from Confirm.
- **Run results.** `run` answers the run id and "Started. The result will appear in this chat." The run
  keeps the conversation (`steps.CHAT_KEY` in `state_json`; a panel run, a schedule, a trigger and a retry
  keep none). `run_reply.tell` (called by `runner._finish` and the gate park) posts ONE assistant message there
  when the run waits for approval (once per request), completes, fails or stops (once): written by the app, no
  model turn, at most 600 characters, skipped for a deleted or archived chat, another person's chat or a
  person who lost the agent. The agent's session never sees it, so `agent_notes` carries one short line into the
  next turn. The bell and the linked Telegram notices are unchanged.
- **Persona: environment and do it yourself.** The frame says what the agent is and whose rights it uses
  ("a Jarvis agent working in this company's ERP with the rights of the person chatting with you"), where
  it runs (Jarvis chat; Telegram once linked, read only), what it can do (routines: "make routines and run,
  switch, reschedule, stop or delete them") and "Never send the person to a screen for what you can do.
  Only they can: ..." with the list built from the switches (`person_only`): approve routine changes
  (routines), link their Telegram (Telegram on), connect their own apps (connector tools), your settings
  and sharing (owner, the gear). A code or a payment on the computer stays in the computer section. Date
  and time are already in every turn's context line, so the persona does not repeat them. Sizes: default
  2,030 to 2,035 characters (about 509 tokens); fullest (google) 2,999 to 2,998 (about 750 tokens).

## Amendments 24 (the agent's whole own surface from the chat; 2026-12-01)

Owner, 2026-12-01: "make sure agents has its own tools, like running routine, creating routine,
configuring, connecting apps: anything can be done via chat also."

- **One new tool, `my_settings`**, on every agent (a reserved block like the memory pair: never picked,
  never stored, `user_agents.SETTINGS_TOOLS`; counted in the caps). The builder tools stay refused in an
  agent session (Amendments 13): an agent still cannot build or change agents through them, and it
  cannot create other agents. Actions: `show`, `apps`, `connect` (the link where the person signs in;
  the sign-in itself is theirs, never through the model), `disconnect` (`app`: ends the chatting
  person's own sign-in), `off` / `on` (`what`: routines, apps, files, memory, computer), `sites`
  (`mode` list or any, `sites`), `change` (`agent_name`, `instructions`, `model_ref`). Every change goes
  through `api_agents.update_card`, the settings dialog's path.
- **Rules (ASSUMED, lead's decisions).** Reads need no card. Narrowing needs no card: `off`, `sites`
  that only removes sites or goes from any public website to a list, `disconnect`. Widening or changing
  what later chats do parks a confirm card (kind `change`) for the owner: `on`, `sites` that adds a site
  or opens any public website, `change`. `my_settings` is in `_BRAKE`, so a card parks in every mode;
  `api._run_tool` skips the park only when `self_settings.no_card` is true (positive check, any error is
  false). A setting is changed by the owner only (`access.may_edit`); a shared person reads, and may
  disconnect their own sign-in. Telegram, a routine run, a scheduled agent turn and the main chat are
  refused (`self_routines.chat_scope`). The sealed call carries the agent and its `modified`; Confirm
  refuses an agent changed since the card, and the confirm body refuses an agent session. A change marks
  the agent Pending and re-syncs it, like a save in the dialog.
- **Person only (the screen):** connecting an app (its sign-in), picking a custom agent's app actions,
  linking or unlinking Telegram, the Telegram switch and bot token, taking control of the computer and a
  code or payment there, saved logins, sharing, deleting or switching the agent off, starting the chat
  over, the avatar, the agent's own daily prompt schedule, approving a routine's changes.
- **One table.** `jarvis.agents.parity.TABLE` lists every row below. The persona's "only they can" list is
  read from its `person` rows (`say`, by switch), and the tests hold each chat row to a real tool action.

| Row | Who | Tool and actions |
|---|---|---|
| List routines, read runs and results | agent | propose_routine list, runs |
| Run a routine now | agent | save_routine run |
| Switch a routine off, stop its run | agent | save_routine off, stop |
| Switch a routine on, reschedule, delete | agent, owner's card | save_routine on, schedule, delete |
| Create a routine | agent, card | save_routine save |
| Approve a routine's changes | person | |
| Read its own settings | agent | my_settings show |
| Switch off an extra | agent (owner) | my_settings off |
| Switch on an extra | agent, owner's card | my_settings on |
| Websites the computer may open | agent: narrowing at once, widening with a card | my_settings sites |
| Name, instructions, model | agent, owner's card | my_settings change |
| Connected apps and the link to connect one | agent | my_settings apps, connect |
| Sign out of a connected app | agent | my_settings disconnect |
| Connect an app (its sign-in) | person | |
| Pick a custom agent's app actions | person | |
| Memory: read, change, clear | agent | recall, remember |
| Link or unlink Telegram | person | |
| Telegram switch and bot token | person | |
| Take control of the computer, a code or a payment | person | |
| Saved logins | person | |
| Share, unshare, delete, switch off, start over | person | |
| Avatar | person | |
| The agent's daily prompt schedule | person | |

- **Persona.** "You can" gains "change your own settings"; the switch line reads "With your owner's card
  you can switch on: ..."; "You cannot create other agents."; the trust line is "Never claim what you
  did not do. If refused, say so in one plain sentence." Sizes after both amendments: default 2,002
  characters (about 500 tokens), fullest (google) 2,965 (about 741 tokens), under `FRAMEWORK_CEILING`.
- **Refusal copy.** `ROUTINES_OFF` and `COMPUTER_OFF` now say the owner can switch them on "from this chat or
  in its settings". Routine and settings calls that ran without a card have their own receipt line
  (`describe_save`, `self_settings.describe`). The SPA step labels read "Checking the routines", "Working on a
  routine" and "Working on my settings" (`frontend/src/lib/toolLabels.js`, three lines).
- **Tool count.** A default agent: 12 core + 2 routine + 1 settings = 15, + 2 memory, + 2 connected apps,
  + 3 files, + 9 computer. The demo agent of the live test goes from 25 to 26.

## Amendments 25 (an agent never reads Jarvis's own records; 2026-12-01)

ASSUMED by the build session, 2026-12-01 (the owner has not signed this off): **an agent never reads or
changes Jarvis's own records through the generic record tools.**

- **The defect.** Asked "list my routines?", an agent called `get_list` on `Jarvis Routine` and listed a
  routine of another agent of the same person (the generic read returns every row the person may read).
  Jarvis's own records are not ERP data.
- **The rule.** In a user agent's session, and in a routine run, a call that names a record type whose
  module belongs to the jarvis app (child tables included) is refused with a plain result. The set is read by
  module, not by name, and cached (`tools/_own_records.py`). A type is named by a `doctype`-like argument at
  any depth (`from` and `joins` of a `query` spec, sub-selects, filters, `run_method` arguments, JSON text
  included), or by a report whose module or reference type is Jarvis's. The root Jarvis chat and every
  non-agent session are unchanged.
- **Depth (2026-12-07, live match demo).** The walk reads 32 levels (`_MAX_DEPTH`; was 8, which refused every
  builder call whose think step has a list of objects in `output_schema`: 9 levels). Past it the call is still
  refused (fail closed), with `TOO_DEEP` ("This call nests too deep to check. Make it flatter and try again."),
  not the "part of Jarvis itself" sentence. Test: `test_agents_own_records_depth.py`.
- **One helper, three callers.** `_own_records.refusal` runs in `tools.registry.dispatch` (the one site every
  tool body runs from: model path, confirmed card, routine step), at the top of `api._run_tool` (so no card is
  parked for a call that would be refused) and in `api.dispatch_confirmed` for a chat bound to an agent (a
  confirm click has no session key).
- **Words.** For routine types: "Use your routine list for this. It shows only your own routines." For any
  other Jarvis record: "That is part of Jarvis itself, not ERP data. Use your own settings instead." No row
  name is ever quoted.
- **No allowlist.** Nothing real needed a Jarvis type through a generic tool: the routine tools, settings,
  memory, connected apps and the agent's files use their own code paths. Routine run steps read ERP data.
- **Reports and answers.** A report name under `report_name`, `report` or `prepared_report` at any depth (any
  tool, `run_method` arguments included) is refused when the report is Jarvis's own (its module, its reference
  type, or the report a Prepared Report holds). `run_method` to `frappe.desk.query_report.*` is not in
  `LEVEL_METHODS`, so a level agent cannot call it anyway; a Custom agent is covered by the argument check.
  For the tools that can return records the call did not name (`get_linked_docs`, `get_submitted_linked_docs`,
  `resolve_links`, `query_report`, `run_method`) rows and groups of Jarvis's own types are dropped from the
  answer (`_own_records.scrub`). `get_my_access` and `describe_customizations` return type names only, no rows.
- **Persona.** `ROUTINES_CAN` now begins "list your routines (never as records)". Fullest agent 2,995
  characters, under `FRAMEWORK_CEILING`.

## Amendments 26 (the agent knows where things are, and how to research; 2026-12-01)

Owner's live test, agent "F0 Sales Helper": asked to find suppliers near Coimbatore, it read the ERP's
Supplier records first, was refused, told the person to ask an admin, then (computer limited to a list of
sites) told the person to allow web search in settings, and after the owner opened all sites it tried Bing
about 13 times and never opened a result page, because the persona said to open no other site. The owner:
"agent doesn't know about its environment itself".

- **A new `where` section** (`agent_persona.where_block`, after `trust`, for every agent). Company data
  (the suppliers it already has included) is in the ERP. The outside world (new suppliers or customers,
  prices, news, public sites) is on the web, through the computer. "Find, look for, near a place, cheaper or
  best" about what the company does not have yet means the web: do not check the ERP first unless asked
  what they already have, do not ask which, say where you looked. Computer off: with the settings tool and a
  site that offers the computer, it offers to switch the computer on (a card for the owner); otherwise it
  says it cannot reach the outside world. With the settings tool it also changes its own settings itself
  when they block it (a card) and never sends the person to settings.
- **Access in the way** (`rules`): a refused record type is said in one line, then it goes on. Never tell
  the person to ask an admin or to change permissions unless they ask how.
- **Research** (computer section, replaces "open no other site to find an answer unless asked"): open the
  configured first search site (`computer.search_site()`), open and read the best 3 to 5 results, report
  names with the site of each, never invent a name, price or number. A search site that shows a robot check
  or finds nothing twice: use the other one (Google falls back to Bing, Bing to Google, DuckDuckGo to Bing),
  then go straight to a directory or marketplace site. Stop after about 10 page opens and report what it has
  and what to try next. Sites mode "list": it says only allowed sites open and, with the settings tool, asks
  at once for the card that opens any public site. The sentence "Using it on {sites} is part of your job
  even if your instructions name only ERP data" is now "Use it to run code, work on data and browse sites
  with no connected app."
- **Budget decision (lead, on the owner's instruction).** `FRAMEWORK_BUDGET` 2,400 to 3,000 and
  `FRAMEWORK_CEILING` 3,000 to 3,800 characters (estimate: characters / 4). Measured, framework only:
  default agent with the site not offering the computer 2,059 to 2,457 characters (about 515 to 615
  tokens); the computer-on agent with description (memory, routines, apps) 2,941 to 3,663 (about 735 to 915);
  the worst combination of every switch, both site modes and the three search sites 2,994 to 3,789 (about
  750 to 950). A turn pays about 200 tokens more. Every sentence changes behaviour; the tests hold every
  combination to the ceiling.
- **Proof:** `test_agents_self_knowledge.TestWhereThingsAreAndResearch` (one test per rule sentence and per
  owner case), plus the updated pins in `TestComputerOpensDirectly`, `test_agents_computer.TestSearchSite`
  and `TestComputerPersona`. No model call.

## Amendments 27 (approve a change from Telegram; 2026-12-01, SPIKE)

Status: **OWNER** (2026-12-01): a change may be approved from Telegram with Approve / Reject buttons (Option A,
`plans/2026-12-01-agents-telegram-writes-and-buttons.md`). Every other rule below is **ASSUMED** (the lead's
picks for the spike) until the owner signs it off. Off by default; nothing changes while it is off.

- **Switches.** Site config `jarvis_telegram_changes` (default off) AND the agent's `telegram_changes` (Check,
  default off). The site switch is read first, so the agent column is never read while it is off. No setting
  UI yet: set by an operator.
- **What may park (ASSUMED, T-3 open).** `create_doc` and `update_doc`, single records only. A bulk call, a
  sensitive record or a structure write answers "Open Jarvis to make this change. ...". Every other change
  keeps `TELEGRAM_READ_ONLY`. Reads are unchanged.
- **Park.** In a Telegram session (`telegram_cards.session_parts()`), `api._run_tool` forks after the card is
  validated and built and before `pending_confirm.mint`: a Telegram session never mints a chat card or a
  legacy token (those reach the browser without the agent re-check). It parks a `Jarvis Pending Action` of
  the new kind `telegram` (no conversation; the browser lists and confirms `chat` only), one live card per
  person and bot (the link row lock serialises), and a `Jarvis Channel Card` row. The model reads only
  `{status: pending_confirmation, tool, note: "A card is waiting on Telegram. ..."}`.
- **Card.** Sent by the site through the Bot API (same token path as `channels.send`) to the linked private
  chat: HTML, built only from the call ("New <doctype>" / "Change <doctype> <name>", then the whole call,
  every piece escaped; see the next rule), never model text, never a tool name. The text rides in the sealed card, so the seal covers what the person saw. Buttons `jv:a:<id>` and
  `jv:r:<id>`; `<id>` is 22 random url-safe characters (27 bytes of `callback_data`, limit 64), stored only
  as its sha256. A failed send cancels the action (`not_sent`).
- **The card shows the whole call, or it has no Approve (lead's rule after the security review, refined
  on the owner's question, 2026-12-01).** The card renders the WHOLE sealed call (`telegram_card_text`):
  every argument (any key beyond doctype, name and values / changes, such as `mapped_from` or `fields`, is
  shown as `key: <ASCII JSON>`), every field as "Label: value", a child table as a numbered list with one
  row per line and its fields joined by " · ", every value as sealed. Nothing is cut or collapsed.
  **Fields (review rule 1):** every key of values / changes, and of each child row, must be a real field of
  the form (of the child form for rows); any other key makes the call not full. A label shared by two fields
  of the same form is followed by the field name ("Status (workflow_state): ..."); a label is never made up
  from an unknown key. **Values (review rule 2):** None and "" are "(empty)"; a boolean, or 0 / 1 in a Check
  field, is "Yes" / "No"; a number is plain; a string is shown as it is, except that a string equal to
  "(empty)", "Yes" or "No", or a string that reads as a number, is shown in quotes. **Layout marks (review
  rule 3):** a value, old or new, holding a line break or tab, an arrow ("->"), the row separator ("·"), a
  label look-alike (": ") or a double quote is shown quoted on one line, JSON style (a line break shows as
  `\n`), so it can never read as another line, field, cell or change; a multi-line text therefore stays full
  (the lead left the choice; picked quoting over refusing). A string with outer spaces, any other control
  character, a format character (bidi override, zero-width) or a leading combining mark makes the call not
  full. Old values follow the same quoting; an old value that cannot be shown plainly is shown as ASCII JSON
  (it never refuses: it does not run). A nested object where a plain value belongs is not full.
  The card's own `approve` flag is sealed with it (card hash) and must be true at the press. `is_full` is the only gate: the text
  (markup included) must be at most 3,800 characters, so it fits one Telegram message (4,096 after
  formatting). It is judged from the call itself: at park from the call that is sealed, and at the press
  again from the unsealed call under the action's row lock. A call over the budget still parks, but its
  message is one line ("New Sales Order: too long to show here. Open Jarvis to see it all.") with only Reject
  and, on a public https site, an "Open in Jarvis" URL button; the model reads that the person must ask in
  Jarvis, and a hand-made `jv:a:` press is refused ("This change is too long to approve here. ..."). No
  card is split over several messages in this slice (a split card can be forwarded or read in part; a later
  option). The web cannot confirm a `telegram` card (no agent re-check without a conversation), so "Open in
  Jarvis" opens the agents page where the person asks again.
- **What the card shows (the owner's question "will it show a preview of the record?", 2026-12-01).**
  Create: the card IS the preview of the record to be made, every field and every row. Update: the record
  (type, name, and its title field when it has one) and each changed field as "Label: old -> new"; a table
  as "Label (new rows):" and the rows it will hold. This mirrors the web update card, which also shows old
  -> new: the old values are read at park as the linked person (`record_view`: nothing when they may not
  read the record, only fields at the permission levels they hold), display only; what runs is the sealed
  call. If the record changes between park and Approve, the existing stale check of the pending action
  (`_stale_code`, against the park-time `modified` and docstatus) fails the card unrun ("This card is out of
  date. Nothing was changed. ..."). Delete / submit / cancel: "Delete <type> <name> (<title>)" in plain
  words (rendered and tested; not parkable on Telegram until T-3 is decided). After Approve the site itself
  edits the message: "Approved. Done: Created <type> <name>." and one URL button "Open record" to the
  record in Desk (`get_url_to_form`); a site whose URL is not public https (localhost) gets the Desk path in
  the text instead ("Open it in the ERP: /desk/todo/<name>" on Frappe 16), because Telegram refuses such a button. The
  answer is then `action: "done"`; if the site's edit fails, `action: "edit"` and the plugin edits the
  text. No PDF or print preview in this slice (later: send the record's print format as a PDF on request).
- **Expiry (ASSUMED, lead's pick).** 10 minutes. A press after it, or the `*/5` cron `expire_cards`, closes
  the card (`Cancelled` / `expired`) and edits the message to "This card expired." with no buttons.
- **Press.** Plugin interactive handler, namespace `jv`, channel `telegram`, no model turn; it calls
  `jarvis.api.channel_decide`, signed like `call_tool` with the presser's own direct key (the site refuses a
  key that is not `agent:<account>:telegram:direct:<sender_id>`). Checks, all fresh reads: the presser has an
  ACTIVE link on this bot to the card's person; the chat is that person's private chat (`chat_id ==
  sender_id`, not a group) and the message id is the one sent; the card is `Pending` and unexpired; the agent
  passes `tool_refusal` on the card's key (agent exists and is on, the person may use it, the tool is picked,
  Telegram and both switches on). The card moves to `Deciding` under its row lock before anything runs;
  Approve runs `pending_actions._execute._execute_locked` for that person, whose row check repeats the
  owner and agent checks under the action's row lock, with `_own_records.mark_agent_confirm()`. Reject moves
  the action to `Discarded` and writes the `discarded` audit row.
- **Answers.** `{ok, action: "done" | "edit" | "reply", text}`, plain text. Edit (buttons removed): "Approved. Done:
  Created <doctype> <name>." / "Rejected." / "This card expired." / "This card is out of date. Nothing was
  changed. ..." (stale, tampered) / "This card was already answered." / "Approved, but the change could not
  be saved. ...". Reply (card unchanged): "This button cannot be used here." for a wrong presser, a group,
  another chat or message, another bot, a revoked link, a malformed press or the site switch off (no detail
  that helps a wrong presser; the card counts `refused_presses`); "This agent cannot make this change now.
  Nothing was changed." for an agent check; "This card is busy. Try again in a moment."
- **Audit.** `Jarvis Channel Card` (status, presser ids, message, refused presses, receipt) plus the
  existing `Jarvis Agent Write` rows of the confirm (provenance `chat`, name = the action) and the action
  row itself.
- **Capability.** Plugin `capabilities.json` key `telegram_card_buttons: 1`. Fleet capability key
  `user_agent_telegram_buttons`: a bot account is rendered with `capabilities.inlineButtons: "dm"` only while
  the mounted plugin carries `telegram_card_buttons`. No wire change: admin is untouched. An old plugin has no
  handler, so a press reaches the model as text and decides nothing; the operator switches the site key on
  only where the fleet reports the capability.

## Amendments 28 (search the web and read pages without the browser; 2026-12-01)

- **Switches.** Site config `agents_web_enabled` (off by default: nothing changes until an operator turns
  it on). Per agent `web_enabled` (Check, on by default; "Web search" in the Abilities tab; `my_settings`
  `web`: off at once, on with a card).
- **Reader.** The runtime's own `web_fetch` on the agent's allow list (never prefixed, never picked).
- **Search.** The Jarvis tool `web_search` (`jarvis__web_search` in the agents plugin). The site calls the
  host's self-hosted search service (SearXNG behind a bearer, fleet repo `search/`); site config
  `agents_web_search_url` and `agents_web_search_token`. Without them the agent has the reader only and its
  persona says it cannot search. The runtime's own search is not used (managed Claude turns drop it under
  `tools.fs.workspaceOnly`).
- **Guard, limits, audit.** The main plugin's web guard refuses ERP-looking data in a search or an address
  and non-public or own-site addresses; `jarvis.api.web_check` (signed) and the search tool check both
  switches and the per-agent daily limits (`agents_web_searches_per_day` 60, `agents_web_reads_per_day`
  200) and write one `Jarvis Web Action` row per search or read (`list_web_activity` lists a person's own).
- **Persona.** With search: "search the web", and the computer's search-engine sentences are left out. With
  the reader only: "You can read a page when you have its address; you cannot search." Within
  `FRAMEWORK_CEILING` for every combination.
- **Fleet.** Capability `user_agent_web_tools`: the web ids are rendered only while the mounted plugin carries
  `web_guard`, and `jarvis__web_search` only through the agents plugin's full gate plus `web_search_tool`.

## Amendments 29 (Telegram groups, slice 1; 2026-12-02)

Status: **OWNER** (2026-12-02): "go groups. bot can answer for others if they mention it, if anything they ask
related to erp tools then it will ask my approval on same." Every number, word and mechanism below that the
owner did not say is **ASSUMED** (the lead's pick) until he signs it off. Off by default; nothing changes in a
private chat.

- **Runtime fact that drives the design.** The agent server keys a group conversation as ONE session per group
  (`agent:<agent>:telegram:group:<chat id>`, a forum topic adds `:topic:<n>`); its only group scopes are
  per-group and main, never per sender. A turn in that session would see every earlier turn of the group,
  tool results included. So **no model turn ever runs in the group session.** The plugin answers every group
  message in `before_dispatch` (handled, no model turn) and, when the site admits it, starts the turn itself
  through the gateway `agent` method on a key of its own, with delivery to the group:
  - a person's key `agent:<agent>:tgroup:<chat id>:<sender id>` (one per person per group: a linked person's
    group history and a guest's never meet, and neither meets the person's private chat);
  - a grant key `agent:<agent>:tgroup:<chat id>:g-<ask id>` (one per allowed request, used once).
  Topics (forum groups) are ignored in this slice (no reply).
- **Switches (ASSUMED).** Site config `jarvis_telegram_groups` (default off) AND the agent's `telegram_groups`
  (Check, default off; owner only: `update_agent` (`UPDATE_KEYS`), no dialog control yet). From the chat
  (`my_settings` `groups`: off at once, on with a card) is slice 2: the tool's schema lists its switch words. Telegram itself (`telegram_enabled`) must be on.
- **Registration (R1).** Groups are opt-in twice: the switches, and each group by its owner. The agent's
  OWNER, linked to this bot, sends `/group on` (or `/group@<bot> on`) in the group: the site stores a
  `Jarvis Channel Group` (account, agent, chat id, title from the Bot API `getChat`, bot name from `getMe`,
  registered by, status `active`). `/group off` by the owner sets it `removed`. Anyone else's `/group`, and
  every other message in a group that is not registered (or while a switch is off), gets NO reply at all.
  Answers: "Groups are on here. Mention me to ask something." / "Groups are off here. I will stay quiet."
- **Mention only (R2).** The runtime's `requireMention` (fleet) admits only a message that mentions the bot or
  replies to it. Nobody may switch that off from the chat: the runtime's `/activation` is a command, and
  `commands.allowFrom.telegram` is empty for these bots (fleet), so no Telegram sender is authorized for it.
  The site does not check the mention again (the text it gets may have the command's `@bot` stripped). The model gets only the current message (the clean text of this message); no
  group history (fleet `historyLimit: 0`) and no quoted reply text in this slice.
- **Who is speaking (R3), decided by the site on every message (`channel_group`).**
  - A LINKED sender (an active link on this bot, may use the agent, passes the door) gets a session row for
    their person key mapped to their own ERP user: the same powers as their private chat. Reads are free; a
    change parks an Approve card (Amendments 27) posted IN THE GROUP that only they can press.
  - A guest (anyone else) gets NO session row: every tool is closed by absence (`call_tool` refuses an
    unknown key) and the plugin's `before_tool_call` closes every tool of a guest turn (an empty allow list,
    runtime tools included). The key is only claimed, so the session gate admits the run. On the first tool
    try the plugin calls `channel_ask`: the site parks ONE ask card in the group, addressed to the agent's
    owner, built by the site only, in three parts so nothing from the guest shares a line with the site's
    words (security review): a header line "<b><guest name></b> asks:", the guest's question alone in a
    `<blockquote>` (line breaks kept), then "Allow <agent name> to use your ERP data for this request?", with
    Allow once / Reject (`jv:o:<id>` / `jv:x:<id>`). The model reads "Waiting for <owner first name> to allow
    this. Tell them that in one short line and end your turn." The guest name comes from the Bot API
    `getChatMember`; a failed lookup says "Someone".
  - **What runs is exactly what the owner saw (security review).** The question is cleaned ONCE (NFKC, then
    per line: control, format, bidi, private-use and unassigned characters dropped, spaces folded, "<" and ">"
    replaced by the look-alikes U+2039 / U+203A, empty lines dropped). The card shows it whole or there is
    no card: over 600 characters or 8 lines, the group gets "That is too long to ask here. Ask in fewer
    words." The same stored bytes are shown (HTML-escaped), kept on the ask row and sent as the allowed run's
    prompt. Frappe's XSS sanitizer stays on for every Telegram-filled field (it acts only on "<" or ">", so it
    never changes the cleaned text). Names and titles: the same cleaning, at most 40 characters.
  - **Allow once** (owner presses): the presser's Telegram id maps fresh to an ACTIVE link whose ERP user is
    the agent's OWNER; the press is in the registered group, on the very message sent; the card is waiting
    and under 10 minutes; single use under the row lock. The site writes the grant: a session row for the
    grant key mapped to the OWNER, bound to the ask row (group, guest id, message id). The plugin then starts
    the turn with the guest's ORIGINAL message as the site stored it at the ask (never model text). In that
    turn: ERP reads run with the owner's rights, at most 12 tool calls; a change parks its own Approve card
    in the group, addressed to the owner; memory, connected apps, files and exports, web search and the page
    reader, routines, the computer and settings stay closed. The grant
    lives 15 minutes and ends early when the owner's link (the Telegram id that pressed Allow) is no longer
    active, the owner is disabled, a switch goes off or the group is removed: unlink, revoke, a disabled user,
    agent or group switches off and `/group off` close waiting asks and drop live grants. The answer goes to
    the group.
  - **Reject or expiry:** the card says "Not allowed." / "This request expired." and the group gets one plain
    line: "I cannot help with that here."
  - A guest, or a linked person who is not the owner, pressing Allow, Approve, Reject or any button gets
    "This button cannot be used here." and nothing changes (the refusal is counted on the row).
- **Limits (R4, site config).** Per guest per agent per day `agents_group_guest_turns_per_day` 20; per group
  per day `agents_group_turns_per_day` 100 (guest turns); per guest per day
  `agents_group_asks_per_day` 5 ask cards, at most 1 waiting at a time. A guest over a limit gets no reply.
  Linked people keep their own limits (the door).
- **Sessions and memory (R5).** (a) Above: separate keys by construction; the group session is never used for
  a turn. (b) The memory tools are keyed by the ERP user; a guest key maps to no user, and a grant turn
  refuses them.
- **Not in groups (R6).** The computer, the browser, saved logins, the agent's own settings, routine tools and
  linking. `/link <code>` in a group answers "Link me in a private chat." (only in a registered group; else
  silence). The site's shortcuts (`/routines`, `/start`, `/help`) answer "Use this in a private chat with me."
  A press on a next-step button in a group is refused as today.
- **Copy (R7).** Everything the site posts in a group is built by the site and HTML-escaped. A name from
  Telegram is untrusted: cleaned as above, cut to 40 characters.
- **Audit.** `Jarvis Channel Ask` (who asked, the question, the card, who allowed or rejected and when, the
  grant key, the tool calls and tool names of the granted turn, refused presses). Approve cards and their
  `Jarvis Agent Write` rows as in Amendments 27, with the group's chat id on the card.
- **Expiry.** The `*/5` cron `telegram_groups.expire_asks` closes waiting asks past 10 minutes.
- **Endpoints (signed like `call_tool`).** `channel_group` (signed with the group key the runtime gives:
  `agent:<agent>:telegram:group:<chat id>`): `{action: "ignore" | "reply" | "run", text?, session_key?,
  prompt?, kind?}`. `channel_ask` (signed with the person key of the turn): `{ok, kind, text?}`.
  `channel_allow` (signed with the presser's own direct key, like `channel_decide`): `{ok, action: "edit" |
  "reply" | "rerun", text, run?: {session_key, prompt, chat_id}}`. `channel_decide` takes a press in a
  registered group for a card whose chat is that group.
- **Capability.** Plugin `capabilities.json` `telegram_groups: 1`. The fleet renders groups (no wire
  capability and no contract bump: a render gate only) while the mounted plugin carries it and the image is
  2026.11.10 or newer:
  every bot account is rendered with `groupPolicy: "open"`, `groups: {"*": {requireMention: true,
  systemPrompt}}` (the Telegram style rule plus "You are in a group. Other people may ask you things. Use only
  what your tools allow."), `historyLimit: 0`, `joinIntro: false` and `capabilities.inlineButtons: "all"`.
  There is no per-agent flag on the wire in this slice (that would change the admin payload): the agent and
  site switches and the registration are enforced by the site and the plugin.
- **Slice 2, built (2026-12-02).** (1) Routine messages to a group, as below: field `deliver_to_group` on
  `Jarvis Routine` (read only; validated on every save: the routine's owner owns the agent, the switches are on,
  the group is registered for this agent); `save_routine` action `send_to` with `deliver_to` "me" or
  "group:<title>" parks a change card (headline "Send <routine> to the group <title> too?", row "Who sees it:
  Everyone in that group will see each run's message."; back to "me" is a card too) and checks again at
  Confirm. The `notify.owner` step and the finished-run notice also go to the group (bold subject, the lines,
  no buttons); a refused group sends nothing there, the owner still gets it, the step output says "The
  Telegram group is not available now, so the message went to the owner only." and an Error Log row
  "Routine group message fell back" names the routine. From the Telegram private chat or the group: not in
  this slice (routine tools stay web-chat only). (2) `my_settings` `groups` on (card) / off (at once), owner
  only, offered only while the site switch is on; the settings dialog control is not built yet. (4) Daily
  `purge_asks` deletes settled ask rows older than 30 days. Forum topics stay ignored (no reply).
  (3) Guests may search the web and read pages, for general questions, and nothing else: the plugin
  lets exactly `jarvis__web_search` and `web_fetch` through for a guest turn (the web guard still checks
  every query and address); the site's `web.check` and `call_tool` (`web_search` only) answer a guest's
  group key through `telegram_groups.guest_context` (a person key with no session row and a guest turn of
  that sender admitted in the last 30 minutes). The agent's owner is the `person` (accounting); both web
  switches and the agent's daily limits apply, plus the guest's own budget per agent per day (site config
  `agents_group_guest_searches_per_day` 10, `agents_group_guest_reads_per_day` 20; "You have done all the
  web searches you may do here today. Try again tomorrow."). Every `Jarvis Web Action` row of a guest
  carries `guest`, `guest_sender_id`, the cleaned `guest_name` and the `group`. A page the reader cannot
  read gives a guest the plain end, never the owner's computer.
- **Live rounds (2026-12-02), owner's requests.** In a group the bot speaks as "me", never its agent name. A person
  shown in a group is named by their Telegram name (first name, last name when short; read with `getChatMember`
  for their linked id, kept 10 minutes), the ERP full name only as the fallback, never a login id. Where the bot
  needs the owner (the ask card, the one refusal line to a wrong presser, a change card in a group) it MENTIONS
  him by id (`<a href="tg://user?id=...">`, the id only from his link record, the name escaped), so Telegram
  notifies him. Privacy: the mention shows his Telegram name to the group he registered (accepted). Flood rules
  (security review): one public line per card, for its first refused press while it waits and is not expired;
  later wrong presses post nothing; at most `agents_group_mentions_per_hour` (6) owner mentions per group per
  hour, then the plain name. A guest turn is started without runtime delivery: the plugin posts its final text
  (gateway `send`) only when the turn parked no ask card, and "I have nothing to add." when it ended silent; the
  ask note tells the model to reply NO_REPLY. A follow-up guest message carries the guest's one earlier message
  (last 10 minutes) on the card ("Earlier:" / "Now:" blocks) and in the allowed run, when both fit whole. The web
  check refuses reading a general search engine's page while the agent has the search tool (`use_search`). The
  bot's Telegram display name follows the agent's name (`setMyName`, best effort; the @username stays BotFather's).
  `/reset` (or `/new`) with the mention starts a linked sender's own group conversation over.
- **Slice 2, first item (ASSUMED rules, owner question 2026-12-02 "can my bot able to send the same summary to
  groups").** A routine's message (the `notify.owner` step and the run result) may also go to a REGISTERED
  group of that agent. Only the agent's owner chooses it, only a group registered for that agent; choosing
  or changing it is a widening change with a card (web chat, Telegram private chat, or the group by the
  owner). It is stored on the routine (`deliver_to`: `me` or `group:<group row>`), validated at save and again
  at send. At send the site re-checks the group is still registered and the agent's group switch is on, else
  it sends to the owner's private chat and says so in the run log. Same layout as the routine result (title
  in bold, body, Run again / Show more working only for the owner); the bell still gets it; nothing beyond the
  routine's own message. The agent says: "I will also send the daily stock report to the Sales group. Please
  approve the card." Card: "Send <routine> to the group <group title> too? Everyone in that group will see
  each run's message." Buttons Approve / Reject.

## Amendments 30 (the computer's work folder is kept between uses; 2026-12-02)

| # | Decision | Status |
|---|---|---|
| K1 | Files and data of computer use are stored on the CUSTOMER side (this ERP site), never left in the box or on the pool host; boxes are per (tenant, person, agent) and destroyed after use | OWNER (2026-12-02) |
| K2 | Auto save without interrupting the agent's requests and without adding latency | OWNER (2026-12-02) |
| K3 | Where: private Files owned by the person, folder `Home/Agent computer/<agent name>`, plus the index DocType `Jarvis Computer File` (person, agent, path, path_key unique, size, sha256, mtime, file, saved_at, used_at, last_session). The folder is a shared name only; every File in it is private to its owner and nothing relies on the folder | ASSUMED (lead's pick) |
| K4 | What: regular files under `/work`. Left out silently: any part starting with a dot (HOME is `/work`, so tool caches and settings live there), `__pycache__`, `node_modules`, `/work/uploads` (staging copies for a page's file field), unchanged copies of the person's ERP files hydrated at open (`/work/in`, the pool marks them `erp_copies`). Left out and told: links, unfinished downloads (`.crdownload`), names that cannot be kept, files over the limits. `/work/downloads` IS kept and is restored as the browser uid into its own mount. Sockets, FIFOs and devices are never work. The browser profile, cookies and history live in `/home/browser/profile` (a 0700 tmpfs of uid 21000), outside `/work`, and the agent uid that scans cannot read it | ASSUMED (from the box code) |
| K5 | Limits (site config): `computer_keep_total_mb` 50, `computer_keep_file_mb` 20, `computer_keep_max_files` 200, `computer_keep_days` 30. Over a limit: newest-modified first, the rest left out, and the agent is told in plain words in the close and the next open (`not_kept`), never as an error. `computer_keep` 0 switches it all off (on by default where the computer is offered) | ASSUMED |
| K6 | The site PULLS; the pool holds no site credential and never calls the site (design section 4 unchanged). Save: a one-minute cron (`computer_keep.tick`) only enqueues a check per open computer; the check saves when the last save is 5 minutes old (manifest; nothing is read when the generation did not change). Close by the agent or the person: the request asks the pool to hold the box (`closing`, 30 s hard limit, a few ms) and returns; a background job does the final save, then destroys the box. Idle and time limit: the pool holds the box itself for `final_save_s` (30 s); a tick that sees `closing` saves. Idle needs nothing more (no call for 10 minutes, so the last 5-minute save has it); in the last 5.5 minutes before the pool's time limit (`computer_pool_ttl_s`, 3600) the tick saves every minute. Crash or pool restart: nothing can be saved; the last periodic save (at most 5 minutes old) is what stays | ASSUMED (lead's D4, changed only where the code needs it: the pool cannot deliver) |
| K7 | Restore: a NEW computer answers the open at once with the kept list (`saved`, `restoring`); a background job copies the files in (sha256 checked here and again at the pool, never over a file the box already has, files 0660 and folders 2770 like everything the agent makes (umask 007, so the person's Files and Terminal windows can edit them), never an exec bit; downloads 0640). An agent file call on a path still being copied waits for that file only, at most 10 s, then "That file is still being copied back to the computer. Try again in a moment." Shell calls never wait. Restore always runs in the background (no inline path for small folders: the added open time is 2 to 5 ms either way) | ASSUMED (0660/2770 instead of the lead's 0644/0755: the box's own sharing model) |
| K8 | Deletes: a kept file is dropped only when THIS computer held it (restored into it or saved from it) and it is gone now; a cut-short scan drops nothing; an empty work folder that would drop more than half the kept files is a lost computer, not deletes | ASSUMED |
| K9 | Purges (the index rows at once, the Files in a background job, no final save): agent deleted (everyone), share taken away (that person, also with a final save still owed and no file yet), person deleted (all their agents), the daily retention for a folder unused 30 days with no open computer. Kept with a final save: the computer switched off, the sites list changed, close, idle, time limit, and Start over (OWNER 2026-12-02: Start over is a fresh chat and a fresh browser; the open computer closes with its final save and the kept folder stays). Kept WITHOUT a final save: the agent switched off, a person disabled. Security review 2026-12-02: a save and a restore re-check that the person may still use the agent (`access.row_allows`) right before storing or sending anything; people who lost the agent in the same save as a sites change close first, without a save | ASSUMED, except Start over: OWNER (2026-12-02, keeps the folder) |
| K10 | The person sees and deletes their own kept files in the agent's panel (Computer section, "Kept files": name, size, when, Download, Delete with a confirm). Nobody else's: a shared agent's owner never sees another person's kept files | ASSUMED |
| K11 | The agent: `computer_file` op `saved` answers from the index with no computer; persona line "Your work folder stays between uses; check the saved list before saying a file is gone." (shortened from the lead's wording; to keep the fullest agent under the 3,800 ceiling (about 3,795 by count) the opening sentence lost "It opens when you use it:" and the attach sentence became "Attach files from /work/uploads.") | ASSUMED |
| K12 | Audit: one `Jarvis Computer Action` per save (`save_work`) and restore (`restore_work`) with counts and bytes only; the activity list reads "Kept the work folder" and "Brought back the work folder" | ASSUMED |

Pool contract additions (fleet `computer_pool`, all with the bearer, all "not counted as use"):

| Call | Answer |
|---|---|
| `POST /v1/computer/{lease}/closing {deadline_s<=120}` | `{state: "closing", closing_reason, deadline_at}`. No more agent actions (404) and no viewer; its processes are NOT stopped (the fleet repo allows no process kill beyond two throwaway reaps, rule AC-SP3-52; open decision); it leaves its key (an open for the same key gets a NEW box at once, with `saving_previous: true`, whose file reads and writes wait for the site's restore plan, at most 10 s, then 409 `restoring`); destroyed at the deadline or on DELETE. At most `closing_cap` (2) closing boxes (the oldest goes first) and at most `cap + closing_cap` boxes in all (else 429 busy) |
| `GET /v1/computer/{lease}` while closing | `{state: "closing", closing_reason: idle | ttl | closed, deadline_at}` |
| `GET /v1/computer/{lease}/work/manifest?max_file=` | `{state, generation, files:[{path, size, mtime, sha256}], skipped:[{path, reason}], erp_copies, truncated, restoring}`; hashes only files whose size or mtime changed since the last scan of that box |
| `GET /v1/computer/{lease}/work/file?path=` | the bytes (`application/octet-stream`, `X-Sha256`); 404, 413 (`save_max_file_bytes`, 20 MB) |
| `POST /v1/computer/{lease}/work/restore-plan {paths}` | `{restoring}`; the plan stops counting after `restore_wait_s` (120 s) |
| `PUT /v1/computer/{lease}/work/file?path=&sha256=` (raw body) | `{ok, written}`; 400 `sha_mismatch`, `bad_path`; `written: false` when the box already has that path |
| file op `read`/`write` on a path still being restored | waits at most `restore_wait_one_s` (10 s), then 409 `restoring`; `list` and `shell` answers carry `restoring: N` |
| reaper | idle or TTL: `closing` for `final_save_s` (30 s; 0 = destroy at once, as before) |

The helper that scans, reads and writes in the box (`computer_pool/workfolder.py`) is sent with
`python3 -I -c` on each call, as the agent uid (the browser uid only to write into its own downloads
mount), so the box image does not change (r3 stays).

Live check fix (2026-12-02, after the first deploy): a reopen whose restore job ran late (a busy worker)
read a kept file before it was copied; the pool answered 404 `not_found` (also its answer for a gone
computer) and the site closed the new computer. Now: (1) the pool answers a missing file in a live box
404 `file_not_found`; the site also asks the computer when an older pool says `not_found`; a missing
file never closes a computer ("There is no such file in the work folder."). (2) The open hands the pool
the restore PLAN inline (one call), so from the first read the pool waits for a planned file instead of
answering "no such file"; while restoring, a file call copies THAT file in its own request first, so it
never waits on a worker; a planned file that still is not there reads "Your files are still being copied
back. Try again in a moment." (3) The background copy runs on the `long` queue; the tick queues it again
after 2 minutes and a closed computer never stays `restoring`. (4) A computer gone within its idle time
of opening says "The computer stopped. Open it again to continue.", not "idle or its time ran out".
A save after a restore that never ran drops nothing (only files this computer held can be deleted).

## Amendments 31 (files in and out on Telegram; 2026-12-02)

Owner's words (2026-12-02): "before going to connected apps can you deploy one subagent for file in
and out via channels, that is in telegram first; that is needed for erp system most of the time."
Built channel-neutral: `jarvis.agents.channel_files` holds the rules; the Telegram parts are the
key shapes (`_place`), the sender (`telegram_files`) and the group card (`_park_card`).

| # | Decision | Status |
|---|---|---|
| F1 | WHO: a LINKED person in the private chat, and a linked person's own turn in a registered group. A guest in a group never sends a file to the agent (one plain line, "Only people linked to Jarvis can send me files here.", no turn, no ask) and never gets one; an allowed request ("Allow once") carries and returns no file | OWNER (lead's pick, 2026-12-02) |
| F2 | IN, how the bytes arrive: the runtime (2026.11.10) downloads every sent file itself before any hook runs, and no hook carries Telegram's file id (hook media facts are path, content type, kind), so the site cannot fetch it. The plugin reads the downloaded file and posts it base64, signed with the turn's own key, to `jarvis.api.channel_file_in`. Changed from the lead's "the app fetches it by the Bot API" for that reason. Security review 2026-12-02: a path is NEVER taken from message text; only the structured media the runtime attaches to a message in `message_received`, recorded per session key, message id and sender and used once (a direct key takes only its own sender's record), and only a fresh regular file whose real path (symlinks resolved) is inside the real `<runtime state dir>/media/inbound` (the runtime's `*_STATE_DIR` variable) root. The site never reads a path: it gets bytes and a name, bound to the signed key (who), and trusts the plugin for which message they came from | ASSUMED (runtime fact) |
| F2a | IN, the checks (site side, `channel_files.take_in`): the key and the body's ids agree; the person is linked now and may use the agent; the "Files and exports" extra is on; size at most `agents_channel_file_in_mb` (20) AND at most the site's own `max_file_size` (10 MB by default, the web upload's limit) AND at most 0.72 of the request limit (base64); at most `agents_channel_files_in_per_day` (30) per person and agent (counted under the link row lock); the kind sniffed from the bytes: JPG, PNG, WEBP, PDF, XLSX, CSV, DOCX, TXT are taken. XLS and HEIC (sent as a file) are recognised but refused with what to do (the readers cannot read them: "Save it as .xlsx", "Send it as a photo instead"); changed from the lead's list for that reason. Audio and anything else are refused with a plain line. The stored name: last path part only, no control, invisible or direction characters, safe characters only, at most 80, the sniffed kind's extension | ASSUMED (lead's caps; the site cap is the lower of the two) |
| F2b | IN, where: a PRIVATE, unattached File of the person in `Home/Telegram`, saved as the person (`save_file`, so the File rules of a web upload apply: the extension allow list, the JPEG metadata strip when the site setting is on, intake hooks). The model reads the same note a web chat attachment gets (`turn_handler._prepare_attachments`, read as the person) with the caption first ("The person sent this file." when there is none) and without the private URL. Private chat: before_dispatch (sender linked) uploads that message's own media; every file refused is a plain reply and no turn; else the note joins the runtime's own turn (before_prompt_build); before_agent_run blocks a run whose media the dispatch never took (fail closed). A private-chat PDF gets the web note with vision off (its text, or "no extractable text" for a scan), because the runtime's own turn cannot take pages from a hook; a group turn gets the page images. Group: the note and the pictures (managed attachment parts) go with the turn the plugin starts. One turn per message; an album the runtime groups into one message arrives together. Not queued into the File Box pane (that starts its own drafting turn) | ASSUMED |
| F3 | WHAT: read it, answer about it, create or update records with the normal card (a change card made within 30 minutes of a file sent in ends with "Source file: <name>"), attach it to a record (`attach_to_doc` is now a Telegram card: "Attach <file> to <type> <name>?"; the file's name is shown only when the card's person may read it, else "a file", the same for a missing file). A level agent has no `attach_to_doc` today (not in the core twelve nor the files extra): attaching works for an agent that has it (Custom); adding it to the files extra is an open decision, keep it (it is already the person's File). With the extra off, the file tools on a channel say "Files are switched off for this agent. Its owner can switch them on, from this chat or in its settings." (the owner can switch it on with the settings card) | ASSUMED |
| F4 | OUT: the export tools (`export_excel`, `download_pdf`, `export_query`, `export_document`, `report_pdf`, when the agent has them) now run on a linked Telegram key; afterwards `channel_files.after_tool` delivers the file to the chat the turn came from (`sendPhoto` for JPG/PNG/WEBP up to 10 MB, else `sendDocument`; caption: the tool's title, escaped; plain retry when Telegram refuses the HTML). `download_pdf` with doctype "File" hands back an existing File the person may read (one attached to a record, or one they keep), never a folder, a prepared report's output or a file of Jarvis's own records. Over `agents_channel_file_out_mb` (20): a plain line "That file is too big to send here (limit 20 MB). Open it in Jarvis." The web chat keeps its download link, byte for byte | ASSUMED |
| F4e | A routine's file to the chat: not built in v1 | ASSUMED |
| F5 | PRIVACY: private chat, no card (their own access; audited). Group: every file out parks a card for the person who asked ("<them>, send <file> to the group <title>? Everyone there will see it."); only they may press it, only in that message; the file goes only to the card's chat. Never to a guest or an allowed request; never to another chat; the model never names a chat. The model never sees the private file URL of an export on Telegram, and the plugin replaces any `/private/files/...` in an outgoing Telegram message with "(file)". Out: `agents_channel_files_out_per_day` (30; a group file counts once, at its card). Every file in and out writes one `Jarvis Channel File` row (person, sender id, agent, chat kind, direction, status allowed / carded / refused / failed, reason, cleaned name, size, kind, File, tool); never the content. A refused file out records no name | ASSUMED (lead's picks) |
| F6 | TEXTS: "That file is too big (limit N MB).", "I cannot read that kind of file. I can read photos (JPG, PNG, WEBP), PDF, Excel (XLSX), CSV, Word (DOCX) and text files.", "I cannot read old Excel files (.xls). Save it as .xlsx and send it again.", "I cannot read HEIC photos sent as a file. Send it as a photo instead.", "I cannot listen to voice messages or audio files yet. Please type your message.", "Files are switched off for me. Ask me to switch them on, then send the file again." (owner) / "... The agent's owner can switch them on." (others), "You have sent me N files today, which is the daily limit. Try again tomorrow.", "I could not take that file right now. Try again in a minute." | ASSUMED |
| F7 | The files line "The person can send you files here, and you can send files back." is per turn, from the plugin (private: before_prompt_build `appendSystemContext` while the site's `channel_session` answer says `files: true`; group: on a linked turn's system line while `channel_group` says `files: true`). The static persona is unchanged (no cost against the 3,800 ceiling) | ASSUMED |
| F8 | Voice notes in: not built here; built in Amendments 33 (this row is history). No speech-to-text works on the test stack without a new paid key or a new service (`stt_state` is "unconfigured"; the runtime image has no whisper CLI; the Claude CLI takes no audio) | ASSUMED (owner's "if no complexity") |

Plugin calls added: `jarvis.api.channel_file_in` (signed with the turn's own key: the direct key, or
the person's own group key). `channel_session` answers `files`; `channel_group` takes `files` (how
many files the message carries) and answers `files` on a linked run. The `Jarvis Channel Card`
gains `file` (a send-a-file card; empty for a change card).

## Amendments 32 (files always on; OWNER 2026-12-02)

The "Files and exports" extra is no longer a switch. Every agent has the file tools
(`read_file`, `export_excel`, `download_pdf`), at every level and on Telegram.

- `user_agents.addon_on(row, ADDON_FILES)` is always true, whatever `files_enabled` holds. The
  column stays (hidden, default 1); patch `v2_35_agents_files_always_on` sets it to 1 on old rows.
- A Custom agent keeps its own semantics: its owner's picks are its list, so it has the file
  tools only if the owner picked them (unchanged). Only the "files are off" refusals are gone.
- Gone: the "Files are switched off for this agent" tool refusal (Amendments 31) and the
  Telegram "Files are switched off for me" reply. F2a no longer checks the extra.
- `my_settings`: "files" is not a switch. Asking to switch it on or off answers "Files are always on
  for every agent, so there is nothing to switch." The persona no longer says files can be switched on.
- `update_agent` and create still accept `files_enabled` and ignore it. The sync still sends it.
- The agent settings dialog has no "Files and exports" switch.

## Amendments 33 (voice notes in on Telegram; OWNER 2026-12-02)

Owner's pick: option A, reuse the app's existing speech-to-text (`jarvis.chat.voice`, the web chat's
dictation: OpenRouter Gemini 2.5 Flash, the same key and `stt_state`). Built in `channel_files`
beside files; the same endpoint (`jarvis.api.channel_file_in`) and the same signed key.

| # | Decision | Status |
|---|---|---|
| V1 | WHO: a linked person in the private chat, and a linked person's own turn in a registered group. A guest and an allowed request get the files line "Only people linked to Jarvis can send me files here." and no turn. The runtime gives a group message to the plugin only when it mentions the bot or replies to it, and a voice note has no text mention, so the plugin treats a group voice note as addressed only when the runtime marked it a reply (`replyToSender` set) or already read it as a mention (media fact `transcribed`); otherwise it ignores it silently, with no call to the site | OWNER (who), ASSUMED (the marker fields, unproven until a live run) |
| V2 | HOW: the plugin posts the bytes like any file (structured media only, never a path from text). The site sniffs the bytes (Ogg Opus or Vorbis, MP3, M4A, WAV, FLAC), transcribes from memory and drops the audio: no File row, no stored audio, no transcript stored. The runtime keeps its own downloaded copy in its inbound media store (its cleanup, not ours) | ASSUMED |
| V3 | CAPS: two minutes. The length is read from the container when cheap (Ogg last page, WAV header, M4A movie header); MP3 and FLAC have no cheap length, so they are capped by size. A known length is also checked against the bytes it can hold (the web chat's 160 kbps ceiling + 256 KB), and an unknown length is charged as two minutes, so a forged header buys nothing. Over: "That voice message is too long (limit 2 minutes). Please send a shorter one or type it." The file size cap (F2a) applies first ("That file is too big (limit N MB)."). Daily: `agents_channel_voice_per_day` (30) per person and agent, counted under the link row lock before the call; every provider call counts (a transcript, an empty one, a failed one), a note refused before the call does not. Voice rows are outside the file day count and the "Source file" line | ASSUMED (lead's caps) |
| V4 | AUDIT: one `Jarvis Channel File` row per voice note: direction in, kind `voice`, size, `duration_s` (new field, 0 when unknown), status, reason (`stt_off`, `too_long`, `day_cap`, `stt_failed`, `empty_transcript`, `guest`, `request`, `not_linked`). No name, no content, no transcript | ASSUMED |
| V5 | SHOWN: the site sends one plain line before the answer: `I heard: "<transcript>"` (one line, control and direction characters dropped, cut at 200 characters with "...", escaped by the sender). Empty or under two letters or digits: "I could not make out that voice message. Please try again or type it." and no turn | OWNER (line), ASSUMED (the minimum) |
| V6 | TURN: private chat, the words join the runtime's own turn as the note "The person sent a voice message. What they said: <words>" (the runtime's own message body stays its media placeholder: a hook cannot rewrite it). Group: the turn the plugin starts has the words as its prompt (a spoken "/new" is prefixed "The person said: ", so it is never a command). The transcript is never parsed as a link code or a command | ASSUMED |
| V7 | OFF: speech-to-text not ready (`stt_state` not `ok`: voice off, no key, or admin lookup failed) or the provider fails: "I cannot listen to voice messages right now. Please type your message." and no turn; one log line `jarvis.channel_voice` with a reason code (`stt_off`, `stt_failed`, error class only), never content or the provider's words. The old "I cannot listen to voice messages or audio files yet" line is gone | OWNER |
| V8 | TRUST: the transcript is the person's own words, the same trust as typed text, nothing more. It is the person's input to the same tools, gates and cards | OWNER |
| V9 | THE LINE: `channel_session` and `channel_group` answer `voice: true/false` (`stt_state` is `ok`). The plugin adds "You can also understand voice messages: what the person says arrives to you as text." to the files line only when true. The static persona is unchanged | ASSUMED |
| V10 | TIME: the plugin waits up to 40 s for a voice note's answer (12 s for a file); the site's provider call ends at 25 s read plus 10 s connect, one attempt, so the site never finishes after the plugin gave up. `voice._openrouter_transcribe` gains an optional `read_timeout`; the web chat keeps its 90 s | ASSUMED |
| V11 | Tenant runtime: `tools.media.audio.enabled` is false in the tenant config, so the runtime does not transcribe by itself and its own mention preflight cannot run. A group voice note therefore reaches the plugin only as a reply to the bot | ASSUMED (read from the live config, 2026-12-02) |

## Amendments 34 (each agent has its own app list; OWNER 2026-12-02, M-098)

Design: `2026-12-02-agents-connected-apps-design.md` (D-A1, D-A12, D-A13, D-A14), slice S1 only.
Telegram (S2), routine app steps (S3), caps and log fields (S4) are not in this amendment.

| # | Decision | Status |
|---|---|---|
| A1 | Each agent has its own list of apps, one tick per app, no per-app read or act switch. A new agent has none; a newly connected app is put on no agent by itself | OWNER (M-098) |
| A2 | Data: child table `Jarvis User Agent App` on the agent (field `apps`): `app_key` (the connector `key`, never a row name, so a shared person's own row of the same key matches) and `added_by` (plain text, not a link, so it never blocks deleting a user). At most 20 apps per agent. A key new on a save must be a switched-on connector the person saving can see; a saved one is not asked again | OWNER (one tick), ASSUMED (20, the key rule) |
| A3 | The list replaces the "Connected apps" switch. `apps_enabled` stays as a hidden, read-only column the controller sets from the list (on while the list has an app), so the tool list, the sync and the routine check read it unchanged. `update_agent` and create accept `apps_enabled` and ignore it. The design's section 5 kept the switch as a master switch: not built, because a hidden switch next to the ticks could only confuse | ASSUMED (lead's pick, reverses design section 5) |
| A4 | The two app tools (`call_connector`, `list_connector_actions`) are given only while the list has an app and the site has a connector. A change between an empty and a non-empty list pushes the runtime again | OWNER (A1), ASSUMED (how) |
| A5 | Broker (`_agent_action_denial`, so `call`, `precheck` and `confirm_denial` alike): an agent that is not Custom may use a connector only when its key is on the list, reads too; else code `app_not_on_agent` and the sentence "<App> is not set up for this agent. Its owner can add it, from this chat or in its settings." (<App> is the connector label). The design's section 4 wording ("I am not set up to use <app>...") was not used: the lead's prompt fixed this sentence, in the style of the computer's "off" line | OWNER (rule), ASSUMED (sentence) |
| A6 | A shared person: the app must be on the list AND the person must have their own connection of it, or the company's shared one (unchanged resolution, `broker._resolve_row`). Never the owner's private one | OWNER (D-A5) |
| A7 | A legacy Custom agent keeps its owner's per-action picks and has no list (saving a list on it is refused). Its picks still name the owner's connector row, so they do not match for a shared person (known, unchanged) | ASSUMED |
| A8 | `list_connector_actions` (both views) and the per-turn connected-apps line name only the agent's listed apps that the chatting person has ready. An ordinary chat and a Custom agent are unchanged | OWNER (D-A1) |
| A9 | `my_settings` with no new action word (the runtime's action list is unchanged): `apps` answers the agent's list (each with "connected for you"), the person's connected apps not on it, and the connect link. `on` `apps` with `app` adds one of the person's connected apps on a card "Let <agent> use <App>?" (owner only); a bare `on apps` answers which apps can be added. `off` `apps` with `app` takes it off at once (owner only); without `app` it empties the list. `connect` stays the person's own sign-in. `show` lists the apps and no longer has an "apps" switch | OWNER (add = card, remove = at once, M-052), ASSUMED (the words) |
| A10 | API: `update_agent` accepts `apps` (a list of keys, or `{key}`), owner only. AgentDTO gains `apps: [{key, label}]` in list order (label as the viewer sees the app, else the key); `apps_enabled` is now "has an app". `list_my_apps` rows gain `key` | ASSUMED |
| A11 | Migration `v2_36_agents_app_list`: every agent that is not Custom and had the switch on gets the apps its owner has ready at patch time (passing test, an allowed action, the owner's own sign-in), so it keeps working. Every agent left without an app has the switch off; an enabled one that lost its tools that way is marked Pending and one push is queued. Idempotent; no `doc.save()`, no commit | ASSUMED (D-A14, a CALL in the design) |
| A12 | UI: the Abilities tab lists the owner's connected apps, one tick each (frappe-ui Checkbox), plus any listed app the owner no longer has ("Not connected"); "It uses only the apps you tick."; empty: "You have no connected apps." and "Connect apps" (the Connectors pane). A shared person sees the agent's list, locked. The panel's Apps section shows the agent's apps, each "Connected" or "Not connected" for the viewer | ASSUMED |

## Amendments 35 (routines are deterministic; "Ask me first" is a per-routine setting; 2026-12-02)

Owner decisions M-102 (every step explicit, a vague step cannot be saved) and M-104 (ERP changes:
a per-routine setting, default "Run by itself", option "Ask me first"). M-104 is newer than the
connected-apps design: the approval step is not simply retired, it becomes the setting.
Supersedes the gate part of Amendments 2, 7 and 19 ("writes always wait", "an approval has an age").

| # | Decision | Status |
|---|---|---|
| D1 | STEPS: `gate.approval` is retired. Saving a routine with it is refused with "Leave it out. To have the person approve every change first, save the routine with ask_first." | OWNER (M-104) |
| D2 | EXPLICIT WRITE: every write step names its record type (`doctype`), the items it works on (`values_from` / `input_from`: each item of a named earlier step), its target and its exact fields. Target of `erp.update`: a fixed `name`, or `name_from`, a field the root `erp.list` / `erp.get` read that names a record of that type (`name` of the same type, or a Link to it). `erp.send_email`: `to` (one plain address) or `to_from` (a field the root fetch read), and `name` or `name_from` for the record it is about. Fields: `fields` (from each item: a fetched field or a named think answer key, checked against what that step declares) and `defaults` (typed values; now also on `erp.update`). Every field must exist on the record type. A target or address can never come from a think answer | OWNER (M-102), ASSUMED (param names kept from v1) |
| D3 | ASK, NOT GUESS: `step_registry.vague_steps` lists every missing or model-sourced part as `[{step, missing, ask}]` (`missing`: items, doctype, target, fields, to, text, about). `check_steps` raises `VagueSteps` (a ValidationError) with all of them; `propose_routine` answers `{valid: false, problems, ask, note}` so the model puts each question to the person in plain words. Saving raises the same sentences | OWNER (M-102), ASSUMED (the list shape) |
| D4 | WRITES LAST: no `erp.list`, `erp.get`, `think.json` or `check.rule` after the first write step (`notify.owner` may follow). So a run can prepare every change before it makes one | ASSUMED (needed for one card per run) |
| D5 | PREPARE: before the first write step the runner adds one run step `prepare` ("Prepare the changes", same step number) that builds every call of every write step from the saved params (`plan.build`): target and recipient from the FETCHED record of the item (lineage), values from the item, fixed defaults. The old gate's checks run here, per item: caps (subject 200, long text 5000, other 500), plain values, one plain address (at most 10), Link values only to records the run read, nothing the card cannot show (`<`, `>`, a fence line). A think answer that carries the target's key with another value is refused (`differs`). Failures go to the run exceptions. The plan is kept in the run state under `__gate__` at the prepare step's number (the key name stays so stored runs and the run view read the same) | ASSUMED |
| D6 | MATCH AT THE WRITE: `StepContext.commit` checks every call against its saved step once more (`plan.match_saved`: same tool, same record type, the fixed or prepared target, only listed fields). A call that differs is not written, gets a `refused` Jarvis Agent Write row, an exception (`differs`) and a line in the run result | OWNER (M-102) |
| D7 | WHO WRITES: the routine owner (who is always the run person), with their own permissions. A permission refusal skips that item with one plain line ("You may not change ToDo X, so it was not changed.") and the run goes on. Agent Write provenance: `auto_apply` for "Run by itself", `approval` after an answer | OWNER (M-104), ASSUMED (provenance values) |
| D8 | SETTING: `Jarvis Routine.ask_first` (Check, default 0 = "Run by itself"). Read fresh when a run reaches its first write, so switching to "Ask me first" acts on the next change at once. Reads never ask: a run with no write step never parks. Templates that send email (`overdue_invoice_reminder`, `sales_quotation_followup`) save with `ask_first`; a copy of a routine keeps its setting | OWNER (M-104), ASSUMED (templates, copy) |
| D9 | ONE CARD PER RUN ("Ask me first"): the run parks (`waiting_approval`) with one `Jarvis Approval Request` (source Routine) that lists every change in full; one message in the agent's web chat (the run's chat, else the owner's thread with the agent, `run_reply`); one bell notice linking to `/jarvis/approvals/<request>`; one Telegram card with Approve and Reject in the owner's private chat when the owner is linked and Telegram changes are on (site `jarvis_telegram_changes` and the agent's `telegram_changes`). The Telegram text shows every change in full or offers Reject and "Open in Jarvis" only. The card row is a `Jarvis Channel Card` with `routine_run` set; it never counts as a live chat card (`_reserve`) and the chat card sweep skips it | OWNER (M-104) |
| D10 | ONE ANSWER SETTLES BOTH: `routine_ask.decide(run, user, approve, via)` serves the approvals page and the Telegram press. Only the routine owner, only while the run waits and the request is pending; anyone else (another user, a System Manager, Guest) gets "Only the person who saved this routine can answer it." Approve: the request is Approved, the run is queued; resume rechecks every target (`plan.recheck`: same `modified` as when the card was made, read as the owner in one query per record type) and skips a changed one with "ToDo X changed after the card was sent, so its change was skipped."; then it writes exactly the remaining changes. Reject: nothing written, the run ends `stopped` with "Rejected. Nothing was written." and no extra notice. The other place's card is closed (the Telegram message is edited after the commit) | OWNER (M-104) |
| D11 | NO ANSWER: one reminder after `jarvis_routine_ask_remind_hours` (default 4, bell and Telegram), then after `jarvis_routine_ask_expire_hours` (default 24) the run ends `stopped` with "Expired. Nobody answered within N hours, so nothing was written." and one notice to the owner. Ages come from the request's creation; the reminder never moves them. Swept by `reap_stuck_runs` (every 10 minutes) | OWNER (M-104), ASSUMED (4 h) |
| D12 | NO STACKING: a new start of a routine whose run waits for an answer ends the waiting run first ("A newer run of this routine replaced this one, so nothing was written.", no notice, its card closed) and goes ahead. A queued or running run still refuses a new start | OWNER (M-104) |
| D13 | FROM CHAT: `save_routine` action `ask_first` (narrowing: at once, no card) and `by_itself` (widening: a card for the owner). The routine listing and the save card show each step in plain words from its params (`step_words`) and, for a routine that changes data, "Changes: runs by itself" or "Changes: asks you first" | OWNER (M-104), ASSUMED (action names) |
| D14 | RETRY: a retry no longer reuses an approval. It starts at the failed step, prepares again (items already written are left out by their committed keys) and, with "Ask me first", asks again | ASSUMED |
| D15 | RUN STATUS: no new statuses. Rejected, expired and replaced runs are `stopped` with those words in `error` | ASSUMED (open: separate statuses) |
| D16 | MIGRATION (`v2_36_routines_deterministic`, idempotent, no commit): a routine with a `gate.approval` row loses that row and gets `ask_first` = 1; every other step stays. A routine whose steps fail the new checks (the agent's tools are not checked) is switched off with `needs_fix` = the first question, shown in the routine listing ("Needs a clearer step: ...") and the API's RoutineDTO (`needs_fix`, `ask_first`); a save with clear steps clears it. A run still queued, running or waiting with an old approval step ends `stopped` ("Jarvis was updated and this run's approval step no longer exists..."), its pending request Dismissed | OWNER (M-104 "nothing starts writing unasked"), ASSUMED (the rest) |
| D17 | PLUGIN: `save_routine` takes `ask_first` (boolean) and the actions `ask_first` and `by_itself`; `propose_routine` documents `ask` and `changes` | ASSUMED |

## Amendments: skill sources and caps (contract 1.71, 2026-12-06, wave 1 track D)

Replaces the "at most 20 distinct names" rule for sync `skills` above. Same rules in app
(`jarvis/agents/contract.py`), admin (`_validate_user_agents_payload`) and fleet (`models.py`).

| # | Rule | Who decided |
|---|---|---|
| S1 | `skills` and `skill_files` take three file prefixes: `own-<name>` (the agent's own), `base-<name>` (base skills) and `stk-<stack>-<name>` (a stack's). `<stack>` is ONE segment of lower-case letters and digits (`aerele.finance` maps to `finance`), so the stack of a name is never ambiguous. A name with a file prefix always needs its file; a name without one is a site skill and needs none | ASSUMED (stack key shape) |
| S2 | `tpl-` is reserved for templates: refused on the wire for now | ASSUMED (M-145: templates later) |
| S3 | Caps per agent: 32 names in total, at most 20 `own-`, at most 8 of one stack; 20,000 characters per skill body, 400,000 per agent over every source, 6,000,000 per push. The app keeps 200,000 for the own skills | OWNER (M-123 SQ5), ASSUMED (character caps) |
| S4 | Prune rule: the push is each agent's FULL skill set, so fleet removes every `own-`, `base-`, `stk-` or `tpl-` folder in `workspace-<id>/skills/` that the push leaves out, and never touches a folder with no known prefix | ASSUMED |
| S5 | Gate: fleet capability `user_agent_skill_prefixes`. Admin sends a `base-` or `stk-` skill, or more than 20 names, only to a host that reports it; else 409 `user_agent_skill_prefixes_unsupported` and nothing is sent | ASSUMED (code name) |
| S6 | App: `user_agent_sync.merge_skill_files(keys, prefix, files)` appends one source's `{slug, description, body}` files after the own skills; `_extra_skill_sources(row)` is empty until the base and stack tracks fill it, so the push is unchanged until then | ASSUMED |

## Amendments: AgentDTO keys, persona output, goals and suggestions (2026-12-06, wave 3 track A3)

No wire change to admin or fleet in this part (the goal tool names reach the wire only when
`user_agent_sync` adds them, see G2).

| # | Rule | Who decided |
|---|---|---|
| A1 | AgentDTO `draft` (bool): the agent is a draft (BLD-1, `is_draft`). Always present; a draft is listed to its owner only | ASSUMED (BLD-1) |
| A2 | AgentDTO `tests` (list): the guided test of a draft, `[{question, expect, verdict}]` (`verdict`: "", "right" or "wrong") as `guided_test.stored` returns it. The owner's only: `[]` for anyone else. `update_agent` accepts `tests` (BLD-5; a question that stays keeps its verdict) | ASSUMED (BLD-5) |
| A3 | AgentDTO `company_notes` (text): the owner's facts and preferences that follow the brief in the persona (TPL-1). The owner's only: `""` for anyone else. `update_agent` accepts `company_notes` (text or null; trimmed; at most 2,000 characters, `agent_persona.COMPANY_NOTES_CAP`, the TPLD 0a cap the save also checks); anything else is refused | ASSUMED (owner only, cap from TPLD 0a) |
| A4 | Output (BASE-3): the persona allows a table, chart, record cards or a question form after the text in the Jarvis chat, plain text on Telegram, 2 lines in a group. A routine's chat message: "<title> finished." then "Done: 12 emails sent, 1 draft made" and "Skipped: 3" (each line only when not empty; counted from the run's committed changes and notes, `run_reply.count_lines`), then the report. A run that waits says "<title>: waiting for your approval: 2 changes. [Review](link)"; Telegram "Waiting for your approval: 2 changes." | ASSUMED (wording), OWNER (Q6, Q6b) |
| G1 | Goals (BASE-11, M-120): the runtime's own `get_goal`, `create_goal`, `update_goal` are in every agent's self group, unprefixed (`user_agents.GOAL_TOOLS`, `goal_tools(row, others)`), never in `effective_tools`; site switch `jarvis_agent_goals` (default on); left out when they would pass the 64 cap. House rule HR-13 says how to use them | OWNER (M-120), ASSUMED (switch) |
| G2 | OPEN: `user_agent_sync._entry` adds `user_agents.goal_tools(row, prefixed + web_tools)` to `tools_allow`. Auto-continue of a goal on the Claude CLI runtime is NOT verified (the runtime docs name built-in chat and Codex only) | OPEN |
| G3 | OPEN: the SPA shows the goal of the agent thread (status, objective) with Stop, via the runtime's `sessions.goal.update` (`action: "pause"`, `sessionKey`, `goalId`, `operationId`, `issuedAtMs`) | OPEN (G14 default: status and stop only) |
| N1 | Suggest later (BASE-14, M-132): the persona offers only what the agent lacks (Telegram, the computer when the site has one, sharing), each on a cue, once a chat (model rule; routines and goals are not offered: budget, and goals wait for G2). The per-turn note adds "do not suggest <features> to them for now" for what this person turned down, and sharing for an agent that is already Shared. `jarvis.agents.suggestions.not_now(name, feature)` (POST, anyone who may use the agent; `feature` in telegram, browser, computer, sharing, goal) stores the date as the person's own user default `jarvis_agent_not_now:<agent_id>:<feature>`; quiet for 30 days. `data`: `{feature, quiet_until}` | OWNER (M-132), ASSUMED (store, feature keys) |
| V1 | `FRAMEWORK_VERSION` ("1.0.0") lives in `jarvis/agents/contract.py`; stacks read it from there. Ready calculations for stacks lint come from `jarvis/agents/calculations.py` (each counts from 1.0.0 unless it has a `since`), base skill slugs (`base-<name>`) from `jarvis/agents/base_skills` | ASSUMED (G2 of the inventory) |

## Amendments: the three newer start kinds end to end (2026-12-06, wave 10 track W10)

App only: no wire change to admin, fleet or the plugin. The builder still writes only manual,
schedule and document_event (W48 adds webhook, see the last amendment); a person sets the other three on the routine's screen (U11).

| # | Rule | Who decided |
|---|---|---|
| TK1 | A run's `trigger` (Run field and RunDTO) is its true kind: `manual`, `schedule`, `document_event`, `state_reached`, `webhook`, `app_event` or `dry_run`. No kind is stored as `document_event` any more; runs stored that way before keep it. Every start by itself of a switched-off routine is refused. A `webhook` run checks the find-only rule (SQ14) again at its start and at retry | ASSUMED |
| TK2 | TestDTO (RunDTO `test`) gains `start` (the routine's kind when the test started) and `start_words` (what starts it for real, one or two plain sentences; "" for a test run from before) | ASSUMED (wording) |
| TK3 | `get_routine_start(name)` -> StartDTO `{name, kind, enabled, when, busy, schedule: {cron, timezone, skip_holidays, holiday_list, text, next_run_at}, record_event: {doctype, event, condition}, state: {doctype, condition}, app_event: {app, action, args, since_arg, items, id, time, fields}, webhook: {url, header, has_secret, fields}}`. Routine owner only; a missing routine and anyone else's get "Routine not found.". Each section holds values only for the routine's own kind. `webhook.url` is set once a secret was made; the secret is never returned here | ASSUMED (shape) |
| TK4 | `set_routine_start(name, kind, settings)` -> StartDTO. `settings` holds the kind's keys only: schedule `cron, timezone, skip_holidays, holiday_list`; document_event `doctype, event, condition`; state_reached `doctype, condition`; webhook `fields`; app_event `app, action, args, since_arg, items, id, time, fields`; manual none. `condition` is a JSON object (or its text). A change saves the routine switched off in the same locked save; the same settings again change nothing; refused while a run is queued, running or waiting. Leaving `webhook` clears the secret | ASSUMED (off on change copies the builder's update) |
| TK5 | `make_routine_secret(name)` -> `{url, header, secret}`: makes or replaces the secret of the owner's own `webhook` routine; the old secret stops at once, the address stays. Only the SHA-256 of the secret is kept; it is returned in this answer only. Logged in the Activity log as an owner action (no secret) | ASSUMED |
| TK6 | RoutineDTO `trigger.when` (plain words of how it starts, every kind, `self_routines._when`) and `next_run_at` only for a schedule (for a state or app event routine the stored time is the next check, not a run); the own chat's list and "Switched on." note follow. The own chat's `schedule` action is refused for a routine that starts from a state, a web call or an app event ("... Change how it starts on its screen in Jarvis."). A copy keeps `trigger_config` (never the web address or secret) | ASSUMED |

## Amendments: builder tools, test run and change arguments (2026-12-06, wave 13)

Documents what the code does today (`builder.py`, `tools/try_routine.py`, `tools/registry.py`,
`api._BRAKE`, `chat/role_profiles.py`). No code change.

| Tool or key | What it does |
|---|---|
| `try_routine(routine=None, run=None)` | A test run ("Try it"). `routine` starts one: the routine's id, or the exact title of one of the person's own routines (when exactly one matches); it must be the person's own routine on an agent they own, with one refusal sentence for missing and not yours. Reads and think steps run for real; the run stops before its first change, sends no notice and changes nothing; it counts as one run of the day's budget. `run` reads the result of an earlier test run (the person's own test runs only): `finished`, then the plan lines (`will`), the first changes, notes and the notices a real run would send. Main chat only: an agent's own chat and a routine run are refused (`_begin()`), and the tool is never pickable (`AGENT_BUILDER_TOOLS`). It is a read: not in `api._BRAKE`, so no confirm card. A start the runner refuses (busy, waiting for an answer, budget, paused) comes back as `{started: false, problems, note}`. |
| `routine` on `propose_routine` / `save_routine` | The routine's id, or its exact title when exactly one of the person's routines on `agent` has it. With new `steps` it changes that routine (same id, same run history) instead of making a new one; `propose_routine` answers `routine` and `current_title`. Only the person's own routine on an agent they own, started by hand, on a schedule or by a record change; refused while a run is in progress. The change is saved switched off, even if the routine was on, and asks through the same sealed card as a new routine (its `seen` is the routine's `modified`, so Confirm refuses a routine changed since the card). |
| `ability` (card key of `propose_agent` / `save_agent`) | No effect: accepted and ignored (one level, Amendments 21). The agent gets the standard tools plus its extras. To limit a read-only agent, pass `tools` with read tools only: an explicit `tools` list makes the agent Custom. |

## Amendments: routine version (2026-12-06, wave 14)

| # | Rule | Who decided |
|---|---|---|
| RV1 | `Jarvis Routine.version` goes up by 1 in the routine's own save (`JarvisRoutine._bump_version`, so under the lock and in the transaction of every write path: the page, the builder, `set_routine_start`) when its steps (by `step_no`: step id, parsed params, `out`), its start (`trigger_type`, `cron`, `timezone`, `skip_holidays`, `holiday_list`, `event_doctype`, `event`, `event_condition`, `trigger_config`; JSON compared by parsed value), `ask_first`, `agent`, `max_items` or `max_model_calls` (as clamped: empty is the default) or `deliver_to_group` change. It does not move on on/off, a title, a step label, a save with the same content, a web call secret, or a run. A new routine and a copy are 1. A run records the version it started under (`routine_version`) | ASSUMED |

## Amendments: task goals on the Claude runtime (2026-12-06, wave 15, BASE-11)

App only. No contract bump: the goal names ride in `tools_allow` (same field, same shape) and the
goal is read and cleared on the tenant gateway the app already talks to. Replaces G2 and G3 of
wave 3. Spike: `plans/2026-12-06-goals-spike-result.md`.

| # | Rule | Who decided |
|---|---|---|
| GL1 | Tool ids, unprefixed, appended last to `tools_allow`: `get_goal`, `create_goal`, `update_goal` (the model finds them as `mcp__<runtime>__<name>` in tool search). Never Jarvis tools: not in `effective_tools`, never in `tool_refusal` or a routine. Fleet and admin already accept them (plain ids, cap 64) | OWNER (M-120), spike |
| GL2 | The gate (`user_agents.goal_tools(row, others, runtime_ok=...)`), all must hold, else no goal tools: the site config switch `jarvis_agent_goals` is on (missing means on); the agent is enabled; EVERY enabled model row of Jarvis Settings is a Claude plan (`credential_type` subscription, upstream `anthropic`; `user_agents.goals_runtime_ok`, read once per push, any read error is "no"); an agent pinned to a model (`model_ref`) is pinned to `anthropic/...`; the list stays within 64. A draft agent is not gated (it is on the runtime and its owner tests it in the web chat, G5) | ASSUMED (orchestrator: claude-cli only), fail closed |
| GL3 | Why only an all Claude plan pool: a Claude plan always runs on the claude-cli runtime, where a goal never continues by itself (the runner sets no `stopReason` on a normal reply), so every goal turn is a person's message through the door (admission, usage count, Pause all agents). Any other model, including the failover leg of a mixed pool, runs on the built-in runtime, which queues automatic goal turns in the gateway's own follow-up queue: those skip the door, the usage count and the pause. An Anthropic API key renders as `anthropic-<n>/...` on the built-in runtime, so it does not count | spike, runtime docs `tools/goal.md` |
| GL4 | House rule HR-13 goes out exactly when the goal tools do (`agent_persona.house_rules(goals)`; without them the block is HR-1 to HR-12). Wording (165 characters, shorter than before): "Goals: start a goal only when the person asks, for work over more than one message. Use update_goal before your final answer. You never go on alone: they must write." | ASSUMED (wording) |
| GL5 | A Jarvis Settings save that flips the GL2 pool verdict from all Claude plan to not marks every enabled agent Pending (a Failed row keeps its status and sentence) and queues one push whenever any enabled agent exists, Failed ones included (`user_agent_sync.on_goal_runtime_changed`, `push_all_again`); the other way it queues nothing, because the pool is applied by its own job after the save (security review L1). A push gives the tools only when the pool, read fresh, is all Claude plan AND the runtime is known to hold this very pool (`user_agent_sync.goals_verdict`, `user_agents.pool_applied_ok`). That record lives on Jarvis Settings, in two hidden, read-only, no-copy fields written only with `frappe.db.set_single_value` (a save keeps the stored values, `JarvisSettings._keep_goal_pool_fields`): `goal_pool_pushed_fp`, the fingerprint (`user_agents.pool_fp`: per enabled model provider, model, credential type, Claude plan upstream, base URL) of the pool admin last accepted from a push, emptied before each pool POST and set once admin answered; and `goal_pool_applied_fp`, the fingerprint of the pool the runtime holds, set only when it is all Claude plan, and taken back before a POST of another pool. It counts only while it equals the current pool's fingerprint. Written in the stamp's own write: `_stamp_pool_applied_ok` and the pool worker's own converge (`pushed=True`) record the pool they were built from; any other converge stamp (reconcile, poller, account, onboarding, switch, and the worker after an unreachable POST) records it only when the current pool is the one admin accepted, and always lowers a pool that is not all Claude plan. A save that takes the pool off all Claude plan empties it inside the save; no goal gate step can fail a settings save (logged). Patch `v2_39_goal_pool_record` (before `v2_38`) writes both once on a site whose last sync is `ok` with `llm_pool_synced_at` set, user agents on and the stored pool all Claude plan, so the release strips no site. After a POST whose answer never came (admin may have applied it), and on a site whose user agents were off at the patch, the record stays empty: the 5-minute sweep then asks for one pool apply (`user_agent_sync._recover_goal_gate` calls `refresh_goal_gate`, the Resync verb; an unchanged pool is a no-op apply, and it sets the status to pending and re-syncs the skills like Resync) when goals are on, user agents are on, an enabled agent exists, the pool is all Claude plan, `last_sync_status` starts with `ok` and the record does not name the pool. The asks are capped per site (redis `jarvis:user_agents_sweep:goal_gate_recovery`, `{"tries", "at"}`, `GATE_RECOVERY_STEPS_S`): one at once, the next after 30 minutes, the next after 2 hours, then one every 24 hours; after the 3rd ask one Error Log line titled "Jarvis: goal tools held back, pool apply not confirmed" says what to check, and the daily pace goes on. The count starts over (written as 0) whenever the gate needs no help: the record names the pool, the pool is not all Claude plan, goals are off or user agents are off. So a missing key is a lost one: it is read as the late stage (one ask at once, logged again, then the daily pace), and a loss costs one extra ask. The ask writes no record: only that apply's own stamp does, once admin answered it (F-A1). `bench --site <site> execute jarvis.chat.user_agent_sync.refresh_goal_gate` asks at once. Each send admin takes records at once whether it carried them (redis `jarvis:user_agents_sweep:goals_sent`, kept in redis: its loss is safe). Before each POST the record is dropped (not known) unless it already equals what the send carries (`user_agent_sync._goals_sent_unknown_unless`): record 0 and a send without the tools keeps 0; record 1 and a send with them keeps 1; any other pair is not known until admin answers. So an error, a timeout, a lost answer or a worker killed mid-POST after a send that may have changed the tools leaves "not known", and the sweep asks one push. The 5-minute sweep (GL13), `user_agent_sync._goals_drift`: when tools went out and the site gives none now (a removal), every agent but a Failed one is marked and one push goes at once, pool push or not; when none went out and the site gives them now (an add), one push goes and no row is marked (the agents stay usable), but not while a pool push is in flight (`last_sync_status` pending and asked less than 30 minutes ago), so the agents are pushed once, after the pool stamp (F-A3); when it is not known (redis lost, the first deploy), one push goes and no row is marked, whatever the site gives (not known means tools may be live). A change from one all Claude pool to another (a new fingerprint) still pushes twice, without the tools then with them: after a pool push starts the record cannot tell it from a mixed pool after a failed removal push. So the tools arrive within about 5 minutes of the pool apply, and go within about 5 minutes of the site switch going off. Changing the site switch `jarvis_agent_goals` (site config) queues nothing by itself: after changing it, run `bench --site <site> execute jarvis.chat.user_agent_sync.repush_all` (marks every enabled agent Pending and queues one push; returns how many) | ASSUMED |
| GL6 | `jarvis.chat.user_agents_api.get_chat_goal(conversation)` (POST) -> `{"goal": null}` or `{"goal": {"text": str, "status": "active" \| "paused" \| "blocked" \| "complete"}}`. Read from the gateway `sessions.describe` row of the chat's session key (`goal` field). ONE deadline of 8 s for the whole call: the wait for a free gateway connection, a connect it opens (`agent_session_pool.checkout(wait_s=..., connect_deadline=...)`, `AgentSession.connect(deadline=...)`: WS open and handshake bounded, no pairing bootstrap or stale-pairing repair inside it; the device pairing read before the WS open is not bounded) and the answer (each try at most 3 s). A second try only after a pooled connection reused as it was failed on use (the gateway closed it while idle; it is dropped), never after a connect that failed. Gateway words: `active`, `paused`, `blocked`, `complete` as they are; `budget_limited` and `usage_limited` read as `paused`; any other status, an empty objective, no goal, a normal Jarvis chat, user agents off, or an agent the chat owner no longer reaches give `null`. A gateway that cannot be read in time gives `{"goal": null, "unknown": true}`: the UI keeps the pill it shows and reads again once 10 s later (after the 8 s unknown entry expires); a read that throws (429, 502, a timeout) is handled the same way (one debug line in the app log, no Error Log). Kept per chat: a goal 5 s, no goal 1 s, unknown 8 s (`end_chat_goal` drops the entry). At most 60 calls a minute per chat and caller IP (Frappe `rate_limit` keyed on the request IP and `conversation`) and at most 2 goal reads at once per person (a redis counter, `jarvis:agent_chat_goal_busy:<user>`; ends have their own, GL7; its TTL of 15 s is set only when it is created, in the same MULTI as the count, so a refused try never renews it; more answer unknown at once). `text` is the objective, at most 300 characters (cut with "..."). No other gateway field leaves the app. The chat owner and a person the chat is shared with (`sharing._visible_share`) may read; anyone else and a missing chat get the same `DoesNotExistError` "This chat was not found.". Works while agents are paused and while the goals switch is off (a goal saved earlier can still be seen and ended) | ASSUMED (shape from the orchestrator) |
| GL7 | `jarvis.chat.user_agents_api.end_chat_goal(conversation)` (POST) -> `{"ok": true}`, or `{"ok": false, "reason": str}` when the gateway cannot be reached. Chat owner only (a person it is shared with gets a `PermissionError`, anyone else the GL6 not-found). It reads the goal id with `sessions.describe`, then calls `sessions.goal.clear` with `sessionKey`, `goalId`, `operationId` (fresh), `issuedAtMs` and `sessionId` when the row has one (operator.write, the scope of `chat.send` and `chat.abort`). No goal, or a normal chat: `{"ok": true}`, nothing called. ONE deadline of 10 s for the read and the clear together (the read at most 5 s of it, as GL6; the clear's connection wait, connect and answer within what is left); out of time, or the person already has 1 end running (its own counter, redis `jarvis:agent_chat_goal_end_busy:<user>`, cap 1, with the same TTL rule as GL6's read counter: set once when the counter is made, never renewed by a refused try; goal reads never refuse an end), gives `{"ok": false, "reason": "We couldn't reach the agent to end the goal. Try again in a moment."}`. At most 20 calls a minute per chat and caller IP (Frappe `rate_limit` keyed on the request IP and `conversation`; only the owner may call it). Works while agents are paused (it starts no turn) | ASSUMED (End goal clears, orchestrator) |
| GL8 | No resume endpoint. `sessions.goal.update` `resume` exists, but the runtime docs say Start and Resume are not supported on external runtimes (claude-cli), and a Resume starts a turn through the gateway's own admission, outside the door. After a Stop the goal is `paused`; a new message does NOT make it active again and the model cannot resume it (and `create_goal` fails while it is unfinished). So for `paused` and `blocked` the UI offers "End goal", then the person asks again | spike, runtime docs |
| GL9 | Limits: no automatic goal turns on claude-cli (a goal moves only when the person writes; the UI says so); not sent on any other runtime (GL3); `tokensUsed` and `continuationTurns` are never shown; Stop (`chat.abort`) on any turn pauses an active goal (runtime behaviour). Pause all agents does not touch goals: the door refuses every turn, so a goal cannot move | spike |
| GL10 | Endpoint classification: both are `chat_scoped` (`$conversation`) in `tests/share_endpoint_manifest.py`; activity registry `get_chat_goal` SKIPPED `poll`, `end_chat_goal` SKIPPED `chat` (as `stop_run`) | ASSUMED |
| GL11 | Deploy: patch `v2_38_agent_goal_tools` marks every enabled agent Pending and queues one push (needs a migrate), so existing agents get the new allow list and body. Changing an agent's allow list starts a fresh CLI session on the runtime (the runtime replays the history) | ASSUMED |
| GL12 | A lone Claude plan also counts as claude-cli: a Claude plan always syncs through the pool leg (`pool_serialize.compute_pool_mode`), never the direct oauth leg | code |
| GL13 | A push that a site change needs is never lost (security review M1, M2). `user_agent_sync.push_all_again` marks rows Pending with the retryable code `settings_changed` (not Failed rows); the sync job reads the pool fresh on each build, clears the mark before each build, never writes an outcome over a mark made after its last build, and queues one follow-up job (`jarvis_user_agents_sync_again`) when marks or rows changed during the push are left. The record of a push compares each row's `modified` with what the last build read (rows read locked, in primary key order like the grouped updates, F-A4): a row saved after the last build, or made since, stays Pending `changed_during_sync`, never Synced on content that was not sent (round 2, F9); the record is replayed once from a fresh snapshot after a 1020. The 5-minute sweep `user_agent_sync.retry_pending` asks for one push while an agent is Pending (retryable code, the mark or no code) and no sync job is queued or running, backing off 10, 20, 40, then 60 minutes. The back-off keeps the reason it was asked for (rows waiting, or the goal drift kind: removal, add, not known); a new reason starts it over, so an add that follows a removal push (or the other way) does not wait behind the other's back-off. Telegram (round 2, owner-facing words ASSUMED): a message to an agent that is Pending or Failed starts no turn, its run is given back on every way out, and the sender's session row stays (a turn already running keeps its tools). Direct chat: Pending "This agent is updating. Try again in a minute."; Failed the web chat's "This agent is not ready yet. Wait for its sync to finish, or use Retry sync." to the owner and "This agent cannot answer right now. Try again later." to anyone else; `channel_session` answers `{"linked": false, "hint": ..., "silent": bool}`, `silent` true after the first within 10 minutes per agent and chat (the plugin answers every refused message with the hint until it honours `silent`). A group says nothing | ASSUMED (orchestrator: security review) |

## Amendments: simple start controls on the routine's screen (2026-12-06, wave 18)

App only (`jarvis/agents/start_controls.py`, `api_routines`). No new DocType field, no migrate,
no wire change to admin, fleet or the plugin. The builder still writes only manual, schedule and
document_event (`builder.BUILDER_TRIGGERS`; W48 later adds webhook, see the last amendment); these shapes let a person set every kind
on the screen (U11). Everything here is additive: the raw `cron` and `condition` keys of TK4 still
work. Every endpoint is POST, routine owner only; a missing routine and anyone else's (a person
the agent is shared with included) get "Routine not found.".

| # | Rule | Who decided |
|---|---|---|
| SC1 | `get_start_fields(name, doctype)` -> `{doctype, label, submittable, fields, operators, max_rows: 5, max_list_values: 20, max_text: 140}`. `fields`: at most 200, `[{fieldname, label, kind, options?, link_doctype?}]`, `kind` one of `text`, `number`, `date`, `check`, `choice`, `link`. `choice` has `options: [{value, label}]` (Select options; the active workflow's state field as a choice of its states; `docstatus` as Draft 0 / Submitted 1 / Cancelled 2, only for a submittable type). `link` has `link_doctype` (use the normal link search). Order: status style fields (`status`, the workflow state, `docstatus`) first, then choice and check, link, date, number, text. A field is listed only when the engine lets the caller test it (`triggers._check_field`: read permlevel, not hidden unless it is the workflow state, not `_`-named, and not a masked field (Frappe v16 `mask`) unless the caller has the mask right at its permlevel, SC20) and its type is Select, Check, Link, Date, Datetime, Int, Long Int, Float, Currency, Percent, Data or Autocomplete. No record value is read. A type that is missing, a child or single or virtual type, one a routine may not start from, or one the caller cannot read: `PermissionError` "You cannot start a routine from that kind of record." (one sentence for all) | ASSUMED |
| SC2 | `operators`: `[{op, label, value, kinds, starts}]`; `value` is `one`, `list` or `none` (no value box); `kinds` the field kinds that take it; `starts` the start kinds (`changed` only for `document_event`). Ops and what is stored: `is` `=`, `is_not` `!=`, `is_one_of` `in`, `is_not_one_of` `not in`, `greater_than` `>`, `at_least` `>=`, `less_than` `<`, `at_most` `<=` (number and date only), `is_set` `{"!=": null}`, `is_not_set` `{"=": null}`, `changed` `{"changed": true}`. Every one is evaluated by the engine today (`triggers.OPERATORS`, `_test`; the state sweep turns them into `get_list` filters, `trigger_state.filters_of`). Check takes `is` and `changed` only | ASSUMED |
| SC3 | A condition as rows: `set_routine_start(name, "state_reached" \| "document_event", {doctype, [event], rows: [{field, op, value}]})`. At most 5 rows, all must hold (AND). Each `field` must be in SC1 for that type and the caller; `op` from SC2 for its kind; `value` typed by kind (text and link 1 to 140 characters; number a finite number or its text; date `YYYY-MM-DD` or a date time; check true/false or 0/1; choice one of its option values); lists 1 to 20 values; no other row key; the same field with the same stored test twice is refused. Stored as the engine's JSON: a single `is` stays short (`{"status": "Overdue"}`), the rest `{field: {op: value}}`. `rows` and `condition` together are refused. `rows: []` clears the condition. Neither key: the stored condition is KEPT when the routine already has this kind and this record type (else none). This changes TK4, where an omitted `condition` cleared it | ASSUMED |
| SC4 | StartDTO gains `record_event.filter` and `state.filter` (null when that is not the routine's kind or it has no condition): `{custom: false, rows: [{field, op, value}], text}` in the same row shape the screen sends back (no `value` key for `is_set`, `is_not_set`, `changed`), or `{custom: true, text}` for a stored condition the rows cannot say (a field not in SC1, more than 5 tests, `changed: false`, a value out of range, a record type the owner can no longer read). `text` is a plain sentence built on the server, like "Status is Overdue and Grand Total is more than 10000". The screen shows a custom one read-only and saves other settings without `rows` or `condition`, so it is kept. The raw `condition` stays in the DTO | ASSUMED |
| SC5 | A simple schedule: `set_routine_start(name, "schedule", {repeat, time, days?, day_of_month?, timezone?, skip_holidays?, holiday_list?})`. `repeat`: `daily`, `weekdays` (Monday to Friday), `weekly` (with `days`: one or more of `Sunday` ... `Saturday`) or `monthly` (with `day_of_month` 1 to 31; a month without that day is skipped). `time`: `HH:MM`, 24-hour. The server makes the cron (`M H * * *`, `M H * * 1-5`, `M H * * 1,3,5`, `M H D * *`); weekly with all 7 days is saved as daily and with Monday to Friday as weekdays. `timezone` omitted keeps the stored zone when the routine already runs on a schedule, else none (the site's). `skip_holidays` and `holiday_list` are sent every time (omitted means off); a holiday list that does not exist, or one the person cannot read (checked with their permission), is refused with the same sentence, "The holiday list {name} was not found." (`{name}` cut to 140 characters). Every value of a wrong JSON type (a list in `days`, `[[]]`, a dict as `repeat`, `"²"` or thousands of digits as `day_of_month`, a non-ASCII digit in `time`) gets its plain sentence, never a server error (SC22). `cron` together with the simple keys is refused. Neither `cron` nor the simple keys: the stored cron is KEPT (refused when the routine has no schedule yet). No minimum interval rule existed before (any valid cron); the simple shape is at most daily. OPEN: the raw `cron` key still takes every minute; the code base has no routine gap rule to reuse (`macro_scheduler.MIN_GAP_MINUTES` is the macro sweep's, and routines have only `runner.MAX_STARTS_PER_HOUR` = 30 a routine) | ASSUMED |
| SC6 | StartDTO `schedule` gains `simple` (null unless the kind is schedule): `{custom: false, repeat, time, days, day_of_month, text}` when SC5 makes exactly the stored cron again, else `{custom: true, text}` (for example "Every 30 minutes"); and `site_timezone`. `schedule_text` (and so `when`, `schedule.text` and the routine list) says a list of week days: "Every Monday and Thursday at 6:00 PM", "Every Monday, Wednesday and Friday at 7:00 AM" (a plain list of 2 or more different days, `M H * * d1,d2`; a repeated or odd list stays "On a custom schedule"). The SPA shows the server's `when`, so it has no table. For a state routine `when` names the record type ("When a ToDo reaches the state you set"). StartDTO `state` gains `every_minutes` (the sweep interval, `trigger_state.EVERY_MINUTES`). `set_routine_start` refuses `on_submit` and `on_cancel` for a record type that is not submittable: "{type} records cannot be submitted, so pick another event." (`get_start_fields.submittable` tells the screen to hide them) | ASSUMED |
| SC7 | `get_start_apps(name)` -> `{apps: [{key, label, actions: [{id, label, description, args: [{name, label, kind, required, help, options?}]}]}], every_minutes: 5, max_on_per_person: 3}`. Apps: the routine's agent's apps (`agent_apps.keys`) that the caller has connected and ready now (`agent_apps.connected_apps`, the same rule as `list_my_apps`). Actions: the app's allowed actions that are a safe read (`broker.is_safe_read`: allowed, read only, not destructive; the same rule the poll and the broker's agent gate use, so this IS the closed list of pollable actions). Args come from the app's cached `inputSchema` (untrusted: names, simple types, enums and titles only, all capped): `kind` `text`, `number`, `check`, `date` (string with a date format) or `choice` (`options: [{value, label}]`); an argument of another type is left out, and an action with a required argument of another type is not offered. No token, account id or tools cache in the answer. A caller who can no longer use the agent: `PermissionError` "You cannot use this agent any more." | ASSUMED |
| SC8 | An app event from the screen: `set_routine_start(name, "app_event", {app, action, args})`, stored as exactly that in `trigger_config`. Checked against the same list as SC7: the app is on the agent's list and the action a safe read (`trigger_apps._check_app`, as before), the app is connected and ready for the owner now (`connected_apps`), and `args` fit SC7 (only listed arguments, every required one, each value of its kind, then the app's own schema, `policy.argument_error`); an action with no cached schema takes no arguments. The list and the save read only the action flags and the tools cache of the connectors `connected_apps` gives (never the whole connector row); the poll itself still resolves the row through the broker. The advanced keys of TK4 (`since_arg`, `items`, `id`, `time`, `fields`) still work | ASSUMED |
| SC9 | Engine change (app events): only `app` and `action` are required now. LIMIT: a routine made this way switches on and then starts nothing, with no notice, when the answer has no single list of objects (two lists, a list nested deeper) or its items have no `"id"`; the advanced keys of TK4 (`items`, `id`) are the way out. With no `items` the poll takes the answer itself when it is a list, else its one top-level non-empty list of objects (two such lists: none; only empty lists: an empty list); with no `id` each item's `"id"` is its id (items without one are skipped); with no `fields` an event keeps the plain top-level values of its item (at most 20 text keys of at most 140 characters, each value cut to 1000 characters; see SC21 for the time and size caps), so the app's own text reaches the run's steps without a pick (the owner's own data, read as the owner). With no `time` and `since_arg` the cursor does not move; new events are told apart by the kept ids, as before | ASSUMED |
| SC10 | Engine change (conditions): the active workflow's state field (Frappe makes it hidden) may be tested; its permlevel is still checked (`triggers._check_field`, `triggers.workflow_state_field`) | ASSUMED |
| SC11 | Every save through `set_routine_start` keeps TK4: one locked save, saved switched off when the start changed, version bump (RV1), refused while a run is in progress, the read and app checks now. The kept and same-value checks read the routine under the lock: rows that test the same thing as the stored condition ("status is Open" and `{"status": "Open"}`) and a simple schedule that makes the stored cron keep the stored text, so such a save changes nothing (stays on, same version). The self-start and own-write-loop checks and the caps run at switch on, as before. Activity log: both new reads SKIPPED `read` | ASSUMED |

## Amendments: check the watch of an app event (2026-12-06, wave 18 follow-up)

App only (`jarvis/agents/trigger_apps.py`, `api_routines`). No new field, no migrate. Closes the
SC9 limit: a routine that could never start a run is caught while the person is there, and a
poll that later loses the list is never silent.

| # | Rule | Who decided |
|---|---|---|
| SC12 | WatchDTO `{ok, code, count, text}`. `code`: `ok` (a list whose items carry an id; `count` = those items), `empty` (a list with nothing in it, or for SC13 at a poll an answer with no list at all; `count` 0), `no_list`, `unreachable`, `too_often`; `count` is null unless `ok` is true. `text` is the line to show as it is: "Jarvis can see {n} items there now. New ones will start this routine." / "Jarvis can see 1 item there now. New ones will start this routine." / "There is nothing there now. New items will start this routine." / "Jarvis could not find a list of items in what this app sends back. Pick another thing to watch." / "Jarvis could not reach {app} just now. Try again in a few minutes." ({app} is the app's label, its key when the label cannot be read) / "Jarvis checked your apps too often in the last hour. Try again later." | ASSUMED (wording from the orchestrator, `unreachable` and `too_often` new) |
| SC13 | The check (`trigger_apps.check_watch`): ONE real read of the routine's action with its stored `args`, as the owner and as a routine of the agent, through the broker path the poll uses (`ConnectorSource.read`: the safe read gate, the agent gate, the broker's own timeouts, 20 s at most). A list is found as the poll finds it (`items` path, else SC9). Bad (`no_list`): the answer is not data, has more than one list of objects, a list deeper than the top level, a list of plain values, items with no id, or no list at all. Any broker failure (not connected, not a read, refused, rate limited, timed out), and any other error during the check (logged quietly), is `unreachable`. An app that is not on the agent's list, not connected or not ready still refuses the save, as in SC8; only a failed read does not block it. It starts no run, writes no event and keeps nothing at save | ASSUMED |
| SC14 | CHANGED (F-B2, superseded by SC19): `set_routine_start` reads no app; its answer keeps the `watch` key, always `null`. The screen calls `check_routine_watch(name)` (SC19) right after a save of an app event and shows its `watch`. `get_routine_start` has no `watch` key (no read on open) | ASSUMED |
| SC15 | Switching on an app event (every path through `routine_store.set_enabled`, `set_routine_enabled` included), and a new `trigger_config` or agent while on: after the app, read and cap checks, the check runs. CHANGED (F-B1): the read runs after the save, after every save rule (`trigger_apps.refresh`, on_update), and nothing raises after it. `no_list`, `unreachable` and `too_often` are NOT errors: the routine is put back off in the same request (its failed run count as it was) and the request commits, so a sign-in token the read renewed and the read's Connector Log row are kept. `set_routine_enabled` -> `{ok: true, data: RoutineDTO + watch}`: success `enabled: 1, watch: {ok: true, code: "ok" \| "empty", count, text}`; refused `enabled: 0, watch: {ok: false, code, count: null, text}` (show `watch.text`); `watch: null` when no read ran (switching off, another kind). The chat card's Confirm (`save_routine` action `on`) answers `{name, enabled: 0, note: "{text} The routine is off."}`; its card (precheck) reads no app. A save on the desk shows "{text} The routine is off." Refusals before any read (the app not on the agent's list, not connected, not a read action, the caps, a draft agent) still raise as before | ASSUMED |
| SC16 | Cursor choice: what the switch-on check saw becomes the routine's first poll (`trigger_state = {cursor, seen}`, the ids it saw, at most 500; the cursor from the item time when `time` is set), and the next poll is in 5 minutes. So only items newer than the switch-on start runs, and nothing that arrives between switch-on and the first poll is lost (before, the first poll after switch-on took everything there as old news, a gap of up to 5 minutes). The check at save keeps nothing | ASSUMED (orchestrator: cursor to now) |
| SC17 | Budget: no per-site or per-owner poll budget existed (only the switch-on caps of 10 a site and 3 a person and 10 routines a tick). New: at most 20 checks an hour per person (`WATCH_CHECKS_PER_HOUR`, redis `jarvis:agent_app_watch_check:<owner>:<hour>`), counting save and switch-on checks; over it the check reads nothing and answers `too_often`. When the cache cannot be read the check is allowed (the broker's own limits still hold) | ASSUMED |
| SC18 | A poll that finds no usable list (SC13 bad, except an answer with no list at all, which a poll takes as empty since apps often leave out an empty list) starts nothing, keeps the cursor and seen ids, and counts `bad` in `trigger_state`; from the 3rd in a row (`BAD_POLLS_BEFORE_NOTE`) every such poll asks for the skipped note, which goes out at most once a day per routine (so a note already taken that day by another skip is sent the next day): "Your routine {title} did not start: it can no longer find a list of items in what {app} sends back." (the note subject is cut at 140 characters) The routine stays on and keeps polling; a good poll clears the count. A first poll that finds no list stays a first poll (`unprimed`), so a later good answer is still taken as old news | ASSUMED (N = 3) |

## Amendments: start controls review fixes (2026-12-06, wave 18 follow-up 2)

App only (`trigger_apps`, `api_routines`, `start_controls`, `triggers`, plus a small change in
`self_routines.apply`). No new field, no migrate.

| # | Rule | Who decided |
|---|---|---|
| SC19 | `check_routine_watch(name)` (POST, routine owner only, the same "Routine not found." for anyone else; "You cannot use this agent any more." when the caller lost the agent) -> `{watch: WatchDTO \| null}`: ONE real read of the routine as stored (SC13), `null` when it does not start from an app event or names no app and action. Takes no lock and raises nothing after the read, so a start of the routine never waits on the app and a renewed sign-in token is committed. Counts against SC17. Never from a tool | ASSUMED (the task's fallback for F-B2) |
| SC20 | Masked fields (Frappe v16 `mask`): a condition may test a masked field only when the routine owner has the `mask` right at the field's permlevel (`meta.get_permlevel_access("mask", user=owner)`, never `get_masked_fields`, which reads the session user). Else it is left out of SC1 and refused at save, at switch on and on each event with the same words as a field the owner cannot read | ASSUMED |
| SC21 | An app event's data (SC9): only text keys of at most 140 characters, the time cut to 200 characters, and the event's data at most 64 KB as JSON (`trigger_webhook.MAX_BODY_BYTES`, the web call's body cap); fields past the cap are left out, the event and its id are kept | ASSUMED |
| SC22 | Wrong JSON types in the start settings get the plain sentence of the setting, never a server error: schedule keys (SC5), condition rows (`field` and `op` not text, a value that is a list or object, a number too big for a float), app arguments (a number too big for a float), a `since_arg` that is not text | ASSUMED |

## Amendments: site templates, storage (2026-12-07, TPL-2 slice S1)

App only (`jarvis/agents/site_templates/`: `strip`, `sharing`, `store`, `api`). NEEDS A MIGRATE:
two new DocTypes and two new fields on `Jarvis User Agent`; no patch (no existing row changes).
No wire change to admin, fleet or the plugin. Design: `plans/2026-12-07-templates-via-builder-design.md`
(sections 2, 3c, 7). Nothing in the app writes a template yet: "Save as template" (S2) calls
`store.save`; "Make from template" (S3) calls `store.read_snapshot` and `store.record_made`.

| # | Rule | Who decided |
|---|---|---|
| TS1 | DocType `Jarvis Agent Template` (autoname hash, `track_changes` 0: no Version history of a snapshot): `template_name` (Data 140, required), `template_id` (Data, unique, read only: `site.<slug>-<4 hex>`, a random suffix, no other template read; a clash of the unique index is tried once more with a new suffix; only the shipped import of S5 writes `aerele.<slug>`), `summary` (Small Text, at most 200), `origin` (Select `Site` / `Aerele`, read only), `version` (Int, read only: 1, then +1 on each save again), `framework_version` (Data, read only: `contract.FRAMEWORK_VERSION` at save), `source_agent` (Data, read only, permlevel 1: the maker's `agent_id`; owner only), `made_count` (Int, read only), `visibility` (Select `Private` / `Shared`, default Private), `access` (Table, permlevel 1, `Jarvis Agent Template Access`: `principal_type` User / Role, `principal` Dynamic Link, both permlevel 1), `snapshot_json` (JSON, read only: the portable form, TS3), `stripped_json` (JSON: plain lines of what was left out; counts only, never a stack, person or record name), `lint_json` (JSON, permlevel 1: findings at save; always `[]`, a save with a finding is refused), `checksum` (Data: sha256 of the canonical snapshot, `json.dumps(sort_keys, ensure_ascii=False, separators=(",", ":"))`; checked on every read: a mismatch is "This template is damaged and cannot be used."). No role has permlevel 1, so Desk and REST never show `access`, `source_agent`, `lint_json`; the store reads and writes them in system context. DocPerm: System Manager create, read, write, delete, report, export (no share, email, print); Jarvis User if_owner. One row per template, no version table (design D6, 2c) | design (ASSUMED there); review F7, F10, F12 |
| TS2 | `Jarvis User Agent` gains `template_id` (Data) and `template_version` (Int), both read only and no_copy. A display stamp only: written once, on the insert, when the caller sets `doc.flags.template_stamp` (the builder's make, S3); every other insert clears them and every save keeps the stored value. They are not sync fields: a stamp never marks the agent Pending | design 2c (TPLD 4b names) |
| TS3 | The portable form (`snapshot_json`), an ALLOW-LIST at every level (`strip.clean`; any other key is dropped, a list item that is not an object is dropped): `{format: 1, agent: {agent_name, description, instructions, avatar_shape, avatar_color, memory_enabled, web_enabled, files_enabled, routines_enabled, money_cap, apps: [app key], tools: [only for a legacy Custom agent], connector_actions: [{app, action}]}, skills: [{name, description, body}], routines: [{key: "r1".."r5", title, ask_first, max_items, max_model_calls, trigger: {type, cron, timezone, skip_holidays, holiday_list, event_doctype, event, event_condition}, steps: [{step, label, out, params}]}], questions: [{key, text, type, default, min, max, choices, doctype, used_in}]}`. Step `params` keep only the names the step's own schema lists (`step_registry` `params_schema`). `{{ask.<key>}}` marks a question's place. A connector action is kept by its app KEY, never the `Jarvis Connector` record | design 2d + 3c (see TS10) |
| TS4 | The strip table (design 3c) is `strip.AGENT_RULES`, `strip.ROUTINE_RULES`, `strip.PARAM_RULES`: `keep`, `strip`, `ask` (kept and offered as a question candidate) or `problem` (only as a question; a literal value blocks the save). Every field of `Jarvis User Agent` and `Jarvis Routine` has a row (a test fails for a new field). Kept: name, description, brief, look, memory / web / files / routines switches, apps, connector actions (by key), money cap (ask), own skills (no `copied_from`), a Custom agent's tool list; title, ask first, start kind (manual, schedule, document_event; any other kind becomes manual with a line), cron (ask), timezone, skip holidays, event type and event, event condition, item and model call caps, steps. Problems: `holiday_list`, a step's `to` and `name`, a link field in `defaults` (in child table rows too, `items.1.item_code`), and a literal record name in `filters` (a Link or Dynamic Link field, `name`, `owner`, `modified_by`; dict or list filters; operators `is`, `between`, `<`, `>`, `<=`, `>=`, `timespan` never hold a record), unless the value is a whole `{{ask.key}}` (`{{today}}` and `{{person.*}}` stay). Everything else is left out: company notes, level word, model, sharing, enabled / draft, ids, shell, Telegram, browser, computer, sync, old schedule, last run; routine owner, agent, enabled, Telegram group, run state, version, start settings, web call id and secret, golden cases. Only kept routine columns are read; a left-out column with a `stripped` line is read as set / not set. Memory, chats, runs, writes, logins and kept files are never read. The `stripped` line for stacks is a count: "Stacks are left out ({n}). Add them again on the new agent." | design 3c; review F5, F6, F12 |
| TS5 | Save checks (`store.save` / `store.check_snapshot`, all must pass): the caller's OWN, LIVE agent (`access.may_edit`, not a draft); at most 5 of the caller's own routines on that agent, each with a `completed` run of its current version; at most 20 skills, 5 questions, 20 templates per owner (counted under a lock on the owner's User row); name at most 140, summary at most 200; the agent's name, description and brief caps (and `agent_persona.owner_part_problems`); look (`avatar_shape` in `contract.AVATAR_SHAPES`, `avatar_color` `#rrggbb`), `apps` and `tools` plain keys, connector actions `{app, action}` plain keys; each skill's caps; each routine's title, key (`r1`..`r9`, unique), start kind, time zone (an IANA zone), event (`triggers.EVENTS`), record type (exists) and `step_registry.check_shape` with each question's default (or a sample) in place; every `{{ask.key}}` has its question and every question is used; questions `{key: [a-z0-9_]{1,40}, text <= 200, type number / text / choice / yesno / link, choices <= 20 of <= 140, doctype (an existing DocType) only for link, min / max only for number, default of the question's type (none for link), used_in <= 20 dotted places}`; snapshot at most 200 KB (bytes, UTF-8); zero problems (TS4) and zero portable findings (TS6). Refusal: "Fix the template before you save it ({n} to fix). First: {message}". A save or insert that meets another (a stale copy, a duplicate) is "This template changed while you were saving. Try again." Every write loads the row under a lock (`select ... for update`) S2 review (w31): questions: `choices` only on a choice question ("Only a choice question has choices."); a question's words and each choice must already be plain (no hidden or format character: "... must be plain words, with no hidden characters."; no `<` / `>`: "... cannot contain angle brackets."), refused, never rewritten; the name and summary lose hidden and format characters in `tidy` and refuse `<` / `>`; every number finite and below 10^18 ("A number in the template is too big, or not a number."); a question whose `{{ask.key}}` stands at a record place (`strip.record_places`: `trigger.holiday_list`, a step's `to`, `name`, a link field in `defaults`, a record field in `filters`, found from the snapshot, never from `used_in`) has no default ("The question {key} stands where a record of this site goes, so it keeps no default."); a save again (`name`) only from the agent the template came from (`source_agent`: "This template was saved from another agent. Save this agent as a new template."). `store.save(values={key: value})` (never stored) runs `fill_findings` after the fill: H2 "The question {key} covers only part of a name in {where}. Use the whole name." (a real name of the stored text that a value covers only in part, whole words, NFKC casefold; a value that holds the whole name is fine); M2 "The question {key} still stands in {where}: change it first." (a value anywhere in the filled snapshot except `questions`: every string and dict key, shapes too, casefold NFKC substring outside every `{{...}}`; a number as a whole token with "5,000", "1,00,000" and "5000.00" read as 5000; a number leaf equal to a number value). Exempt from M2 (residual, ASSUMED): booleans; number leaves at `format`, `*_enabled`, `skip_holidays`, `max_items`, `max_model_calls`; and, for a number value, a `cron` string and a date-shaped string (`2026-12-07`), which are made of small numbers. A caller with a `fill` must pass `values`; a caller that leaves them out skips H2 / M2 (the builder always passes them). | design 3a, 3b (ASSUMED there); review F4, F8, F9 |
| TS6 | Portable check (L6, STRICT, design D13): every text of the template (name, summary, every string in the snapshot and every dict key) is checked for a password, key or token, an email, a phone number, a chat handle, a record number, an account, card or chat number, and the up to 2,000 real names of the site (`stacks.env.site_names`). A value is skipped only at its own place when it passes its check there (`strip.SHAPES`: look, app and tool keys, connector actions, routine key, start kind, time zone, event, record types that exist, step name, step `out`, a step's `doctype`, `fields`, `order_by`, `key`, `*_from`, question key, type, record type, `used_in`); anywhere else it is text. Text and names are read after NFKC, with hidden characters removed and every run of white space made one space. Finding shape `{rule: "L6", level: "error", where, message}`; `where` is a dotted path, routines and questions by their key (`routines.r1.steps.2.params.template`, `questions.amount.text`). The check is best effort: every TemplateView carries `residual` Numbers too (S2 review M5, replaces TB6's builder copy): `strip.texts_of` reads every number (not a boolean) through `strip.number_text` (`abs`, never raises) under the phone versus amount rule: NUMERIC places (`agent.money_cap`, a step `limit`, `max_items`, `max_model_calls`, a `filters` value on a Currency / Float / Int / Long Int / Percent field, and a question default whose `{{ask.key}}` stands only, whole, in such places) check only 15 or more digits (an account); LOOSE (any other number in the snapshot) is a phone at 10 to 14 digits unless it has a fraction or ends in 000; STRICT (a question's `min` / `max`, and any other default) reads the whole part, so `-9876543210` and `123456789012.5` are phones. Residual risk: a phone number written as an amount in a numeric field, or one ending in 000 in a step setting, passes; a phone inside a free text string is still caught by the string patterns. Site names: `stacks.env.site_names` takes a share per record type (2,000 / 4, a share one type leaves goes to the next; review L7). | design 3b, 7; review F4, F5 |
| TS7 | Who: the owner writes (save, share, delete); nobody else, System Manager included. A person it is Shared with (a User row, or a Role they hold) reads it. Anyone else, and a missing template, get the SAME `PermissionError` "This template was not found." on every endpoint. Principals are stored and compared by their stored name (a case or accent variant resolves to it before the save); the list re-checks each shared row with the rule the open uses. A NEW share target must be an enabled System User with Jarvis access or a role that is not disabled, never Guest, All, Administrator (the people `api_agents.search_share_targets` offers); anything else is one sentence: "You can share only with people and roles from the list." At most 25 rows: "A template can be shared with at most 25 people and roles." When a save adds a role and the caller is not a Jarvis admin (System Manager, Jarvis Admin, Administrator), the roles on the list must not reach more than 50 enabled Jarvis users nor more than half of them, and none may be in `sharing.SITE_WIDE_ROLES` (Jarvis User, Desk User, Employee, Employee Self Service): "Only a Jarvis admin can share a template with everyone on the site. Share it with people or a smaller role." Named people do not count toward the audience. Every write goes through `store` (`flags.from_template_store`); a Desk, REST or import save, and a Desk or REST delete, is refused: "Templates can only be changed on the Agents page." Deletes are permanent (no Deleted Document). A Jarvis admin may take any template down (`store.remove`). `has_permission` and `get_permission_query_conditions` (hooks.py) select the same rows; `get_access_query_conditions` (hooks.py, on the access child table) selects only the caller's own templates' rows | design 3a, 7; site-wide and takedown = OPEN 2, ASSUMED pick B; review F1, F2, F3, F7, F11, F12 |
| TS8 | Endpoints, module `jarvis.agents.site_templates.api`, all POST, `@require_jarvis_user`, all refuse inside a tool call (reads too): `list_templates()` -> `[TemplateCard]` (own oldest first, then shared; `[]` while custom agents are off). `get_template(name)` -> TemplateView. `set_template_access(name, visibility: "Private" \| "Shared", access: [{principal_type: "User" \| "Role", principal}] or its JSON)` -> TemplateView (access that is not a JSON list: "The people to share with must be a list."; at most 20 calls per person per minute: "Too many changes. Wait a minute and try again.", `TooManyRequestsError`). `delete_template(name)` -> `{name}`. `remove_template(name)` -> `{name}` (a Jarvis admin only, else "Only a Jarvis admin can take a template down." before the name is looked at; works while custom agents are off). `export_template(name)` -> `{format, template_id, template_name, summary, version, framework_version, checksum, snapshot}` (a System Manager who can read it: else the TS7 not-found, then "Only a System Manager can export a template."). Every answer is `{ok: true, data}` | ASSUMED; review F11, F12 |
| TS9 | TemplateCard `{name, template_id, template_name, summary, origin, visibility, version, made_count, framework_version, mine, owner, by (owner's full name), may_export, may_remove, counts: {skills, routines, questions}}`. `may_export` and `may_remove` are the caller's own answers from the checks the export and remove endpoints already make (`store.can_export`: System Manager; `has_jarvis_admin_access`): flags for the screen, not a new rule (S4). TemplateView = TemplateCard + `{agent, skills, routines, questions, stripped, residual}` (the TS3 parts, the stripped lines, and the fixed line `residual` = "Jarvis checks for names, numbers and secrets, but cannot catch everything. Read it before you share."), plus for the owner only `{source_agent, access: [{principal_type, principal}], findings}`. To find people and roles for the share dialog the UI uses `api_agents.search_share_targets` | ASSUMED; review F5 |
| TS10 | Differences from the design, on purpose: 3c keeps `files_enabled`, `routines_enabled` and `connector_actions` though 2d's agent list does not name them (kept: 3c is the table); `ability_level` is NOT stored (3c: "derived again for the installer"); `trigger.holiday_list` is in the allow-list though 2d's trigger has no such key (3c makes it a link question, which needs a place); export is System Manager only (design 5a) where the task said owner; the stacks line in `stripped` is a count, where 3c says it names the stacks (review F6: the line reaches every sharee); `event_condition` offers no question candidate (3c: "a literal value is a question candidate"; left to S2) | ASSUMED; review F6 |
| TS11 | Activity log: `list_templates`, `get_template` SKIPPED `read`; `set_template_access`, `delete_template`, `remove_template` LOGGED `action` on `Jarvis Agent Template`; `export_template` LOGGED `export`. Share manifest: `not_chat_scoped` | ASSUMED |


## Amendments: change a routine from the main chat (2026-12-07, wave 26)

Live test 2026-12-07: "Change the Overdue digest routine to run at 10am" in the main chat. In 4 of 4
chats the model called `save_routine` with an own-chat `action` (`schedule`, `ask_first`,
`by_itself`, `on`) and was told to go to the agent's own chat; it could not read the stored steps
to re-send them. App and plugin descriptions only; no new field, no migrate, tool names unchanged.

| # | Rule | Who decided |
|---|---|---|
| RC1 | Partial update: `save_routine` / `propose_routine` with no `action` and `routine` (id, or exact title on that agent) take what the call leaves out from the stored routine: steps (when neither `steps` nor `template` is given), title, `ask_first`, and the trigger. A `trigger` of the stored kind (or with no `type`) is merged over the stored one (the model's call only, never a sealed call), so a left-out timezone or holiday setting stays. The sealed call is still the full call, so the card, `seen`, the locked write and the fixed point are unchanged. | lead (ASSUMED) |
| RC2 | `propose_routine(agent, routine)` with nothing else returns that routine as stored: `steps`, `trigger` and `ask_first` in the form `save_routine` takes, plus `when` and `plain_steps`. | lead (ASSUMED) |
| RC3 | An update that changes nothing parks no card (it would only switch the routine off): `builder.NOTHING_CHANGES`. | lead (ASSUMED) |
| RC4 | Two of the person's own routines on the agent with that title: a question naming their ids (`builder.SAME_TITLE`), never a guess. Someone else's routine and a missing one keep the one sentence `builder.ROUTINE_NOT_FOUND`. | task |
| RC5 | The update card gains `diff`: `[{label, from, to}]` for Title, When, Changes (asks first or by itself) and Steps (count; ", changed" for the same count), only what changes. Both PendingCards and the Telegram text show "label: from -> to"; a card without `diff` shows the old "New title" and "Now" lines. | task |
| RC6 | Main chat refusals teach the route (`self_routines.MAIN_ROUTES`, raised as `MainChatRoutineRefused`, fixable, no admin hint): `schedule`, `ask_first`, `by_itself` name propose_routine then save_routine with no action; `on` says it cannot be switched on from the main chat and "Open the agent, then its Routines, and switch it on."; `run` names try_routine; `list` names propose_agent (each agent's `my_routines`); `runs` names try_routine; any other action says to ask in the agent's own chat. On the change path, the agent miss (`builder.ROUTINE_AGENT_NOT_FOUND`), "give a template, or the steps" and the title clash also name `propose_agent` or `routine`. | task |
| RC7 | Switching on stays own-chat only (Amendments 23 (d), ASSUMED there; the action takes its agent from the session, never from an argument). The save note says where: in an agent's chat (a Confirm marked by `_own_records.CONFIRM_FLAG`) the `on` action; in the main chat, test with try_routine and "Open the agent, then its Routines, and switch it on." | task; rule unchanged, owner may revisit |
| RC8 | A changed routine is still saved switched off (`routine_store.save_routine(..., switch_off=True)`) and its `version` goes up by the W14 rule (steps, start or `ask_first`; a title alone does not). | unchanged |

## Amendments: save an agent as a site template from the builder chat (2026-12-07, TPL-2 slice S2)

App: `jarvis/agents/builder_templates.py`, branches in `builder.py`, the tool wrappers, both
PendingCards, `actionSummary.js`, `telegram_cards.py`. Plugin: one schema property `template` on
`propose_agent` and `save_agent` (a separate commit, deployed AFTER the app). No new tool, no new
field, no migrate. Design: `plans/2026-12-07-templates-via-builder-design.md` section 3.

| # | Rule | Who decided |
|---|---|---|
| TB1 | `propose_agent` and `save_agent` take `template` (an object; on the routine tools `template` stays a starter key). Save mode: `{save: true, name?, summary?, routines?: [routine id or exact title], again?: template_id or row name, questions?: [{key, text, value, type?, choices?, doctype?, min?, max?}]}`. Any other key is dropped. `{use: ...}` is the S3 use mode (TU1); both `save` and `use` refuse `builder_templates.BOTH_MODES`. `template` with any card field, `agent_name`, `enabled` or `live` refuses (`ONLY_TEMPLATE`). `agent` is the person's own LIVE agent (id or exact name); a missing agent and another person's get the same `store.AGENT_NOT_FOUND` + "propose_agent with no details lists your agents." S2 review (w31): `again` only for a template whose `source_agent` is this agent ("This template was saved from another agent. Save this agent as a new template. Call propose_agent(agent=<id>, template={"save": true}) without again."). At most 30 template checks (`propose_agent` and the `save_agent` precheck in template mode, never the card build or Confirm) per person per minute, copied from `site_templates.api._rate_limit` (cache, per person, Redis trouble never blocks): "Too many template checks. Wait a minute, then call propose_agent(agent=<id>, template={"save": true}) again." Every thrown refusal on this path ends with a next call: when a message names none, " Then call propose_agent(agent=<id>, template={"save": true}) again." is added (`NEXT_CALLS`). | design 3b, D7 |
| TB2 | The server fills what is not given: `name` only on a save again (the template's); a first save with no `name` refuses `NAME_NEEDED` "Give template.name: the name the person asked for, or ask them. ..." (wave 31, never the agent's name). `summary` = the agent's description (save again: the template's); empty refuses `SUMMARY_NEEDED` while `REQUIRE_SUMMARY` (ASSUMED True). A first `save_agent` with no `questions` key while candidates exist refuses `QUESTIONS_FIRST` with the values (at most 5); `questions: []` means none; a refusal with problems carries `CANDIDATES_LINE` too, `routines` = every routine the person owns on the agent, oldest first (ASSUMED, `DEFAULT_ROUTINES`), more than 5 is a problem. Save again only with `again` (ASSUMED, `AGAIN_KEY`); the answer lists the person's templates from this agent as `saved_before: [{template, template_name, version}]` | ASSUMED |
| TB3 | `propose_agent(agent, template={save: true, ...})` answers `{valid, problems, agent, agent_name, template: {name, summary, version, again}, routines: [{routine, title, when}], candidates: [{value, where, place}], questions, stripped, residual, saved_before?, note}`. It never writes. `note` names the next call (`save_agent(agent=<id>, template=...)` when valid; else how to fix and `propose_agent` again; "Make at most 5 candidates..." when there are candidates and no questions) | task |
| TB4 | A question names the VALUE. The server puts `{{ask.<key>}}` at every place it stands, an allow-list only: a whole word in the brief, the description, a skill body or description, a step `prompt` or `template`, the trigger `event_condition`; a whole value in `money_cap`, the trigger `cron` and `holiday_list`, and the step settings `limit`, `settings`, `filters` (compared values only, never a field or operator), `to`, `name`, `defaults`. `True` never equals 1; text already inside `{{ask.*}}` is not touched. `used_in` is the server's (dotted places, `routines.r1.steps.1.params.limit`); a model `used_in` or `default` is ignored. `type` defaults from the value; `default` = the value (a link question has none; a text or choice question whose value is a name, address or secret keeps none, so "turn it into a question" ends valid; a number default that reads as a phone or account number blocks, TB6); `value` is sealed but never stored. A value that stands nowhere is a problem: "The question {key}: the value {value} is not in the agent. Use a value from candidates, or leave the question out." S2 review (w31): a text, choice or link value has at least 2 characters and no `{{`; `choices` only on a choice question, cleaned (`builder.clean_label`), 1 to 20, and holding the value; `min` / `max` only on a number question, numbers (a numeric string is read as one); the question words and the summary pass `builder.clean_label` (hidden and format characters out, `<` / `>` refused). Text inside ANY `{{...}}` (`{{today}}`, `{{person.x}}` too) is never replaced. A question whose placeholder stands at a record place keeps no default whatever `type` the model sent (H3). `NOT_IN_AGENT` shows "(hidden, looks like a key or phone)" for a value that looks private. The propose answer shows such a value (in `questions` and `candidates`) as the same hidden words (L2). | design 3b |
| TB5 | Problems, all listed at once in plain words: each routine not tried in its current version (`store.NOT_TRIED` + "Call try_routine(routine=<id>), or leave it out of template.routines."), caps, question shape, every strip-table problem (prefixed "The routine <title>:"), every portable finding (L6, strict), then the store's own `check_snapshot`. A finding names the kind and the place, never the value, except a real name of the site: "The instructions name a customer: Acme Traders. Take the name out, or turn it into a question." (kind from Company / Customer / Supplier / Employee; else "..., a real name on this site."). Email, phone, handle, record number, account number: "{Place} hold(s) {kind}. Take it out: a template must work for anyone." Secret: "{Place} hold(s) what looks like a password, key or token. Take it out." A routine or skill whose own title or name holds the finding is named by number S2 review M1 (w31): the name and its kind are echoed only for a finding in the stored agent, skills or routines AND when the person can read that record (`frappe.get_list` as the session user on Company / Customer / Supplier / Employee): "{Place} name(s) a customer: <name>. Take the name out, or turn it into a question."; else "{Place} name(s) a real person or company of this site. Take the name out, or turn it into a question."; in text the model wrote (template name, summary, a question) no name, no kind and no lookup: "{Place} name(s) a real person or company of this site. Use other words." The store's H2 / M2 findings are worded with the plain place ("... still stands in the title of routine 1: change it first."). At most 20 findings are worded (and looked up); the rest are counted: "And {n} more like these." Model and stored text in a refusal has `<` / `>` escaped (L3). | task |
| TB6 | Security review fix: the portable check reads strings only, so EVERY number in the snapshot (a question's `default`, `min`, `max`; `money_cap`; numbers in step settings; caps) is also checked in its text form (`builder_templates._number_texts`). Booleans carry nothing; every other value is a string the store already checks SUPERSEDED by the S2 review (w31, M5): the number check moved into the store (`strip.texts_of`, TS6); `builder_templates._number_texts` is deleted. | review (coordinator) |
| TB7 | `save_agent(agent, template)` parks no card while any problem stands: "This agent cannot be saved as a template yet ({n} to fix): ... Fix them with the person: ... Then call propose_agent(agent=<id>, template={...}) again." The sealed call is `{agent, template: {save, name, summary, routines, questions (with value, default, used_in), again?, version, seal}}` (`version` = the version the card saves, read by `describe`), a fixed point of `precheck`. `seal` = sha256 of the filled snapshot, the stripped lines, name, summary, version, target template and each question's value; a model `seal` is ignored. ASSUMED: the agent's and routines' `modified` are NOT sealed (sync and run bookkeeping move them); the seal covers everything the card shows and the save stores S2 review L4 (w31): the seal also covers the target template's `visibility` and its sorted access rows, so a share change after the card refuses at Confirm. | design 3b step 5 (changed) |
| TB7b | S3 review F12 / F13: the sealed `template` also carries `agent_name` and `shared_with` (the server's, in `SAVE_KEYS`, a model value is overwritten); `describe` reads them, so the line never reads live rows (an older sealed call without them still does). `NOT_SAVE` ends with ' To make an agent from a template: template={"use": ID}.' | review |
| TB8 | Confirm: no `seal` is no confirmed call (`PermissionDeniedError`, names save_agent). It builds the plan again from the stored rows; a different seal refuses "This agent or its routines changed after the card. Nothing was saved. Call propose_agent(agent=<id>, template={...}) again, then save_agent for a new card." before anything is written; the store's `fill` checks the same snapshot again before its insert. It saves only through `store.save` (every TS5 check again, as the person, inside `builder.write_scope`). A store refusal gets "Nothing was saved. Call propose_agent(...) again." Result: `{doctype: "Jarvis Agent Template", name, template, template_id, template_name, version, created, agent, agent_name, spa_route, note}` | task |
| TB9 | Card kind `template` (never a key `draft`): `{kind, action: create | update, agent, agent_name, name, current_name, summary, version, brief (bool), skills: [name], routines: [{routine, title, when}], questions: [{key, text, now ("" for a link question), where (plain places, shown as "Used in")}], stripped, residual, shared_with, sharing}`. `sharing` = "Only you see it. Share it on the Agents page." or, on a save again of a shared template, "It is shared with {n} people or roles. They see this new version." Desktop and phone PendingCard show it (left-out lines folded); `actionSummary.CARD_KINDS` has `template`. Telegram: `telegram_cards.self_card_text` has a `template` branch, but no live path parks it (`save_agent` is not a Telegram tool) S2 review (w31) card fields: `apps: [app key]`, `connector_actions: ["app: action"]` (shown with the "Can change or send" badge, as the agent card), `money_cap` ("" when none, the number, or "Set by a question"), each routine `{steps: n, ask_first: bool}` (shown "n steps · Asks you first" or "Runs without asking"), each question `{choices: [..], range: "Between 1 and 500" | "At least 1" | "At most 500" | ""}` and `now` = "(hidden, looks like a key or phone)" for a value that looks private; `where` adds " (n times)" for a place used more than once. Telegram text has the same lines. | design 8, D16 |
| TB10 | Summary line (`describe_save`, what an old client shows with the raw preview): "Save agent <name> as the template <name>, private" or "Save a new version of the template <name> (version <n>) from agent <name>". Receipt: "Saved the template <name>", link "Open the agent". The line describes the sealed call only (its `name` and `version`), so it is the same before and after Confirm (wave 31). Answers and receipts on the template and routine paths carry `ids_note` = `builder.IDS_NOTE` "Ids are for calls only. Tell the person names and titles, never an id."; `propose_routine` names the agent (`agent_name`) S2 review L9 / M3 (w31): a save again of a shared template adds ", shared with <n> people or roles: they see this version" to the line. | task |
| TU1 | Use mode (TPL-2 S3, `builder_template_use`): `propose_agent` / `save_agent` take `template={use: <template_id>, answers?: {key: value}}` with no `agent`; besides `template` only `agent_name` and `tests` (ASSUMED, `EXTRA_KEYS`); from another person's template `agent_name` is needed (`NAME_NEEDED`: their default name would reach the summary line unfenced); `agent` refuses `WITH_AGENT`, any other setting `ONLY_KEYS`; unknown keys inside `template` are dropped, never sealed. `propose_agent()` with no details lists `templates`: at most 10 (ASSUMED, `MAX_LISTED`), own first, `{template, mine, version, routines, questions}` plus `name`, `summary` for own, `about` (fenced JSON of name, summary, by) for another person's | design 4, 6e; D15 ASSUMED |
| TU2 | Read: only a template the person may read (`store.readable_row`: own, shared, site-wide); a missing one and a not-shared one both answer `sharing.NOT_FOUND` + the list call. The stored form is checked again on every read: checksum (`DAMAGED`), the `strip.clean` allow-list, plain labels, `store.check_snapshot`; any failure is the one sentence `FAILS_CHECKS` "This template does not pass today's checks, so it cannot be used. Ask its owner to save it again. ..." (never the store's words, which can quote the template) | design 7 |
| TU3 | `propose_agent(template={use})` answers `{valid: false, template: {template, version, mine}, ids_note, answer_keys, answers_needed, details, note}`; `details` = `{name, summary, by, questions: [{key, text, type, choices?, min?, max?, doctype?, default?}], routines: [{title, when, steps, asks_first}]}`, a dict for the person's own template, else that dict as JSON inside the untrusted fence with `details_note`. Never the brief, a skill body or a step's settings | design 7 |
| TU4 | Answers: every question needs one (ASSUMED, `ALL_ANSWERS_REQUIRED`: a default is a suggestion). number (finite, within min / max), yesno (a boolean), choice (one of `choices`), text (1 to 200 chars, one line, plain, no `<`, `>`, `{{`), link (a record of its `doctype` the person can open, read by `frappe.get_list` as them; missing reads the same). Keys the template does not ask are a problem by count only (`UNKNOWN_ANSWERS`), never echoed. Each answer is put in place of every `{{ask.key}}` in one pass (a whole value keeps its type); a placeholder left over is `FAILS_CHECKS` | design 4b |
| TU5 | With answers, every check of a hand-built agent and routine runs as the person: `builder._check_agent` on the draft (caps, money cap, tools, apps, skills), each app action on the person's own connection (`NO_CONNECTOR`), each routine through `builder.routine_rows` against the unsaved draft (`check_steps`, start kind, tool allow-lists), the schedule, and `frappe.has_permission` on each step's record type (read, plus create / write for create, update, upsert: `CANNOT_READ`); the agent cap (`user_agents.MAX_PER_OWNER`, `FULL`). All problems are listed together; for another person's template a problem that may quote it is fenced, and the `save_agent` refusal gives the count only (`CANNOT_MAKE`) | design 4c |
| TU6 | ONE card (OPEN 1, ASSUMED pick B, `ONE_CARD`): kind `agent`, action `create`, the hand-built agent card (`builder.agent_card_of`) of a new DRAFT, plus `from_template: {template, name, version, by}`, `answers: [{key, text, answer}]`, `routines: [{title, when, steps, ask_first, ask_first_forced}]`, `routines_off: true`, and `instructions.folded: true` (the brief in full, folded). A routine of another person's template always asks first (ASSUMED, `FORCE_ASK_FIRST`). Telegram text: `telegram_cards._from_template_text`. Summary line: "Create agent <name> from a site template, as a draft with its routines off" | design 4d, 7 |
| TU7 | The sealed call is `{agent_name, tests?, template: {use, answers, seal}}`, a fixed point of `precheck`; `seal` = sha256 of the template row, id, version, checksum, mine, answers, agent name, description, fields and each routine as checked. Confirm without a seal refuses `NOT_CARDED`; a changed seal (a new version, other answers, a changed setup) refuses `CHANGED` and makes nothing | design 4e |
| TU8 | Confirm, in one savepoint: `api_agents.create_card(draft=True, description, template_stamp=(template_id, version))`, then each routine through `builder._routine_draft` and `routine_store.save_routine` (switched off), then `store.record_made`. Any failure rolls all of it back (`MADE_NOTHING`). Receipt: `{doctype, name, agent, agent_name, created, enabled, ability, draft: true, template, template_version, routines: [{routine, title}] (title only from the person's own template), spa_route, ids_note, note}`. Nothing switches on; the agent stays a draft | design 4e |
| TU9 | Every refusal on the use path names the next call (`propose_agent`, `save_agent`, `propose_routine` or `try_routine`). The save and use checks share one rate limit (`CHECKS_PER_MINUTE`) | task |
| TU10 | S3 review F1 (card, never sent to the model): the use card adds `description`, `money_cap` ("" or the number), `routines_allowed` (only when the template sets it), `skill_texts: {label: "Skills (n): read before you confirm", items: [{name, description, body}]}` (full bodies), `instructions.label` "Instructions: read before you confirm", and per routine `details` (full lines from `step_words.full_details`: "Step n, the prompt: ...", "the message", "the check", "only records where" (filters in words), "in the order", "to", "sets", "settings", "checks"; plus "Schedule: <cron>", "Starts only if: <condition>", "Skips the holidays in <list>", "At most n items a run", "At most n model calls a run"), `raw` (JSON of every setting with no words) and `details_label` "Settings (n): read before you confirm". Desktop and phone fold each in `<details class="jv-pcard-expand">` / `jv-pc-expand`. An answer is shown whole (cap 200). Telegram: the same lines; a text over one message is never cut: no Approve button and `telegram_cards.TEMPLATE_TOO_LONG` "This agent from a template has more text than one message can hold. Open the card in Jarvis on the web and read all of it before you confirm." | review |
| TU11 | S3 review F2 + security review: an agent whose text may be another person's (`store.foreign_agents`) has that text fenced (`MADE_SOURCE`) in main-chat answers. Worked out LIVE from the stored stamps, never a stored mark (no new field, no migrate): an agent's stamp names a template; a template is the person's own text only when it exists, they own it, and its `source_agent` exists, is theirs, and is hand-built or stamped with a template that is again their own text, along the whole chain (`store.foreign_templates`, one read per hop for the whole set, at most `MAX_ORIGIN_HOPS` = 25). Anything else fails closed (another owner, a deleted template or source agent, a chain too long). Fenced: `propose_agent()` `reuse` rows drop `job`, `my_routines` holds routine ids and `about` holds `{job, my_routines: [{routine, title}]}`; `propose_agent(agent=...)` `preview`; `propose_routine` on an update answers `{routine, agent, agent_name, ask_first, changes, details (fenced), details_note, note}` (`UPDATE_PROPOSED_FENCED`); `try_routine` keeps `run, routine, status, finished, changes_total, note` and fences the rest in `details`; the `save_routine` receipt `title` is ""; the summary line is "Change a routine of agent <name>..."; save-as-template (`builder_templates.propose`) moves `problems`, `routines`, `candidates`, `questions`, `stripped` into fenced `details` and a refusal gives the count only (`CANNOT_YET_FOREIGN`, `QUESTIONS_FIRST_FOREIGN`). The person's own template that is not their own text (`own_text` false) is used as another person's: fenced, routines forced to ask first, a name needed and never the template's, the store's words never echoed. | review, security review |
| TU12 | S3 review F3 / F5 / F9 / F11: `store.check_snapshot` (save and every read) refuses a hidden character (`HIDDEN_CATEGORIES` Cc, Cf, Cs, Co, Cn; line break, tab, carriage return allowed in long text, not in `ONE_LINE_PLACES`) anywhere in the snapshot, keys included: `HIDDEN_TEXT` "The template holds hidden characters at {place}. Take them out, then save it again."; a number or yes or no question alone in a text place (`TEXT_ONLY_PLACES`, `NOT_TEXT_QUESTION`); more than `MAX_CONNECTOR_ACTIONS` = 50 app actions. On read the owner gets `OWN_FAILS` "Your template does not pass today's checks, so it cannot be used: {reason} ..." (others: `FAILS_CHECKS`); a missing record type gives `NO_RECORD_TYPE` "This template uses a record type this site does not have, so it cannot be used here. ..."; a template with a hidden character is not listed to others; the owner's name (`by`) is cleaned. An old row with a non-text value in a text place, or a wrong kind at the agent or routine check, is `FAILS_CHECKS`, never a crash. A number answer is checked for size before `isfinite` (F7); a record answer is the record's stored name (F17); one connector read per app (F9). | review |
| TU13 | S3 review F4 / F8: Confirm takes the person's User row lock, then the template row lock (the order of every template write), then reads with `FOR UPDATE`: the template's owner, visibility, version and checksum, its access rows, and the person's agents. A change refuses `CHANGED`, a lost share or a disabled owner `NOT_FOUND`, a full count `FULL`, before any write. The per-site cap (`MAX_PER_SITE`, 20 agents) is locked since TPL-2 left L3 (see TL3). | review |
| TU14 | Wave 33 (live): `FULL` on the use path is "You have {cap} agents, the most you can have. Tell the person: delete one on the Agents page first. Then call propose_agent(...) again." (C) For another person's template an `agent_name` equal to the template's name or its agent's name (NFKC, any case) is a problem `NAME_IS_TEMPLATES` "Ask the person what to call the new agent. Then call save_agent(...) with agent_name." (`REFUSE_TEMPLATE_NAME`, ASSUMED True). The hand-built path has no rule on a name already in use, so none is added. `ask_first` next to `template.use` refuses `ONLY_KEYS`. (D) A first template save under a name the owner already uses (NFKC, any case) is a problem `builder_templates.SAME_NAME` naming the two next calls (`again` with that id, or another name); no card. (A) TemplateCard `owner` (the e-mail) is "" for anyone but the owner and a Jarvis admin; `by` stays. `get_template` keeps `agent.instructions` for every reader who may use the template (decision: a person reads what they install). | live wave 33 |
| TU15 | F14 (ASSUMED, owner decision pending): `sharing.HIDE_WHEN_OWNER_DISABLED` = True: a template whose owner is disabled is not listed and reads `NOT_FOUND` for everyone else (list, read, use, Confirm). One constant to flip. | review |
| TU16 | W36 (live check, wave 34): the answer that still has open questions (and any answer where the name is open) adds `ask`: the jarvis-ask questions to copy as they are, `[{q, type: text | single | select | yesno | link, options?, doctype?}]`, one per open template question (number and text become `text`; choice becomes `single` with `options` = choices, `select` over 8; yesno; link with its `doctype`, else `text`). When the call carried no `agent_name`, or another person's template got its own name, `{q: "What should the new agent be called?", type: "text"}` is FIRST (`NAME_QUESTION`); a template with no questions still gets that one entry, and `ASK_NAME_NOTE` is added to the note. For another person's template `ask` is the same fenced JSON string as `details` (`FENCE_NOTE` names it); the person's own text is a plain list. `ASK_NOTE`: "Nothing is made. Copy `ask` as it is into ONE jarvis-ask block ... Then call propose_agent(...) with the answers and agent_name." Both parsers (`chatAsk.js` `parseAsk`, `chat_asks.parse_ask`) also read the question text from `text`, options from `choices` when `options` is no list, turn `number` / `int` / `float` / `currency` into `text`, and `choice` into `single` (`text` with no options) | live wave 34 |

## Amendments: shipped site templates (2026-12-07, TPL-2 slice S5)

App: `jarvis/agents/site_templates/shipped.py`, the folder `jarvis/agents/agent_templates/`, `hooks.py`,
`install.py`. No new DocType or field, no migrate, no new endpoint. Design:
`plans/2026-12-07-templates-via-builder-design.md` section 5a (steps 4 to 7), OPEN 2 pick B, OPEN 3 pick A.

| # | Rule | Who decided |
|---|---|---|
| TS-SHIP1 | Export: `export_template(name)` (TS8) now returns the FILE content of a shipped template: `store.export` (a System Manager who can read the row, else the TS7 not-found, then "Only a System Manager can export a template."; no owner, sharing, source agent, findings or row name) with `template_id` rewritten to `aerele.<slug>` (`shipped.shipped_id`: the slug of `template_name`, at most 60 characters, no random suffix). `checksum` is the one `store.checksum` of the snapshot alone, so the new id does not change it. `shipped.file_text(data)` is the stable JSON text a dev tool writes to `jarvis/agents/agent_templates/<slug>.json` (the file name must equal the id's slug). Never edited by hand. | design 5a step 4 |
| TS-SHIP2 | Import: `shipped.sync_shipped()` reads every `agent_templates/*.json` in system context (`db.get_value` by `template_id`; written as Administrator through the controller with `flags.from_template_import`), sorted, idempotent, one savepoint per file. A file is skipped, with one `frappe.log_error(title="Shipped template skipped")` (file name and reason, never the text), when: it is not JSON; its keys are not exactly `format, template_id, template_name, summary, version, framework_version, checksum, snapshot`; the id is not `aerele.<file name>`; the snapshot holds a key `strip.clean` would drop; the checksum does not match; `store.tidy` or `store.check_snapshot` (the save checks of TS5 and the portable check TS6) refuse it; or a row that is not origin Aerele already holds the id (a Site row is NEVER overwritten). `check_snapshot(..., private_names=[])`: the names of the site it lands on are not checked (the text is Aerele's; a customer called like a word in it would otherwise lose the template). | design 5a step 6; ASSUMED for the names |
| TS-SHIP3 | The row: `origin` Aerele, `owner` Administrator, `visibility` Shared with one access row, role `Jarvis User` (the import skips the site-wide share rule of `sharing.validate_access`), `source_agent` empty, `stripped_json` and `lint_json` `[]`, `version`, `framework_version` and `checksum` from the file, `made_count` kept on an update. Same version and checksum already stored: nothing is written. A different version or checksum updates the same row. It also lands while custom agents are switched off (the controller skips `require_enabled` for the import only). | design 2c, 5a step 6 |
| TS-SHIP4 | Only the import writes an `aerele.` id or origin Aerele: `before_insert` turns every other new row into `site.<slug>-<hex>` / Site; `_keep_id` restores both on a save; and any save of an Aerele row without `flags.from_template_import` is refused ("Templates can only be changed on the Agents page."). A Jarvis admin can still take one down (`remove_template`); the next migrate imports it again. | design 2c, section 7 |
| TS-SHIP5 | Origin is followed live: `store.foreign_templates` counts a template as the person's own text only when its stored `origin` is Site (and the rest of TU's chain holds). A shipped (Aerele) template, or any row whose origin is empty or unknown, is FOREIGN to every person, its maker and Administrator included: its text stays fenced, ask first is forced, and agents made from it are foreign (`store.foreign_agents`). | design section 7 (fail closed) |
| TS-SHIP6 | Hooks: `jarvis.agents.site_templates.shipped.after_migrate` in `hooks.py` `after_migrate`, and called from `jarvis.install.after_install` (a fresh install never runs `after_migrate`). The hook wraps `sync_shipped` in try / except and logs `frappe.log_error(title="Shipped templates sync failed")`: a fault never breaks a migrate or an install. Test: `jarvis/tests/test_agents_shipped_templates.py` (also checks every committed file's checksum). | design 5a step 6 |

## Amendments: date math in routines (2026-12-07, G7)

App: `jarvis/agents/steps/placeholders.py`, `checks.py`, `steps/flow.py`, `step_registry.py`,
`step_words.py`. No new DocType or field, no migrate, no new endpoint.

| # | Rule | Who decided |
|---|---|---|
| DM1 | Run-time date placeholders, filled once per run from the run's one `{{today}}` (the site's date, `YYYY-MM-DD`): `{{today-N}}` and `{{today+N}}` (N a whole number 0 to 3650, no spaces, no leading zero), `{{week_start}}` (the Monday of this week) and `{{month_start}}` (the 1st). Same value positions as `{{today}}` (filter values, prompts, defaults, notice words, calculation settings). Anything else that starts like a date (`{{today - 7}}`, `{{today-7.5}}`, `{{today-3651}}`, `{{week_start+1}}`) is refused at save with a sentence that lists the forms. A number question gives N at make time: `{{today-{{ask.days}}}}` becomes `{{today-7}}` (`fill_ask`); a fraction, a negative number or more than 3650 days is then refused at save. The card, the plan and the writes read the same filled copy. | G7; ASSUMED: week starts on Monday |
| DM2 | `check.rule` rule `keep_if:<field><op><number>` (op `>`, `>=`, `<`, `<=`; no spaces; number up to 15 digits and 6 decimals, may be negative), for example `keep_if:days_overdue>30`. Keeps the items whose number field passes; the field may be a read field or a key a calculation made. Refused at save when the text is not that shape (the sentence lists the checks and an example), when the items do not give the field (the sentence names the keys and says to add a Calculate step with `keep` that field), or when the steps before say it is not a number (a read field that is not Int, Float, Currency, Percent, Long Int, Rating, Duration or Check; a calculation that answers with a record). At run an item that does not pass goes to the exceptions with code `skipped` (as `check.exists`); an item with no number in the field (missing, empty, text, true or false) is an exception with no code and is never kept. Numbers compare as Decimal ("1,200.50" is 1200.5). A think step cannot list it as a validator (`rule_ok` is false). | G7 |

## Amendments: money cap on chat writes (2026-12-07, BASE-6 chat half)

App: `jarvis/agents/chat_money_cap.py`, `api._run_tool`, `steps/plan.py` (`cap_line`),
`telegram_cards.py`, `frontend/src/lib/actionSummary.js` (`cardWarningOf`). No new field, DocType or endpoint.

| # | Rule | Who decided |
|---|---|---|
| MC1 | In a user agent's chat (web, dashboard or Telegram; not the main chat, not a routine run) a `create_doc`, `update_doc`, `submit_doc`, `amend_doc` or `apply_workflow_action` whose amount is above the agent's `money_cap`, or cannot be worked out (foreign currency, a total elsewhere, a record made with `mapped_from`, a record that cannot be read, any error, an agent or cap that cannot be read), is added to `_must_card`: it parks its confirm card in every mode (auto mode, "confirm all", an armed macro, an approved skill run). It is never refused and never blocks; the person's Confirm is the answer. A batch (`docs`, `updates`, `names`) is priced per record (cut at the batch maximum) and each line is numbered "Change n:". A submit, amend or workflow action is priced as an update that changes nothing (the stored record). The rule is `plan.cap_line`, the one `over_cap` uses for routines. The card gets `warning.money_cap` (the line or lines, then "Confirm to go ahead, or cancel to stop."), shown first on the card's warning line by `cardWarningOf` (desktop and phone); the same text is `preview.money_cap` (read by the model and added to the Telegram text; a Telegram text that no longer fits one message has no Approve button). Cap off (0): nothing is priced. A delete, cancel, run_method and send_email are not priced (the first three lower or have no amount, and an agent chat already cards them). Test: `jarvis/tests/test_agents_chat_money_cap.py`. | BASE-6 (M-115 Q7 ACCEPTED-PICK: above the cap always a card); ASSUMED: workflow action and amend covered, wording |

## Amendments: app safety basics (2026-12-07, SLC-S4a, slice 1)

App: `jarvis/chat/app_taint.py`, `jarvis/connectors/plain_errors.py`, `tools/call_connector.py`,
`tools/list_connector_actions.py`, `agents/trigger_apps.py`, `api._run_tool`, `agents/telegram_cards.py`,
`frontend/src/lib/actionSummary.js` (`cardWarningOf`, shared by both `PendingCard.vue` files). No new field,
DocType or endpoint, no migrate. Test: `jarvis/tests/test_agents_app_taint.py`, `jarvis/tests/test_connector_tools.py`.

| # | Rule | Who decided |
|---|---|---|
| AT1 | An app's answer that reached the agent with no card marks the chat: `call_connector` calls `app_taint.mark(session_key, app label)` for an answer that is `ok`, or an error whose code is in `APP_ERROR_CODES` (the app's own words), and only when no person confirmed the call (`approval.is_person_confirmed`). A call the person confirmed on a card marks too, where its answer goes back to the agent: `actions_api._confirm_receipt_text` (a `call_connector` receipt whose envelope is ok or an app-words error) calls `app_taint.mark_conversation(conversation, connector key)`, which reads the conversation's `session_key`, same key and life (the person confirmed making the call, not the app's answer). A routine run (`in_agent_routine`), no session key, and an error the bench wrote never mark. The marker is the Redis cache key `jarvis:app_read:<first 32 hex of sha256(session key)>` (per site, through `frappe.cache`), life 15 minutes (`TTL_SEC`), value the last 3 distinct app labels (each cut at 60 characters, one line). The key is the plugin session key of ONE chat of ONE person (`Jarvis Chat Session` binds it to the user), hashed so the bearer is not in a key name: it cannot reach another chat or person. A shared or group chat has one marker (one model context). No turn id exists in a tool call, so a read in an earlier turn of the same chat still marks (it may over-mark, never under-mark) | design 2; ASSUMED (key, lifetime) |
| AT2 | `api._run_tool` asks `app_taint.lines(tool, is_write)` next to `chat_money_cap.lines`. A hit adds to `_must_card`: every change of that chat that parks a card (a `_WRITE_TOOLS` tool in the gate, except `run_import`, which a forced card would refuse) parks its confirm card in every mode (auto mode, "confirm all", armed macro, approved skill run) for the marker's life. The card is not used up by a card: a rejected card must not free the next change. A safe read of an app (`_connector_safe_read`) still runs with no card. It never blocks or refuses; a marker that cannot be read is a generic line ("This may have come after reading an app. Check that you asked for it."), so a card | design 2; ASSUMED (not used up) |
| AT3 | The line is "This came after reading <app>. Check that you asked for it." (apps joined "a, b and c"). `app_taint.attach` puts it on `card.warning.app_taint` (the card's one warning line, shown after `money_cap` by `cardWarningOf` on desktop and phone: no change to either `PendingCard.vue`) and on `preview["app_taint"]` (read by the model and added to the Telegram text), before the park, so the seal covers it. Telegram: `telegram_cards.park` adds the line (HTML-escaped) to every card text, routine and settings cards included; a text that no longer fits one message says so with no Approve button | design 2 |
| AT4 | `list_connector_actions`, listing view: each connector's `actions` keep only `{action}`; their descriptions (each cut at 200, one line) go into ONE string `action_notes` per connector, `<action>: <description>` lines inside one `_fence_untrusted(..., "app action descriptions")`. Applied after `listing_budget.bound`; when the fenced listing is over `LISTING_MAX_CHARS` the bound budget is lowered by the excess (up to 3 times) so descriptions are shortened or dropped, and a connector is never dropped | design 2 |
| AT5 | `list_connector_actions`, schema view (`action` given): the item is `{action, action_notes?, input_schema, schema_notes?}`. `action_notes` fences the action's description (source "app action descriptions"). Every schema `description` keyword in `input_schema` (not a field named description, not data under `enum`, `const`, `default`, `examples`) is taken out and put in ONE `schema_notes`, `<field path>: <text>` lines (`(whole input)` for the root) inside `_fence_untrusted(..., "app schema descriptions")`. The schema and its notes together stay within `SCHEMA_MAX_CHARS` (the schema is shortened again by the excess, up to 3 times, then reduced to names and types with no notes) | design 2 |
| AT6 | `connectors/plain_errors.words(code, app_label, app_text=None)`: no sign-in (`not_connected`, `connector_not_ready`): "You have not connected <app> yet. Connect it in Settings."; sign-in ended (`sign_in_ended`, HTTP 401): "Your sign-in to <app> has ended. Connect it again in Settings."; `scope` (HTTP 403 `insufficient_scope`): "<App> needs a permission you did not give. Connect it again and allow every permission."; `google_project` (HTTP 403 with a Google "API not enabled" reason): "<App> is not switched on for your company's Google project. Ask whoever set up Google in Jarvis."; `busy` (HTTP 429, `circuit_open`, `at_capacity`): "<App> is busy. I will not repeat a change. Try again in a few minutes."; `tool_error` and any other app answer: "<App> said: <its words>" with the words flattened to one line of plain text and cut at 200 characters (`APP_WORDS_MAX`). `code_of(error)` picks the key from the broker error (the HTTP status is read from the bench-written start of an `http_error` message) | APPS 8.3 |
| AT7 | `call_connector._fenced_error` (an answer read with no card, an error with a code in `APP_ERROR_CODES`) returns the `words` sentence as the message, the `code` unchanged. Only the "<app> said: ..." form holds the app's words, so only it is inside the untrusted-data fence (`outside app answer`); the sentences written here are not fenced and drop the app's reason. The app label is the connector row's `label`, else its key. `trigger_apps.SourceError` gains `plain` (the `code_of` key of the broker error); the routine's poll note is "it could not read <app> for new events. <words>" and never carries app text | APPS 8.3, design 2 |

## Amendments: record match and outside text (2026-12-07, SLC-S3 slice 2)

App: `agents/outside_text.py` (new), `agents/calculations.py`, `agents/steps/code.py`, `agents/checks.py`,
`agents/step_registry.py`, `agents/steps/think.py`, `agents/steps/plan.py`, `agents/steps/__init__.py`,
`agents/runner.py` (`_prepare`), `agents/routine_store.py`, `agents/self_routines.py`, `agents/parity.py`,
`agents/site_templates/strip.py`, `Jarvis Routine` (controller and JSON). Schema: `Jarvis Routine` gets
`apps_by_itself` (Check, default 0, read only, no copy) and `outside_seen_json` (Long Text, hidden, read only):
migrate, then run `test_not_renamable`. Test: `jarvis/tests/test_agents_match_and_trust.py`.

| # | Rule | Who decided |
|---|---|---|
| MT1 | Three ready calculations (`Calculation.from_text`): `match_customer` and `match_supplier` (input `text`, an email that is one record's `email_id`, or a name equal to `name` or `customer_name` / `supplier_name`) and `match_rows_to_items` (input `lines`, a list of `{text, qty, ...}`; each `text` equals one Item's `item_code`, else its `item_name`). Enabled records only, trimmed, NFKC and case folded (`strip.fold`), exact: no `like`, no fuzzy. Read through `ctx.read("get_list")` as the run person (their permissions and User Permissions), a page of 200 that may be cut fails the step. One match sets the record (`records_of`, so a write may link to it); none (`no_match`) or more than one (`ambiguous`, at most 5 names, all readable) sets the item aside: an exception and a run note, nothing written. `match_rows_to_items` is all or nothing per item: one bad line, or a quantity that is not above 0, sets the whole item aside and names the line; every row keeps its other plain values and gets the Item's `name` as `item_code`. The sentences never echo the outside text (W45 F8): "No Customer has that name.", "Line 2: No Item has that code or name.", "Line 2: the quantity is not a number above 0."; the item's own text stays in the exception's `input` for the owner. The answer for a record the person cannot read is the same sentence as for one that does not exist. LONGER NAME (W46): after ONE exact match on a name (a Customer or Supplier `name` / `customer_name` / `supplier_name`, an Item by `item_code` or `item_name`; not an email), the match also reads, as the run person (`get_list`, a `like` on `name` and the name field, enabled, at most 50 rows), the other records whose folded name starts with the matched one and then a space or a mark ("acme corporation" for "Acme"). When the RAW `context.data` of the run (`ctx.state["context"]["data"]`, the whole of it, the same text `found_in_text` judges; `checks.names_in_text`: whole tokens next to each other, any case) names one of them, the item is `ambiguous`, with the ordinary sentence that names only the matched record (never the longer one), because in a lowercase text `found_in_text` cannot tell where a name ends. A candidate page that may be cut counts as ambiguous; a run with no raw text (`context.data` missing) skips the check; a longer record the person cannot read is never read, so it changes nothing | design 5, W46 |
| MT2 | `step_registry._check_calculation`: the refusal of a lookup fed by a think step stays for every lookup except `from_text` calculations (`_text_fed`: the run's context, fetched data, or a think step with `found_in_text`, through check steps and calculations). `match_items_by_code` keeps the old rule (read data only) | design 5, security finding SQ4 |
| MT3 | Validator `found_in_text` (`checks.FOUND_RULE`): every string and number of the answer is in the RAW `context.data` of the run (`think_json` passes it; the step's input is never the corpus; no raw text means every value fails). EXACT RULE for a string (W45 F1, F7), after NFKC, hidden characters out, spaces collapsed, case folded (`strip.fold`): (1) the answer holds no hidden character (`site_templates.store.hidden_in`: Cc other than line break and tab, Cf such as bidi and zero-width, Cs, Co, Cn): refused, never cleaned, because the answer is stored as it is; (2) its tokens (a number with thousands commas and a decimal part is one token, a run of letters and digits is one, any mark is one, a line break is one) are WHOLE tokens of ONE text, next to each other, in order, so "a" is not in "banana", "10" is not in "1000", "Acme" is not in "Acmeland"; (3) a name (no digit in it, a capital first in the text) is not found when EVERY place it stands is the start of a longer run of capitalized words on the same line: "Acme" is not in "Acme Corporation", is in "Customer: Acme\nItems", "Dear Acme," and in a text that also names "Acme" alone; a code with a digit or hyphen ("ITEM-001") is not a name; (4) a string under 2 characters is found only when it is a whole text; (5) a string that is a number ("1200.5") is also found as the same number in the text ("1,200.50"). A number (JSON) is a whole number token of the text (commas only as thousands; 2 is not in 2026). With `for_each` over `context.data` each answer is judged against that item's own text, not its neighbours' (other `input_from` through check steps: the whole `context.data`, left as it was). Save: only on a think step whose `input_from` is the run's own context (not `doctype` / `docname`), directly or through check steps. A think step with it counts as checked for a write (like `names_and_numbers_from_input`) | design 5, W43 review F1 F7 |
| MT4 | `step_registry.outside_fed(rows, ref, start)` (static): the chain of `ref` through think, check and calculation steps reaches `context.data` (any start), the WHOLE `context` only when `start` is `webhook` or `app_event` (a document event, state, schedule or manual start has the site's own doc and person there: never outside text, W45 B; `context.items`, `docname` and any other key are not outside text either) or an `app.read` output. An `erp.get` follows its `name_from` when that is an earlier output (`t.customer`, `context.data`, `c.key`): the record to open was chosen by that output, so text -> think -> `erp.get` -> write is outside-fed (W45 F2); an `erp.get` with a fixed `name`, an item key, or a name from the owner's own fetch stops the walk. Every param that takes a value from an earlier output was read: `input_from`, `values_from`, `name_from` (dotted), `from_write` (names of earlier writes, which are checked themselves), `match_from` and `to_from` / `subject_from` / `body_from` (item keys of `input_from`), `for_each` (a flag on `input_from`). A think step of such a chain gets the fixed sentence `think.OUTSIDE_SENTENCE` first in its prompt | design 4, W43 review F2 F9 |
| MT5 | `runner._prepare`: a plan with a write step that is `outside_fed` asks (parks its card) unless the routine's `apps_by_itself` is on, even with `ask_first` 0. The money cap (`plan.over_cap`) asks on top, with its own line, even when it is on. `will` gets `outside_text.LINE` ("This came from <the web call / the app / the text this run started with>. Check that you asked for it.", same wording as `chat.app_taint`), inside the digest; the snapshot keeps `outside` (the words). Each change's `shown` gets `from_outside`: "<every value except the step's fixed defaults> (<source>)" (label "Came from outside text"), so the web card, the phone card and Telegram show it. A test run never asks. The column missing (code before migrate) counts as off | design 4 |
| MT6 | `Jarvis Routine.apps_by_itself`: set only by `routine_store.set_apps_by_itself` (the card action `save_routine` `apps_by_itself`, carded, sealed to the routine's `modified`, like `by_itself`). It is in `routine_store._NOT_SETTABLE`; the controller keeps the stored value on every other save, makes a new routine 0, resets it to 0 when the steps, how the routine starts (trigger type and settings) or the agent change (W45 F6), and bumps `version` when it changes. Not in `copy_routine` fields, not in the builder's values, never in a template (`strip.ROUTINE_RULES` STRIP row), so a routine made from a template or copied starts at 0. The owner sees it: the routine DTO has `apps_by_itself` (0 for a template). The routine's screen shows "Acts on its own" in the status line and a menu item "Always ask first" that calls `api_routines.set_routine_apps_by_itself_off(name)`: owner only, takes no value, off only, no card (narrowing is always safe, W45 F3). Switching on stays the card's answer. The card's "Now" row reads the stored value ("No question" when it is on already) | design D1 |
| MT7 | Never twice: an app message is one run per message id (`trigger_apps` unique dedupe key, runs are never pruned). A web call also keeps the hash of its `context.data` with the first run that made a change (`Jarvis Routine.outside_seen_json`, last 200 keys, `outside_text.remember`, written in the transaction of the change). `StepContext.commit` first calls `outside_text.blocked`, a locking read of the routine row (lock order: routine, then run row, as `runner._claim_start`), read inside `txn.current_reads()`, so a routine row another connection changed after the run's snapshot (a rotated secret, an owner edit) gives the "already" answer and never error 1020 under MariaDB snapshot isolation (W45 F5; `outside_text.remember` reads and writes the row the same way), held until `_persist_committed` commits the change and the mark: a parallel run of the same text waits, then stops with "This text was already handled by an earlier run, so nothing was made again." `_prepare` checks it too (before any card). A retry of the run that made the change (`__origin__`) is not blocked. Left as an OWNER DECISION (W43 F4): the mark is the exact hash of the picked fields and permanent, so it guards redelivery only (one changed byte makes a second draft; an identical repeat order is dropped for good; the oldest of 200 marks falls off; the owner cannot clear one) | design 8, security review |
| MT8 | `match_rows_to_items` (live match demo 3, 2026-12-07): a line is looked up whole first (code, then name). Else a line that ends with a code in brackets, "Coffee Mug (SKU006)" or "[SKU006]", matches when the code is ONE Item and the name points to that Item or to none; an unknown code falls back to the name; a name and a code of two different Items set the order aside as ambiguous. Longer-name check runs on the part used. Tests: `TestALongerNameIsNotGuessedBetween` bracket tests, `test_the_demo_order_mail_makes_a_card`. | Engine fix after the demo |

## Amendments: the person submits a run's drafts (2026-12-07, STEP-3, M-122)

App + SPA: `agents/draft_submit.py` (new), `agents/telegram_drafts.py` (new), `agents/telegram_buttons.py`,
`agents/api_routines.py`, `agents/run_reply.py`, `RoutineRunDrawer.vue`, `api/agentsFramework.js`. Schema: the
`verb` Select of `Jarvis Channel Button` gains `submit_draft`, `submit_all`, `confirm_submit`, `cancel_submit`
(migrate). No change to the plugin: the draft buttons ride the callback letter `n`. Tests:
`jarvis/tests/test_agents_draft_submit.py`, `test_agents_run_drafts.py`, `test_agents_telegram_experience.py`.

| # | Rule | Who decided |
|---|---|---|
| SD1 | A routine never submits (M-122); the PERSON the run belongs to does, from the run view or Telegram. Both go through `draft_submit.submit(run, items, user)`: only records in the run's own kept drafts (`__drafts__`) can be named, only by the run's person (`PermissionError` otherwise, "You can only open your own runs."), at most `MAX_ITEMS` (50). A doctype or name the client sends that is not in the run's drafts is refused for that record: "<DocType> <name> was not made by this run, so it was not submitted." | M-122, SLD 1i-5 |
| SD2 | Each record, in order, as the person (`impersonate`, so the write is theirs): gone -> "does not exist any more"; `docstatus` not 0 -> "is not a draft any more, so it was not submitted."; no `modified` sent -> "Reload the run and try again."; `modified` differs from the stamp the person was shown -> "was changed after you saw it. Open it, check it and submit it there."; no `submit` right (`frappe.has_permission(doctype, "submit", doc=doc)`, roles and User Permissions) -> "You may not submit <label>."; a doctype with an active Workflow -> "<label> goes through an approval workflow. Open it to move it on." (W49 F1: the rule of the `submit_doc` tool, `get_workflow_name`); then `doc.submit()` (Frappe's own save checks again); a refusal of the rules -> "<label> was not submitted: <its words, plain, cut at 200>"; any other error -> logged, "<label> was not submitted. Open it in Jarvis to see why." One savepoint per record: a failure undoes that record alone and never stops the others. The money cap does NOT apply to a person's own submit. The stamp is the record's `modified` when the list or question was built (the run keeps no stamp of its own) | ASSUMED (stamp) |
| SD3 | `submit_run_drafts(run, items)` (POST, run person only, refused inside a tool call): `items` is a list or its JSON text of `{doctype, name, modified}`. `data`: `{results: [{doctype, name, ok, message}], submitted, run: RunDTO}`. Counted by the shared per-person minute limiter (`api_errors._over_report_rate_limit`, scope `submit_drafts`, `RATE_PER_MIN` 50 RECORDS a minute (W49 F4: a call costs the records it carries, a Telegram question costs 1, so 50 items in one call is the ceiling)): past it, 429 `TooManyRequestsError` "You submitted a lot just now. Wait a minute and try again." and nothing is submitted. In `tests/share_endpoint_manifest.py` and the contract test's endpoint list | ASSUMED (limit) |
| SD4 | RunDTO `drafts` items now carry `modified` (the stamp to send back), `total` and `currency` (the money rules of the cap, `steps.plan._read_amount`: company currency, a foreign total with no base total is `null`) and `priced` (the record type carries a total). RunDTO gets `drafts_total`: one sentence ("Total: 4,500.00 INR.", one amount per currency; "Total: <sum>, not counting N with an amount that is not known."; "Total: not known."), `""` when no draft carries money. The run view shows it on the Submit all question; it is never a guess | ASSUMED (wording) |
| SD5 | Run view (`RoutineRunDrawer.vue`): beside each draft `Open` (the record in a new tab) and `Submit`; `Submit all` (two drafts or more) asks once in a frappe-ui confirm dialog ("Submit N drafts?", "You submit these yourself. <total>") and then submits every draft the list showed. Each record's sentence shows under the list (`data-draft-results`); the run is shown again from the answer | spec |
| SD6 | Telegram, under the run's own notice: when a COMPLETED, non-test run whose routine has a `notify.owner` step with `review_drafts` ends, `run_reply.tell` calls `telegram_drafts.send_notice(run)`: ONE message (once per run, cache key `jarvis:tg_drafts_told:<run>`, 1 day) to the person's private chat on the agent's bot (link read fresh, `access.may_use`), "<routine title>", the drafts still in draft (`draft_submit.current`, read as the person), the total, and buttons: per draft (first 5) `Open <name>` (URL button, only on a public https site) and `Submit <name>`; `Submit all N` when there are two or more. Never in a group | spec |
| SD7 | The draft buttons are `Jarvis Channel Button` rows (`telegram_buttons.make`), same signed press (`jarvis.api.channel_press`, the presser's own direct message key) and same checks (active link to the button's person, private chat, the very message, button live and in time, agent on, Telegram on, person may use it). The plugin's callback pattern accepts only the letters `argnmox`, so ALL four verbs use the letter `n`: `telegram_buttons._letter_ok` accepts `n` for `run_now` and for `DRAFT_VERBS`, and any other letter only for its own verb. A draft button also needs the run: its `run_user` is the presser and its routine's agent is the button's agent (`telegram_drafts._run_is_theirs`), else the neutral refusal | ASSUMED (letter; a plugin change would be cleaner) |
| SD8 | A press of `submit_draft` or `submit_all` is not used up (the person may answer No and come back). It sends a NEW message: "Submit <DocType> <name>?" or "Submit N drafts?" with the list, the total, and `Yes, submit` / `No` (rows `confirm_submit` / `cancel_submit`, life 10 minutes, the `rest` field holds the `{doctype, name, modified}` it named, the `run` field the run). Yes and No are ONE question: whichever is pressed first uses up both. Yes runs `draft_submit.submit` for exactly those records; the answer edits the question ("Submitted <label>.", "Submitted N drafts.", "Submitted K of N. See the next message for the rest.", "Nothing was submitted. See the next message."); every record that was not submitted gets its sentence in a following message. No edits it to "Not submitted. Nothing was changed.". A refusal by the limiter gives both buttons back. A draft already submitted meanwhile: "Nothing to submit: none of the drafts of this run is left." The agent never submits; `submit_doc` is not in `telegram_cards.CARD_TOOLS` and no pending action is made | spec; ASSUMED (not a sealed card: see report) |
| SD9 | W49 F1: `draft_submit.has_workflow(doctype)` (`frappe.model.workflow.get_workflow_name`, the rule `submit_doc` uses) is checked at list time and again at submit. `with_facts` adds `workflow` (bool) and `can_submit` (bool) to each draft. A workflow record (or a draft with no `creation`, SD11) shows Open only: no Submit in the run view (it shows "Needs approval"), no Submit and no item in Submit all, no Submit button and no `Submit all` count on Telegram; a press that still arrives (the workflow was switched on later) is answered with the sentence and sends no question | review W47 |
| SD10 | W49 F2: every record submitted from the run view or from Telegram writes ONE durable `Jarvis Agent Write` row (`agent_audit.record_write`, no schema change): actor = the person, `tool` `submit_doc`, `outcome` `applied`, `provenance` `approval` (the person looked at it and submitted it), `provenance_name` = the run, `ref_doctype`/`ref_name` = the record, `agent` = the run's agent. Activity (`api_controls.list_agent_activity`) shows it as "Submitted", approver = the person, with the run. It does not depend on the button row (`telegram_buttons.purge` deletes that). A refused or failed record writes none | review W47 |
| SD11 | W49 F5: `steps.keep_draft` stores the record's `creation` with the kept draft (`{doctype, name, creation}`). The list (`with_facts`) leaves out a draft whose `creation` differs (a reused name is not this run's record); `submit` refuses it with "was not made by this run". A run kept before this change has no `creation`: unknown, Open only ("<label> cannot be submitted from here. Open it and submit it there."). The DTO never carries `creation` | review W47 |
| SD12 | W49 F3: the run view submit (`draft_submit.submit`, so Telegram too) refuses with `PermissionError` and one sentence when the run's agent is off or the person may not use it any more ("This agent is off, or you may not use it now. Nothing was submitted.") or the site's "Pause all agents" is on ("All agents are paused on this site. ..."). Read fresh. OWNER PICK recorded as the "safer default": a human click on the web is stopped by the pause, like Telegram. Telegram's own `telegram_changes` switch stays Telegram-only | ASSUMED (owner pick: safer default) |
| SD13 | W49 F6: the run view asks once for a single Submit too (frappe-ui confirm "Submit <DocType> <name>?", "You submit this yourself. Amount: 4,500.00 INR." / "Amount: not known." / nothing for a record with no money), from the DTO's `total`, `currency`, `priced` | review W47 |
| SD14 | W49 F7/F8: a Submit button is single use per RECORD: when Yes submits a record, the live `submit_draft` row of that run and person for that record is used up (a later press: "This button was already used."); asking is still not a use (SD8). A press on Yes or No locks BOTH rows of the question in one `ORDER BY name FOR UPDATE` statement (`telegram_buttons._lock_for_press`), so two racing presses cannot deadlock on each other's row | review W47 |

## Amendments: the chat builder follows text from outside (2026-12-07, W48)

App only, plus one plugin description change on its own branch (`w48/plugin-outside-text`, see BW6). No schema change, no
migrate. Files: `agents/app_step_guide.py` (new), `agents/builder.py`, `agents/self_routines.py`,
`agents/skills/agent-builder/SKILL.md`. Live fault (match-demo, 2026-12-07): the builder model built a mailbox check,
answered "not allowed to send or handle e-mail" (the sentence is not in the code; most likely the engine's "not set up
for what this routine does", which a mail-sending step meets on a standard agent, or the guide's "Sending email is not
set up"), then said it cannot set a web call start.
Tests: `jarvis/tests/test_agents_builder_outside.py`; changed: `test_agents_builder_trigger_kind.py`, `test_agents_abilities.py`.

| # | Rule | Who decided |
|---|---|---|
| BW1 | `builder.BUILDER_TRIGGERS` gains `webhook` (a web call start), with the setting `fields` (`KIND_KEYS`, `TRIGGER_KEYS`): the names of the values the call sends, 1 to `trigger_webhook.MAX_FIELDS`, each `trigger_webhook.FIELD_RE`. A web call start with no `fields` is refused with `app_step_guide.NO_FIELDS` (the call would drop all its text). Stored as `trigger_config` `{"fields": [...]}`; NO secret and NO `webhook_id` are made: the routine is saved OFF and its address and secret are made on its screen (How it starts), where the secret shows once. The sealed call keeps `trigger.fields`; the card and `propose_routine` `when` say "When a web call arrives (it sends: a, b)". The other two screen-only starts (state, app event) stay refused with `OTHER_TRIGGER_KIND`, which now names the call that works (save with a manual start, then How it starts; for outside text `propose_routine` with no steps, `how_to.outside_text`) | M-144 brief, option (a) |
| BW2 | The builder only MAKES a web call routine. `UPDATE_TRIGGERS` is pinned to manual, schedule, document_event (it was an alias of `BUILDER_TRIGGERS`): an update of a stored web call routine is refused with `UPDATE_OTHER_TRIGGER` (its secret and field names live on its screen), and an update that sets `trigger.type` webhook is refused with `UPDATE_TO_WEBHOOK` (`set_routine_start` clears a secret when a kind changes; the builder would not). So the steps of a saved web call routine cannot be fixed from chat: make a new routine | ASSUMED (security) |
| BW3 | A routine saved with a MANUAL start may use `context.data` in its steps (the save checks never look at the start for `context.data`; `outside_fed` counts the key `data` for every start). That is the app message path: save the same steps with a manual start, and the person picks the mail app on How it starts | checked in `step_registry` |
| BW4 | `routine_guide()` (the answer of `propose_routine` given no steps, also in an agent's own chat) has the key `outside_text`: `app_step_guide.GUIDE` (`when`, `start`, `steps`, `example`, `rules`, `mail`, `by_itself`). `steps` is `app_step_guide.STEPS`: the demo routine as real step dicts (think.json with `found_in_text` over `context.data`, `match_customer`, `match_rows_to_items`, `erp.create_draft`); a test saves exactly them with a web call start and with a manual start. `GUIDE_TRIGGER` lists `webhook`. `SKILL.md` gets two lines pointing at `outside_text` (7695 of 8000 characters). Persona: not touched | M-144 brief |
| BW5 | Every answer of `propose_routine` / `save_routine` for a routine that starts by a web call or whose write steps follow outside text (`app_step_guide.notes`, same walk as `step_registry.outside_fed`) adds: where its web address is ("open the agent, then its Routines, then this routine and How it starts"; the secret shows once), and that it always asks first, to offer "no question" only if the person asks for no confirm. The refusals of the steps that such a routine meets are followed by the next call: a lookup fed by a think step, a `found_in_text` misuse, a missing tool, a wrong calculation input get `POINTER` ("call propose_routine with no steps: how_to.outside_text"); a missing `send_email` tool gets `NO_MAIL` (the agent cannot send mail; a routine that follows an order mail sends none: start by a web call). `_check_steps` / `_check_steps_for` add the sentence; every other refusal is the engine's own words | M-144 brief |
| BW6 | `apps_by_itself` ("no question" for outside text, MT6): there is still no screen switch to turn it ON (the screen has "Always ask first" to turn it off), by design (MT6: switching on is the person's answer to a card). Found: the plugin's `save_routine` `action` enum lacked `apps_by_itself`, so the model could not call it even in the agent's own chat; the plugin branch adds it and says when to offer it. The main chat's refusal of the action is now `self_routines.MAIN_APPS_BY_ITSELF` (tells the person to open the agent and say there: let this routine change things from outside text with no question) | M-144 brief; ASSUMED (no screen switch) |

Known limits of W48 (report, not rules): a web call keeps at most `trigger_webhook.MAX_VALUE_CHARS` (1000) characters of each
field, so a long mail body is cut before the think step and later order lines vanish (the draft would be partial; the
person sees it on the card). A saved web call routine can now be changed from chat (BO4 replaces BW2), and `try_routine` has no call
text, so its test reads nothing. `how_to.outside_text` is about 3.2 KB of JSON.

## Amendments: TPL-2 leftovers (2026-12-07, branch w51/tpl-leftovers)

| # | Rule | Who decided |
|---|---|---|
| TL1 | `made_count` is a "times used" count (field label "Agents made", description "A recorded number only"; the SPA never shows it): it is NOT lowered when an agent made from the template is deleted. Left as it is | ASSUMED (name and description read as times used) |
| TL3 | The 20-template cap is per owner and was already locked (`store.lock_owner`, TS5). The cap that was open (TU13) is the per-site AGENT cap: `JarvisUserAgent._validate_caps` now counts agents with `locked_site_agents()`: the row of the DocType `Jarvis User Agent` is locked (`for_update`), then the count is a locking read (`SELECT name ... FOR UPDATE`, which reads what is committed now). Lock order of a template write: the person's User row, the template row. The Use path (`builder_template_use.lock_and_check`) then locks the person's own agent rows (`FOR UPDATE`) BEFORE the insert, and the insert's validate takes this DocType row and then every agent row of the site: two agent inserts at once (a second Use confirm, or a plain create) can therefore deadlock; MariaDB rolls one of them back with a deadlock error and the cap still holds (nobody gets past it). Not fixed here: the clean fix is one line in `lock_and_check` (hot file `builder_template_use.py`, skipped): call `jarvis.jarvis.doctype.jarvis_user_agent.jarvis_user_agent.locked_site_agents()` right after `store.lock_owner`, before the own-agent rows. The per-owner agent cap in the same validate stays a plain count | ASSUMED |
| TL2 | A shipped template a Jarvis admin takes down stays down. Record: a hidden, read-only, no-copy Long Text field `removed_shipped_templates` on Jarvis Settings (the only schema change of this branch; no patch, no new DocType): a JSON list of `aerele.<slug>` ids, written only by `shipped.mark_removed` / `shipped.restore` with `frappe.db.set_single_value` (a settings save keeps what is stored: `JarvisSettings._keep_removed_shipped_templates`). `JarvisAgentTemplate.on_trash` records the id of every deleted Aerele row (admin removal or any other delete; same transaction as the delete). `sync_shipped` skips a file whose id is listed: no import, no Error Log row, no count in the four-key result. Bring back: POST `jarvis.agents.site_templates.api.restore_shipped_template(template_id)`: a Jarvis admin only ("Only a Jarvis admin can put a shipped template back."), refused in a tool call, works while custom agents are off. The id must be listed ("This template was not taken down.") and its file must still ship ("This app does not ship that template."); the file is imported at once (`{template_id, result}`, `result` = what the import did) and only then the id leaves the list; an import that fails ("This shipped template cannot be put back on this site. The Error Log has the reason.") changes nothing. At most 200 ids are kept. Two admins removing at the same moment can lose one id (read, then write, no lock on a Single): the removal is then done again. No screen yet | ASSUMED (hidden field over a new DocType; no UI) |
| TL5 | `get_template` adds `warnings` (list of plain lines, always present, `[]` when none): for each routine of the template and each record type it works on (the start event's `event_doctype` and each step's `params.doctype`; a `{{ask.key}}` placeholder is skipped), `site_templates.reach.warnings` checks the READER's rights with `frappe.has_permission(user=)`: `read` always; plus `create` for `erp.create_draft`, `write` for `erp.update`, both for `erp.upsert` (the table `builder_template_use.WRITE_NEEDS`, the same one the use path refuses on). One line per (routine, record type): `Routine "<title cut at 60>" works on <type> records, which you cannot open.` (or `create`, `change`, `create or change`; without the right to open it only `open` is said). Only a name that is a DocType of this site is ever said, so a maker's free text never lands in a line. At most 10 lines. The list cards (`list_templates`) carry no `warnings`. It is a heads-up: Use is not blocked here; the use path still refuses the step with its own sentence (`CANNOT_READ`). The SPA read view shows the lines first, under "Before you use it", with the orange "Check your access" badge | ASSUMED (lines, not codes; start event counted) |
| TL4 | AgentDTO `made_from` (`{name, version}` or `null`): the OWNER's only (`null` for anyone else and for an agent not made from a template). Built in `card._extras` / `card._made_from` from the stamp `template_id` / `template_version` with one query for every row of the list. `name` is the template's name while the owner can still read it (`sharing.row_allows`), else `""` (a deleted or unshared template gives no name); `version` is the template's version when the agent was made (`0` when unknown). Display only: a template change never changes the agent. The settings dialog's About tab shows a read-only "Made from" line under the name: "<name> (version N)", or "A template you can no longer open (version N)" when `name` is empty. `AgentDTO` is not used by any tool answer or model prompt (`api_agents.list_agents`, `get_agent`, `create_agent`, `update_agent` return it to the SPA only) | ASSUMED (gone or unshared shows plain words, owner only) |

## Amendments: the first turn of the builder (2026-12-07, W53)

App only. No schema change, no migrate, no plugin change. Files: `agents/builder.py`, `chat/agent_persona.py`,
`agents/skills/agent-builder/SKILL.md`. Live fault (match-demo 3, 2026-12-07, 2 of 2 runs): in an agent's own chat the
ask "When a web call sends me an order mail, ... make a draft Sales Order" was read as a task for now ("please paste the
mail"), and after a clean design the card was described in words and a second turn ("please save it") made the real one.
Tests: `test_agents_builder_outside.py` (`TestACleanCheckSaysSaveNow`), `test_agents_routine_names.py` (`TestPersonaRule`).

| # | Rule | Who decided |
|---|---|---|
| FT1 | An ask that starts with "when", "whenever", "every time" or "each time" is a ROUTINE to build now, not a task for now. Taught where the model surely reads it: the persona of an agent that has the routine tools (`agent_persona.ROUTINE_WHEN`, one sentence after `ROUTINE_FIRST`, in the self-knowledge section; it names no tool and no forbidden word). Persona size: +242 characters, measured as the size tests do (`effective_tools`, 64 combinations, `computer_sites_mode` any and list): default agent 3,873 to 4,115 of the 4,500 budget, fullest combination 5,197 to 5,439 of the 6,000 ceiling. The builder skill carries the same rule in one sentence (`SKILL.md` 7,695 to 7,893 bytes of 8,000), for the main chat | W53 brief |
| FT2 | After a clean `propose_routine` the model calls `save_routine` with the same arguments in the SAME turn: that makes the real card. Never describe a card in words. Held in the persona (`ROUTINE_WHEN`, second half), the skill, and a `next` key on every `valid: true` answer of `propose_routine` (create, update, and the fenced update): `builder.SAVE_NEXT` = "Now call save_routine with the same arguments. It shows the person the real card. Do not describe the card in words." An answer with problems (refusal, vague steps, no steps) has no `next`, and neither has a plain READ of one routine (`propose_routine` with `routine` and none of template, steps, trigger, title, ask_first: it returns the routine as it is, and saving that would card an unchanged update): `builder._save_next` | W53 brief; review (read gate) W53 brief |
| FT3 | Budget fix (2026-12-07): `ROUTINE_WHEN` is cut to '"When X, do Y" is a routine to build now.' (41 characters). The long text put a default agent with web search at 4688 of 4500 (`test_agents_web` budget test). The rest of FT1 ("never ask for a sample") and all of FT2 now live only in the clean `propose_routine` answer (`builder.SAVE_NEXT`), not in the persona. Re-applied 2026-12-08 (w69): FA1's long form put the default agent with web search back at 4612 of 4500 after the merge; `ROUTINE_WHEN` is the 41-character form again (4487), and FA1 point (2) now lives in `WHEN_NOTE`, the skill and the guide. | Persona budget |

## Amendments: the routine step app.read (2026-12-07, SLC-S3 slice 3)

Design: `2026-12-07-routine-app-steps-design` 3a, 3c, 4. No schema change, no migrate, no plugin change.
Code: `agents/steps/app.py` (new), `step_registry.py`, `outside_text.py`, `steps/think.py`, `steps/code.py`,
`trigger_apps.py` (one optional argument), `runner.py` (one handler), `step_words.py`, `builder.py`
(one line of `GUIDE_STEPS`), `app_step_guide.py` (one key), `jarvis_routine.py` (one argument).
Tests: `jarvis/tests/test_agents_app_read.py`.

| # | Rule | Who decided |
|---|---|---|
| AR1 | Step `app.read` (kind fetch, `out_type` list, tool `call_connector`, never a write, NOT in `FETCH_STEPS`): `{app, action, fields}` required; `args` (fixed values, at most 2 KB), `input_from` + `args_from` ({app argument: key of the ONE item of `input_from`}; both or neither; an argument is never in `args` and `args_from`), `items` (dot path of at most 3 plain names to the list in the answer; none: the answer itself when it is a list, else the answer is ONE item), `max_chars` (1 to 8000, default 4000). `fields`: 1 to 20 plain top-level keys, no `*`, no dots. At most 3 `app.read` steps in a routine (`MAX_STEPS`), so at most 3 calls a run, one per step. Placeholders are not value positions in `args` | design 3a, 3c |
| AR2 | Save checks. `step_registry.check_shape` (no agent): the rules of AR1. `step_registry.check_steps(rows, agent=, owner=None)`: the app is on the agent's list (`agent_apps.agent_scope`; a legacy Custom agent has no list, its picks decide in the broker). With `owner` (the saver: `Jarvis Routine.validate` passes `routine_owner`; the builder reaches it through `doc.validate()`): that person has the app (`broker._resolve_row` as them), the action is a safe read (`broker.is_safe_read`: allowed, read only, not destructive), the connection passed its test (`broker.has_passed_test`), the app is ready for them (`agent_apps.connected_apps` as them: a shared sign-in row resolves for a person who never signed in, so their own sign-in is checked), and the fixed `args` fit the action's schema (`policy.argument_error`, skipped when `args_from` fills some). A run's start (`runner.start`, `retry`) passes no owner: it checks the list only | design 3a |
| AR3 | Run (`steps.app.app_read`): as the run person and as a routine of the agent, through `trigger_apps.ConnectorSource.read(None, run_id=<run>)` (new optional `run_id`, passed to `broker.call` so the audit row names the run; the poll is unchanged): the broker's own row resolution, safe-read rule, agent gate (app list, `action_not_in_routine`), allowed actions, argument check, breaker and audit row. Checked again every run: the app is on the list (`app_not_on_agent`), `broker.resolve_for_status` + `has_passed_test` (`connector_not_ready`, the chat path's rule), `is_safe_read`. `runner._commit()` runs after the call, success or failure, so the audit row and a renewed sign-in token survive the savepoint rollback of a failed step (`trigger_apps.refresh`, F-B1) | design 3a; advisor |
| AR4 | An id from outside text. `args_from` values must match `[A-Za-z0-9_.@-]{1,200}` (a whole number is sent as text); anything else fails the step "A value for <key> is not a plain id, so nothing was asked of <app>." and the value is never echoed. `input_from` that gives no item reads nothing (output `[]`); more than one item fails "This step reads one item, but N came." (no loop: one call per step) | design 3a |
| AR5 | The answer is data, then cut. The payload is read as the poll reads it (`trigger_apps._payload`, `_at`). Credential-shaped values are masked first (`secret_scrub.scrub_counted`), then only `fields` are kept per item (missing and null keys left out; a list or object becomes compact JSON text), each text at `max_chars`, at most the run's `max_items` items, the whole under `MAX_OUTPUT_BYTES` (256 KiB: over it the step fails `S.TOO_MUCH`). An answer that is not data (text that is not JSON) fails "<app> sent back something Jarvis cannot read." (no text fallback) | design 3a, 3c |
| AR6 | Plain errors. A failure is `connectors.plain_errors.words(key, app label)` with NO app text (a run failure line reaches chat and Telegram unfenced): not connected, sign-in ended, scope, Google project, busy, "reported an error". The step's own: `not_a_read_action` "<app>: <action> is not an action that only reads, or it is switched off. Pick another action.", `app_not_on_agent` "<app> is not on this agent's apps. Add it to the agent first.", `invalid_arguments` / `action_unknown` / `action_denied` / `connector_disabled` "<app> did not accept the settings of this step. Open the routine and check the app, the action and its arguments." | design 8.3 |
| AR7 | Run result line: `ctx.summary_line` = "Read 1 item from <app>." / "Read N items from <app>." / "<app> had nothing to read.", set ONLY when no step after it writes or tells the person (`notify.owner`): that step ends the run in its own words, and the closing line pings the owner (`runner._notify_done`), so a draft run must not end "Read 1 item". One `Jarvis Connector Log` row per call, `run_id` = the run | design 3a; ASSUMED (the condition) |
| AR8 | Outside text. `step_registry.outside_fed` already counted an `app.read` output (`OUTSIDE_STEPS`, MT4): a write step after it always asks unless `apps_by_itself`; a think step reading it carries `think.OUTSIDE_SENTENCE`. New here: (a) `outside_text.raw_text(state)` = `context.data` plus the answer of every `app.read` step that ran (`context.data` alone when none ran, so old runs are judged as before); `found_in_text` (think) and the longer-name guard (`code._longer_named`) judge against it. (b) `_context_only` accepts an `app.read` output, so a think step with `found_in_text` may read the mail an app step fetched (a think over another think still fails). (c) `_text_fed` accepts an `app.read` output as input of the three text matches (an exact address the app made). (d) a `for_each` think step over an `app.read` answer judges each item against its OWN text (`step_registry.is_app_read`, as it does for `context.data`), never against the other items. (e) `outside_text.source_words` names the app ("This came from <app label>. Check that you asked for it.") when the run's start is not itself outside text. `item_source` of an `app.read` output: keys = `fields`, no root, so a write may set fields from it but may not name a target (`name_from`, `to_from`) from it | design 4, 5; ASSUMED ((b), (c): needed for the demo with a real mail) |
| AR9 | Card words: `step_words` "Read <action> from <app>, keeping <fields>." (`args` in the raw settings of the confirm card). Builder: `GUIDE_STEPS` one entry; `app_step_guide.GUIDE["read_app"]` (also `how_to.outside_text`). The persona and `agent-builder/SKILL.md` are unchanged (budgets 4500 and 7893 of 8000) | brief |
| AR10 | A run that meets a sign-in it cannot use (`connector_not_ready`, also an expired refresh) says "You have not connected <app> yet. Connect it in Settings.". Known limits: the Gmail poll and this step read the payload as JSON (`structuredContent`, else the first text block that is JSON); a connector that answers in plain text cannot be read (AR5). The step has no per-day call cap (design 3c: reads have none; the broker's breaker and cap apply). A test run ("Try it") makes the real read. Slice 4 (`app.act`) is not started | design 3c |
| AR11 | Never twice for every start (W54 F1). `outside_text.content_keys(state)`: a web call keeps ONE key, the 32 character hash of `context.data` (unchanged, also when the routine reads an app: a replayed call stays one call whatever the app says now); any other start (manual, schedule, app event, document event), and a web call with no data, keys each non-empty item of the kept answer of each `app.read` step (16 characters of the hash of the item, once per distinct item, at most `RUN_KEYS_MAX` 300); an app message with no app read has none (its run key is the message id). `already` is True when EVERY key was first seen by another lineage (not this run, not its retries), so a run with one new item is not blocked. `remember` (after a change, same transaction, same routine row lock as `blocked`) adds the keys, moves the run's keys to the end and keeps the first run as origin. `SEEN_MAX` 1000 (about 40 KB in `outside_seen_json`, a Long Text: no schema change). Known limits: a list read that gains one mail makes the older mails again IN THAT RUN (the plan cannot say which write came from which item: `plan.sources` follows fetch steps only), so the builder tells the owner to add `check.exists`; a plan that only asked or was rejected leaves no mark, so the next run asks again; a manual "Run now" on an answer already handled ends "This text was already handled by an earlier run" | W54 review F1 |
| AR12 | `for_each` think steps behind a check step (F2). `step_registry.text_source(rows, ref)` walks `input_from` back through `CHECK_STEPS` and gives `context.data`, `context`, the out name of an `app.read`, or None; `is_app_read` and the per-item test in `think.think_json` (`own_items`) use it, so `app.read` -> `check.rule` -> `think.json for_each` judges each item against its own text, for `context.data` too | W54 F2 |
| AR13 | A lone surrogate and the size cap (F3, F5). Text kept from an app answer has each lone surrogate turned into "?" (`app._clean`), so it can be hashed, sent to the model and stored; the hash (`outside_text._hash`) also encodes with `backslashreplace`. The cap is measured the way the runner measures the step's output (`steps.dumps`, escaped, so Hindi or Tamil count about 6 bytes a character): items are left off the END to fit (`app._fit`), the run note and the result line say "Read N of M items from <app>. The rest did not fit." (`plan.note` too, because a write after the read hides the result line); ONE item that is too big alone fails "One item from <app> is too big to keep. Keep fewer fields or lower max_chars." (`too_much_data`). `max_items` still cuts first, with no note, as before | W54 F3, F5 |
| AR14 | An id from a web call (F7). DECISION: a web call routine may NOT have an `app.read` whose `args_from` follows the call's own text (`context`, through think, check and calculation steps, or the `name_from` of an `erp.get`; `step_registry.web_fed`): refused at save, at every call and at the start of a run by `trigger_webhook.steps_refusal` ("Step N reads an app with an id taken from the web call. Anyone with the web address could choose what it reads. Use fixed arguments, or start this routine another way."). Reason: the sender would choose which item of the owner's app is read, and `apps_by_itself` lets the content reach an ERP record. An id from the owner's records, from another app's answer, or from an app message (`context.data` of an app event, the demo) is allowed. No mail-id exception: a form field has no need to name a mail. `ID_RE` is now `fullmatch` of a letter or digit first then `[A-Za-z0-9_.@-]` up to 200, and `..` is refused (`app._plain_id`); `KEY_RE` and `PATH_RE` use `fullmatch` too | W54 F7 |
| AR15 | Failure words (F4). `connector_disabled` "<app> is turned off. Turn it on in Settings, then run this again."; `action_not_on_agent` "This agent may not use the <action> action of <app> yet. Add the action to the agent first."; `action_not_in_routine`, `action_needs_change_level`, `action_needs_web` say what `not_a_read_action` says; a busy app "<app> is busy. Try again in a few minutes." (no "I will not repeat a change": this step only reads). `FIT_CODES` no longer holds `connector_disabled`. A failure of the commit after a FAILED call no longer hides the call's own error (`app._keep`) | W54 F4 |
| AR16 | The card names every source (F8, F6). `outside_text.source_words`: the web call or the app of an app message, then each app an `app.read` reads, once each, joined "the web call and Gmail" / "Notion and Gmail". `outside_text.raw_text(state, source)` with a `source` (`text_source` of the think step's input) judges `found_in_text` against that ONE text only (`context.data`, or the answer of that one app read); a value found only in another app's answer, or in the web call's data, no longer passes. Without a source, or when it did not run, the whole pool as before (AR8a) | W54 F6, F8 |

## Amendments: check every change before the card (2026-12-07, W55)

App only. No schema change, no migrate, no patch, no plugin change. Live fault (2026-12-07): a routine (web call, think, match,
`erp.create_draft` of a Sales Order) asked on Telegram, the owner approved, and the write failed with ERPNext's own "Please
enter Delivery Date". The owner had approved something that could never save. Files: `agents/steps/trial.py` (new),
`agents/runner.py`, `agents/routine_ask.py`, `api.py`. Tests: `test_agents_precheck.py`; `UserAgentCase.real_trial_check`
(`_user_agent_helpers.py`) passes the trial through for the other agent tests.

| # | Rule | Who decided |
|---|---|---|
| PC1 | When a plan is about to be shown (`ask` true, after `ask_first`, outside text and the money cap have decided it; never a test run, never a plan that does not ask), `runner._prepare` calls `steps.trial.check(ctx, entries)` once. Each prepared change is tried as the run person through the real write (`runner._trial_write` -> `api.trial_write` -> `dispatch_confirmed(uncarded=True, trial=True)`: the same write-risk guard, brake, dispatch and error words as `runner._write`). A change that fails is set aside BEFORE the card: one `ctx.exceptions` entry `{step_no, item, code: "precheck", errors: [sentence]}` and one run note "Item N: sentence" (so the closing line reads "Nothing to change. 1 item was set aside. Item 1: Please enter Delivery Date"). The card, the plan's `items`, its `will` lines, the money-cap lines, the digest and `ask` are built from the survivors only; `ask` is decided again when something was dropped (a cap-only ask ends when the change over the cap was dropped). No survivor: no card, no approval row, the run completes. A plan that does not ask runs as before and the real write reports its own errors | W55 brief |
| PC2 | The sentence is the real write's: the envelope message of the failed trial (`StepError` words, `plain`), or `_no_permission` for a permission refusal. A trial that RAISES (a bug, a timeout) sets the item aside with `trial.NOT_CHECKED` ("This change could not be checked, so it was set aside.") and writes one Error Log row "Routine trial failed: <run> step <n>" AFTER the sandbox (inside it the row would be rolled back). `PreviewSandboxLost` (the trial could not be undone) is NOT caught: the step fails with the internal error and no card | W55 brief; ASSUMED (busy and timeouts are set aside like any other error, not retried) |
| PC3 | Only `create_doc` and `update_doc` are tried (`trial.TRIED`, the chat's own `api._PREVIEWABLE`). An email (`send_email`, a send cannot be undone) and an upsert that only "uses" a found record pass untried. At most `plan.MAX_CHANGES` (150) changes are tried; the rest pass untried. Chained changes (`from_write`): one sandbox holds the whole check, a change that passes stays inside it, so a later change for the same item is tried with the name the earlier one made (`plan.fill_chain` / `plan.record_made` on a scratch copy of `__chain__`); a change whose earlier step made nothing is set aside with the chain's own sentence | W55 brief; ASSUMED |
| PC4 | How the trial is undone. ONE `tools._preview_sandbox.preview_sandbox()` wraps the loop: commit is neutralised, the savepoint is rolled back at exit (every row, every naming-series counter in `tabSeries`, every audit row), jobs enqueued now or after commit are dropped, the before/after-commit queues and the request's realtime log are restored (Frappe's `rollback(save_point=)` alone clears none of them, `database.py` rollback), rollback callbacks run. `frappe.flags.mute_emails` is set for the length of the check and restored (`EmailQueue.can_send_now` then sends nothing at once). Each change has its own inner savepoint. `dispatch_confirmed(trial=True)` / `_dispatch_and_wrap(trial=True)` record nothing a rollback cannot undo: no audit line, no Agent Write row, no activity event, no refusal row, no server-error buffer entry | W55 brief |
| PC5 | Known limits of the trial (the sandbox's own, `_preview_sandbox` docstring): HTTP or mail sent directly inside a hook and a realtime event published immediately (`after_commit=False`) are not undone. Doctypes named by an auto-increment sequence (ToDo) burn a sequence value (MariaDB sequences are not transactional); a naming SERIES (Sales Order "SAL-ORD-.YYYY.-") lives in `tabSeries`, an ordinary table, and is restored (test). With mail muted a missing outgoing mail account does not raise during the trial, as it would at the real write. The check is a prediction: a record changed between the card and the approval, or a validation that depends on time, can still fail at the real write | ASSUMED |
| PC6 | The approval of a routine run says how the write went (`routine_ask.record_apply`, called by `runner._finish`): `apply_status` `Applied` when the run completed after the approval, `Failed` with `apply_reason` = the run's plain error (at most 140 characters) when it failed or stopped. Only a request whose status is `Approved`; a rejected, dismissed or never asked request keeps `Pending`. The same two fields the wiki landing fills (`approvals_api._land_and_record`, the claim and the "Applying" step are wiki only and not used here). Live case: run `i43g2i3h37` failed with "Please enter Delivery Date" and its approval `i616qr3bkc` stayed `Pending` | W55 brief (coordinator follow-up) |

## Amendments: the order-mail routine, live demo 4 (2026-12-07, branch w57/builder-order-fixes)

| # | Rule | Source |
|---|---|---|
| BO1 | A stock order needs a warehouse of its own company. `app_step_guide.GUIDE["warehouse"]` tells the builder: a Sales Order of stock items and a Purchase Order need `defaults {set_warehouse}`; the Warehouse must belong to the order's company (the step's `company` default, else the person's default company); look it up first with the read tools (Warehouse, `company`, `is_group` 0), use the exact name, ask once when several fit, never guess. The demo `STEPS` name no warehouse (a made-up one would be a guess). Save check `step_registry._check_link_defaults`, called by `check_steps` for each write step beside `app.check_agent`, only when `owner` is given (the controller's save and switch-on; the runner's call has none, so a run never repeats it): a fixed (no `{{`) default of a Link to `Warehouse` or `Company` must exist AND be readable by the owner (`frappe.has_permission(..., user=owner)`): a missing record and an unreadable one get the same `NO_LINK` sentence, so the check is no existence oracle; a Warehouse must not be a group (`GROUP_WAREHOUSE`) and must belong to the step's company when that is known (`OTHER_COMPANY`, which names the step's own company and never the record's; it tells the builder to look up a Warehouse of that company with `is_group` 0; unknown company: only the first two checks). Not run by `check_shape` (the migration patch) or `check_filled`. Child-row warehouses are not looked at | live demo 4 faults 2 |
| BO2 | The exact first ask ("When a web call sends me an order mail, find the customer and the items ... make a draft Sales Order.") was answered with "paste the order mail" in 5 runs of 5, although `ROUTINE_WHEN` was live. Cause (ASSUMED: the run log shows "1 tool" and no tool name): the always-on skill `base-missing-facts` says "a person is in the chat and the value changes the result: ask once", and nothing said a routine needs no sample. Now: `agent_persona.ROUTINE_WHEN` adds "Never ask for a sample: its text comes when it runs." (framework 3967 of 4500, fullest 5216 of 6000, `test_agents_self_knowledge` holds); `missing-facts` has a table row for "when X happens, do Y"; `GUIDE["when"]` says "Build it now: never ask for a sample mail". The plugin's tool description for `propose_routine` is outside this repo: it needs the same sentence (see the report) | live demo 4 fault 1 |
| BO3 | No check refuses an "identical" routine. The only hard check is the title clash. Live, the model said "an identical routine already exists, it is running" of a routine that was OFF (the list had `on` false). Now `builder.TITLE_TAKEN` (the refusal still starts "You already have a routine with this title on this agent") names the title, its id and whether it is switched on or off, and gives both next calls: change that one (`routine` and only what changes) or use another title. `self_routines.read("list")` adds `note` = `LIST_NOTE`: an off routine does not run; an existing on routine is said so and the person is asked about a change; an off one is offered a change or a new one; a new one is made, with another title, whenever the person asks | live demo 4 faults 1 and 3 |
| BO4 | Supersedes BW2. A saved web call routine CAN be changed from chat. `UPDATE_TRIGGERS` includes `webhook`. `_UPDATE_FIELDS` reads `trigger_config`; `_stored_trigger` carries `fields`, so a change of only the steps keeps the names the call sends (else the call's text would be dropped). The web address, the secret and the hash are server fields (`jarvis_routine._SERVER_FIELDS`): a save never touches them, so the change keeps them. The routine is saved OFF as every update (`switch_off`); the person switches it on again. The card's `diff` shows a change of the names (`_same_start` compares them; label "When") and `before` names the stored ones. The answer note is `app_step_guide.KEPT_WEBHOOK` instead of `START_WEBHOOK`. The KIND of a start is still never changed: to a web call refused with `UPDATE_TO_WEBHOOK`, from a web call with the new `UPDATE_FROM_WEBHOOK` (its secret would stay behind); state and app event starts stay `UPDATE_OTHER_TRIGGER`. `_check_kind` lost its `update` argument; the kind check is `_check_kind_kept`. `apps_by_itself` goes off when the steps or fields change (`_keep_apps_by_itself`, unchanged). No schema change | live demo 4 fault 3 |

## Amendments: the first ask and the change card, live demo 5 (2026-12-07, branch w58/first-ask-when)

| # | Rule | Source |
|---|---|---|
| FA1 | A "when / whenever / every time X, do Y" ask is a routine built now, never an errand. With the Gmail app connected the exact ask was answered with `recall`, ToolSearch, `list_connector_actions` and 3 Gmail `search_threads`, then "forward the order mail" (BO2 held only for an agent with no mail app). Cause (ASSUMED: the run log has tool names but no reasoning): the per-turn line `connected_apps.prompt_line` ("[Connected apps you can use via list_connector_actions / call_connector: Gmail (Mail and drafts)]") invites a search, sits in the turn itself, and nothing of equal weight said a "when" ask is not looked up; the always-on skill `missing-facts` even said "First, look ... the records you can read". Now one short rule in five places, strongest first: (1) the per-turn note `agent_persona.WHEN_NOTE`, added by `who_is_chatting` for an agent with the routine tools, in the `[Context: ...]` line that follows the apps line and sits next to the person's words (not in the persona budget; plain words, no bracket or backtick; before the suggest note so that stays last); (2) `agent_persona.ROUTINE_WHEN`: names "when", "whenever", "every time" and "Never search mail, apps or records for an example, and never ask for one: it comes when it runs" (framework 4039 of 4500, fullest 5288 of 6000, measured with the real composer, `test_agents_self_knowledge` holds); (3) `base-missing-facts`: step 4 of "First, look" says not to look for an example for a "when" ask (a lookup for another value, such as a Warehouse, stays), and the table row says never search mail, apps or records; (4) `GUIDE["when"]`; (5) the `agent-builder` skill. The plugin's tool descriptions are outside this repo (see the report) | live demo 5 fault 1 |
| FA2 | The change card of a routine that is on now says so plainly before Confirm: "Saving switches it off. Test it, then switch it on." (`builder.SAVING_SWITCHES_OFF`, the last line of the card's `will`; not shown for a routine that is off; a new routine never has it). BO4's "a change saves it off" is kept. The card no longer sends `was_on`: both renderers (`telegram_cards.self_card_text` and `PendingCard.vue`) print the fixed "It is on now. Test it again, then switch it on." for that key, which read as "it stays on" and was shown next to a routine the change then saved off (and an ON routine was switched off with no plain warning). It sends `on_now` (bool) instead; those two renderer branches are now never fed and can be removed by their owner, or switched to `on_now` | live demo 5 fault 2 |

## Amendments: a routine that switched itself off tells the owner on Telegram (2026-12-07, BASE-4, branch w60/turn-back-on)

App: `agents/telegram_turn_on.py` (new), `agents/telegram_buttons.py`, `agents/runner.py`. Schema: the `verb` Select
of `Jarvis Channel Button` gains `turn_on` (migrate). No plugin change (the button rides the callback letter `n`),
no tool-schema change. Tests: `jarvis/tests/test_agents_turn_back_on.py`. The ids are `TO1` and up, because `TB1` to
`TB10` are already the template-builder rows.

| # | Rule | Who decided |
|---|---|---|
| TO1 | When the third failed run in a row switches a routine off (`runner._count_failures`, which returns True only for the run that took it from on to off), the routine's OWNER gets ONE message in their private chat on the agent's bot: "<Routine> switched itself off after 3 failed runs. Last error: <plain error, at most 140 characters>." Buttons: Open (a URL button to `/jarvis/agents?agent=<agent row>`, the Agents page that holds the routine; only on a public https site, else the line "Open it in Jarvis: <path>" is added) and Turn back on. The routine page has no link of its own per routine, so Open goes to the agent's page | BASE-4 brief; Open target ASSUMED |
| TO2 | The message is sent by `runner._finish` AFTER the run is committed (next to `run_reply.tell`), through `telegram_buttons.send_with` (which commits). A `commit=False` finish (never a failed run today) keeps the old plain channel notice. The bell and the routine's group notice are unchanged and still written before the commit; their channel send is off (`_notify_switched_off(channel=False)`) so the person gets one Telegram message, not two. When the button message cannot go (Telegram off, no active link, the person may not use the agent, a refused or failed send) the plain notice goes through `channels.send` as before. A failure of any of it is logged and never fails the run | BASE-4 brief |
| TO3 | At most one message per switch-off: a cache key per run (`jarvis:tg_switched_off_told:<run>`, 7 days, `nx`) on top of the one-time switch-off result of `_count_failures`. A routine that is switched on again and fails 3 more times gets a new message | BASE-4 brief |
| TO4 | The Turn back on button is a `Jarvis Channel Button` row (`telegram_buttons.make("turn_on", routine=, run=, minutes=7 days)`; ASSUMED 7 days, the draft questions use 10 minutes and other buttons 24 hours: the owner may read this days later). It rides the letter `n` (the plugin accepts only `argnmox`): `telegram_buttons._letter_ok` accepts `n` for `turn_on` and no other letter. Callback data `jv:n:<22-char token>`, at most 64 bytes. Nothing new is signed or trusted: the press is `jarvis.api.channel_press`, signed with the presser's own direct message key, and `telegram_buttons.press` runs every check first (active link to the button's person, private chat, the very message, button live and in time, agent on, Telegram on, person may use it) | SD7 pattern |
| TO5 | `telegram_buttons._agent_refusal` also refuses `turn_on` unless the routine is the presser's own routine on this button's agent ("This routine is not yours to run here."). It does not need the agent's routine tools: switching a routine on is the person's own switch | BASE-4 brief |
| TO6 | `telegram_turn_on.press`: refused while all agents are paused ("All agents are paused on this site. ..."; checked fresh with `user_agents.is_paused`); a routine that is on already answers "It is already on." and uses the button up; else the button is used up BEFORE anything runs, then `routine_store.set_enabled(routine, True, owner=<presser>)` runs as the presser (`impersonate`). That is the only path that can switch a routine on, so the save checks run again (the agent is live, not a draft and usable by the owner; trigger; steps; the failed-run count starts again). An app event's switch-on read is taken as on the routine's screen (`trigger_apps.take_watch`): a refused read answers `OFF_NOTE` and the routine stays off. Answer "Switched on." on success | BASE-4 brief |
| TO7 | A refusal (`PermissionError`, `ValidationError`, `DoesNotExistError`) rolls back to a savepoint, gives the button back (Live, so it works once the cause is fixed) and answers the plain sentence; any other error is logged and answers "That could not be sent. Try again in a minute." with the button given back. A second press after success: "This button was already used." | `telegram_buttons._run` pattern |
| TO8 | ASSUMED: the switch "Telegram may make changes" (`telegram_changes`, used by Submit and the approve cards) is NOT checked: turning ON a routine that the owner switched on before is no write to a record, and the brief's check list does not name it. If the owner wants it, add `telegram_drafts._write_refusal(agent)` to `telegram_turn_on.press` | ASSUMED |

## Amendments: Connect an app from the builder card (2026-12-07, BLD-4, M-131, U22)

| # | Rule | Source |
|---|---|---|
| CB1 | The `agent` and `routine` confirm cards (`builder.agent_card_of`, `builder._routine_card`) carry `connect: [{connector, label, ready}]` ONLY when an app the card needs is not ready for the person; the key is absent otherwise. `connector` is the app KEY (the same key an agent's list and `list_my_apps` use), never a connector row name. `ready` is false when the server builds the card; the SPA flips it. Built by `agent_apps.connect_rows(keys)` from the caller's own `connected_apps()` (their own row, or the one the company shared with them): another person's connection is never read or named, and no token, URL or secret is in a row. It never raises: when the connectors cannot be read the card shows no button | M-131, U22 |
| CB2 | What a card "needs": an agent card, every app on its list (`after["apps"]`); a routine card, the `app` of each `app.*` step and of an `app_event` start's `trigger_config` (`builder._routine_app_keys`). The builder cannot write an app event start today (`BUILDER_TRIGGERS`), so that part only covers a routine saved from its screen. Confirm is never blocked by a missing app: a routine saves off, an agent saves with the app on its list. `propose_agent`'s own `connect` (`{key, label, link}` for the model) and the template use answer are unchanged | M-131 |
| CB3 | SPA (`PendingCardConnect.vue`, loaded by `PendingCard.vue` for kinds `agent` and `routine` with a non-empty `connect`): one row per app, "Needs <App>" with a frappe-ui Button "Connect <App>", or a green Badge "Connected" once ready. The button does what the Agent settings Apps area does (`AgentAppsSection.connect`): `shell.openSettings("connectors", {browse: true})`. That pane has no done event, so after a press the card reads `list_my_apps` again when the Settings dialog closes or the window gets focus, and each app found there with `connected: true` turns ready. A failed read leaves the button. No new endpoint, no schema change | U22 |
| CB4 | Telegram (`telegram_cards.self_card_text`): one line "Needs <App>, <App>: connect it in Jarvis." (labels escaped), only for entries with `ready` false; no button. The phone card (`pwa/src/components/PendingCard.vue`) shows the row "Needs <App>" "Connect it in Jarvis" and no button (the phone has no Settings dialog) | U22 |

## Amendments: step words, calculation card, waiting card, outcome table (2026-12-07, STEP-7 and SLC-RC2, branch w61/step-cards-outcome)

App: `agents/step_words.py` (`step_cards`, `calculation_card`), `agents/outcome_table.py` (new), `agents/api_routines.py`. No schema change, no tool-schema change, no migrate. SPA: `RoutineStepsDialog.vue`, `RunOutcomeTable.vue`, `RoutineRunDrawer.vue`, `AgentRoutinesSection.vue`. Tests: `jarvis/tests/test_agents_step_cards.py`. The ids are `SK1` and up, because `SC1` to `SC22` are the start-control rows.

| # | Rule | Source |
|---|---|---|
| SK1 | Every step of a RoutineDTO (`list_routines`, `get_routine`) gains `words` (the step in plain words, `step_words.step_line`, the same words as the save card and `propose_routine`; never made in the SPA) and `calc` (null, or the calculation card of a `code.method` step). All 12 registry step kinds have words (a test loops `step_registry.STEPS`). A step that cannot be worded gets its label (else "Unknown step.") and never hides the others | STEP-7, U4 |
| SK2 | `calc` = `{name, sentence, settings: [{label, value}], example}` from `calculations.CALCULATIONS`: the name made readable ("Reorder qty"), the calculation's own sentence, each number setting with the step's value (else the default; a setting with neither is left out) and the calculation's one worked example. No code, no way to edit the logic. A method the app does not have gives `calc: null` | STEP-7, U15, M-125 |
| SK3 | SPA: the routine row menu (owner only) gains "What it does", a read-only Dialog (`RoutineStepsDialog.vue`) with the numbered `words` of each step and, under a calculation step, its card. Jarvis changes steps in the chat, so the Dialog has no edit control | STEP-7, U4 |
| SK4 | The waiting card: `RunDTO.approval` (a run in `waiting_approval`) gains `total` (the number of changes it waits on) and `since` (the creation time of the approval request). The run view says "Waiting for your OK on 3 changes. Asked 5 minutes ago." above the changes | STEP-7, U6 |
| SK5 | The chained-write plan card (U13): a value an earlier write makes reads "(the Customer made for this item as cust)" in the item's own fields (`plan._chain_words`, unchanged). The outcome table (SK6) adds the line "Uses the Customer made in step 3." to a write that follows an earlier write's record, and lists the rows of one item together. `RunDTO.approval` gains `outcome` (the same `{rows, total}`, null unless the run's plan matches its approval request), and the run view draws it above the changes. The approval card of the approvals pages and of the chat (`PendingCard.vue`) is NOT changed: it shows the changes and the chain words only | STEP-7, U13 |
| SK6 | `TestDTO` (`RunDTO.test` of a test run) gains `outcome` = `{rows, total}` (`outcome_table.build`): one row per item the run planned (the run's plan) or set aside (its exceptions that name an item), at most 50 rows, `total` the full count. A row is `{step, item, record, name, action, outcome, status, reason, uses}`: `item` counts from 1; `record` is the record type; `name` is "new" for a record to be made, the record's name for one to change, or "" when not known; `action` is Create, Update, Send email, "Skip, use as it is" (an upsert that found its record) or Skip (an item set aside); `outcome` is "Would do", "Set aside" or "Refused" and `status` the code `would_do`, `set_aside`, `refused`; `reason` is the first message of the exception ("" for a planned item). Refused = the exception codes `differs` and `permission_denied`; every other item an exception names is set aside. Built only from the run's own plan and exceptions, shown to the run person only (as the rest of the run), nothing is read from a record | SLC-RC2, W75, W78 |
| SK7 | Order: by step then item; when any write uses an earlier write's record, the rows of write steps go by item then step, so one item's chain reads together (a check or think step's item number counts in its own list, so its rows stay in step order, first). The SPA draws the table (`RunOutcomeTable.vue`, frappe-ui ListView and Badge, as the agent changes list) in the test result of the run view, above "Would do"; no table for an older test run or one that planned and set aside nothing | SLC-RC2 |
| SK8 | `PendingCard.vue` (web and phone) no longer has the `was_on` branch (FA2): the card sends `on_now` and the line "Saving switches it off. Test it, then switch it on." in `will`, which both cards already print. `telegram_cards.py` still prints its own line for `was_on` and is not changed here | FA2 |

## Amendments: run checks C2 and C4 (2026-12-07, BASE-10, branch w62/run-checks-c2-c4)

App only. No schema change, no migrate, no patch, no plugin or tool-schema change. Files: `agents/run_checks.py` (new, pure),
`agents/steps/plan.py` (`build`, `_set_aside_repeat`), `agents/steps/flow.py` (`notify_owner`), `agents/run_reply.py`
(`report_lines`). Tests: `test_agents_run_checks.py`. C1 (read-back) is `steps/readback.py`. C3 (the action equals what the card
showed) exists: a routine's plan is bound to the approved card by `plan.digest`, checked in `plan.planned` before any write, and
`plan.match_saved` checks each call against the saved step; a chat card runs the stored call after `pending_confirm.consume`
(`api.dispatch_confirmed`), the card being built from that same call. There is no separate code named C3.

| # | Rule | Source |
|---|---|---|
| RK1 | C2 runs in `plan.build`, per item, before the item takes one of the `MAX_CHANGES` places and therefore before the card and before the trial (`steps/trial.py`). Only `create_doc` entries (`erp.create_draft`, and `erp.upsert` that creates) are compared; updates and emails never | BASE-10, base design part 5 |
| RK2 | "Same" (conservative): same record type AND every set value equal, child rows included, after trimming, folding the case of text, reading 1, 1.0 and 1.00 as one number and ignoring empty values; or an upsert create with the same record type and the same `key`. Text and number stay different ("10" is not 10). One other value, another date, another row order or fewer rows make two creates different. A title field or naming field alone never makes two creates the same (two orders of one customer are normal) | ASSUMED (the design says "the same key") |
| RK3 | A value filled just before the write (`from_write` slot) names the record made for ITS item, so two items with the same slot are the same only when they are the same item (`i`): two items of one step are never the same by a shared slot; two write steps on one item can be | ASSUMED |
| RK4 | The second create is set aside: `ctx.exceptions` `{step_no, item, code: "duplicate", errors: ["The same <Doctype> is already planned in this run (item M)."]}` and the run note "Item N: the same <Doctype> is already planned in this run (item M).". When the first is in another step: "(item M of step K)". The outcome table shows it as "Set aside" (`duplicate` is not in `REFUSED_CODES`). A later write chained to the set-aside item stops cleanly with its own "no record was made for this item" line (`plan.fill_chain`) | BASE-10 |
| RK5 | C2 limits: only the creates of this run's plan are compared. A retry skips committed items before the check, so a create that repeats one an earlier try of the same run already made is not caught here (the committed key stops the same item, not a look-alike) | known limit |
| RK6 | C4 runs where a think step's text becomes a run report: `flow.notify_owner` (the text of `body_from` only, never the template, the count or the draft lines) and, for a run with no `notify.owner`, the text of the last step in `run_reply.report_lines`. Only when the text was written by a `think.json` step; a code step's text or a fixed text is never checked. Run reports only; the chat is not checked (G9, default) | BASE-10, G9 |
| RK7 | The data a number must be in: the output of every earlier step and `context` (the web call's or app message's data), except the output of the think step that wrote the text; a number, a number inside a text, or the length of a list of that data (the count of the items). A number found within half a paisa, or equal to a data number rounded to a whole number, one or two decimals, is found | BASE-10 |
| RK8 | Reading numbers: digits with thousands commas (1,234 and 1,25,000) and a decimal part, commas dropped, so "1,25,000.50" is 125000.5. Left out: dates and times (2026-12-07, 07/12/2026, 7 Dec 2026, Dec 7th, December 2026, 10:30), ordinals (3rd), list numbers at the start of a line (1. and 2)), digits glued to a name or code (INV-0023, Q3, v2) and a number of one or two digits that is also in the think step's prompt. A larger number of the prompt is still checked | BASE-10 |
| RK9 | A number the model counted or added itself is not in the data and is listed: the check does no arithmetic | ASSUMED |
| RK10 | A report with numbers that are not found is STILL SENT, with one last line "Check these numbers: X, Y (not found in the data)" (at most 8 shown, then ", and N more"); the line is kept when the text is cut to `MAX_NOTICE`. The step output gains `numbers_not_found` (list) only when there are some; a test run shows the same line | BASE-10 |
| RK11 | The last-step fallback of `run_reply.report_lines` adds the same line as a separate line of the report; the run's counts ("Done: 3 emails sent") and notes are made by the app and never checked | BASE-10 |
| RK12 | Contract state: no new DocType or field, no change to a tool schema, no change to the plugin, persona, fleet or admin | BASE-10 |

## Amendments: routine model slots and trigger leftovers (2026-12-07, SLC-T1 and RLY-R14, branch w63/trigger-hardening)

App: `chat/admission.py` (slot API), `agents/steps/think.py`, `agents/steps/__init__.py` (`ModelBusy`), `agents/runner.py` (`_run_step`, `MODEL_BUSY`), `hooks.py` (one persistent cache prefix). No schema change, no tool-schema change, no migrate.

| # | Rule | Source |
|---|---|---|
| TH1 | R14 model slots. A think step holds one model slot around each model call (`think._ask_in_slot`: take, `charge_model_call`, `_ask`, release in `finally`). The API is in `chat/admission.py`: `take_routine_model_slot(wait_s, between=, sleep=)`, `release_routine_model_slot(token)`, `routine_slots_held()`, `routine_slot_limit()`, `RoutineSlotBusy`. Slots are leases in a Redis sorted set (`jarvis:routine_model_slots`, token to lease end, 150 s, longer than the 125 s call), never a DB row, so nothing is locked while a run waits. A slot is given when fewer than `routine_slot_limit()` (half the chat cap, at least 1) are held AND chat turns in flight (`_shard_inflight`) plus held slots stay within `_max_inflight()`; the slot is added first and removed again when the count is over, so two callers never both pass a full house. The prefix is in `persistent_cache_keys` (the 5-minute clear must not drop the leases). The chat path (`accept_or_queue`, `promote_next`, `pump.py`) is NOT changed and does not count routine slots: a routine yields to chat, chat never waits for a routine. The site run cap (`trigger_pending.site_busy`) is unchanged | RLY-R14 |
| TH2 | No slot: the call waits at most `ROUTINE_SLOT_WAIT_S` (45 s, polling every 3 s, committing and sleeping through `runner._commit` and `runner._sleep`, so no row stays locked and tests can patch the wait). Then `steps.ModelBusy` (not a `StepError`, so a `for_each` step never swallows it item by item) ends the run as `stopped` with the note `runner.MODEL_BUSY` ("Jarvis was busy with other work, so this run stopped. Run it again in a few minutes."), step code `model_busy`, no model call charged. `stopped` is not a failure: it does not count toward the routine switching itself off (`_count_failures`), the owner gets the usual stopped notice (bell, Telegram, chat), and "Run again" works (`runner.retry`). A trigger event is NOT started again by itself (a retry would restart a `for_each` step at item 0 and charge its calls twice). When the slots cannot be read (Redis or the count fails) the call goes on with no slot and the error is logged: counting never fails a run | RLY-R14 |
| TH3 | Telegram result line of a trigger run: already built, no code added. A run of every start kind (`schedule`, `document_event`, `state_reached`, `webhook`, `app_event`) ends through the same `runner._finish`, `runner._notify_done` / `_notify_failure` and `notify.owner` -> `runner._notify` -> `channels.send` to the owner's linked Telegram; only `dry_run` is told apart (no notice). `run_reply` stays silent for them as for a schedule (it answers a chat or a button). Tests pin that each kind sends the same one notice a schedule sends, and that a run a Telegram button started still gets one message, not two | SLC-T1 |
| TH4 | Set up a trigger from chat: schedule, record event (`document_event`) and web call (`webhook`) can be made AND changed from chat (`builder.BUILDER_TRIGGERS`, `UPDATE_TRIGGERS`). Record reaches a state (`state_reached`) and app event (`app_event`) are screen-only by W48 and BO4: the builder refuses them with `OTHER_TRIGGER_KIND` (save as manual, tell the person to open the routine, How it starts) and a chat change of such a routine is refused with `UPDATE_OTHER_TRIGGER`. NOT built. A build would need: the kind in `BUILDER_TRIGGERS`, `KIND_KEYS`, `_trigger_values` (`trigger_config`), `_when_words`, the trigger schema of `propose_routine` / `save_routine` in the PLUGIN repo and its tool-names digest, the screen's live "Check the watch" read, the per-owner (3) and per-site (10) caps for app events, and `guide_text()` (7916 of 8000 chars, full) | SLC-T1, W48, BO4 |

## Amendments: "Not now" button and the stack offer (2026-12-07, BASE-14 and STK-8, branch w65/not-now-stack-offer)

App: `agents/suggestions.py`, `chat/agent_persona.py` (`_offer_note`), `chat/api.py` (`_with_user_agent_name`), SPA `OfferNotNow.vue`. No schema change, no tool-schema change, no plugin or persona-body change, no migrate. The SPA needs a rebuild.

| # | Rule | Source |
|---|---|---|
| NN1 | ASSUMED, owner to confirm. The marker is found on the server at read time, from a fixed opening line. Nothing records an offer today (the model says it in its own words), so each offer has one fixed line (`suggestions.OFFERS`: Telegram "Want me on Telegram?", computer "Want me to use a computer?", sharing "Want to share me with your team?"). The per-turn note (`who_is_chatting`, via `_offer_note`) tells the model to open an offer with exactly that line. `get_conversation` (`_with_user_agent_name`, the person's own agent thread only) sets `offer = {feature}` on the NEWEST finished agent reply that contains the line, after case, spacing and punctuation are ignored. No new field on `Jarvis Chat Message`, no hidden tag in the model text (so nothing leaks to the stream or to Telegram), the browser never reads the text. A reply that does not open with the line gets no button (the offer stands as plain text) | BASE-14 |
| NN2 | The marker is dropped while the person's "Not now" holds (`quiet_features`, 7 days, owner 2026-12-08), so the button stays gone after a reload. A shared agent and a person who is not the owner get no sharing line. The computer line is given only where the site has a computer and the agent lacks it (as `suggest_line`). The offer lines sit before `WHEN_NOTE` in the note. OWNER CONFIRMED 2026-12-08: Telegram turns carry no per-turn note and have no button, so no marker is asked for there | BASE-14 |
| NN3 | The SPA shows one frappe-ui `Button` "Not now" (`components/chat/OfferNotNow.vue`, copied from `GoalPill`) under the latest reply only, in an agent thread, when the reply has `offer`. A tap calls `jarvis.agents.suggestions.not_now(name, feature, routine?)` (`name` = the agent row name), then the button hides; a failed call keeps it and shows a toast | BASE-14 |
| NN4 | STK-8: the offer "This routine has run well 5 times. Share it as a stack?" (`STACK_LEAD`) is built but OFF (`suggestions.STACK_OFFER_READY = False`). Reason: no action exists for it to point at. The stack endpoints (`save_stack`, `set_stack_access`, `publish_stack`) have no screen and no caller, a routine has no `from_stack` field, and nothing records that a routine was shared, so "not yet in a stack" and "never offered after it is shared" cannot be answered. When a share action exists, flip the flag and add the "already shared" test to `stack_candidate` | STK-8 |
| NN5 | STK-8 rules when it is on (ASSUMED): a routine of the person's own agent with 5 or more `Jarvis Routine Run` rows of status `completed` (`_routines_with_runs`, one `frappe.qb` read, most runs first); one candidate per turn; the marker is `{feature: "stack", routine}`; "Not now" (`not_now(name, "stack", routine)`, routine must be the person's own on that agent) is kept per routine as a user default `jarvis_agent_not_now:<agent_id>:stack:<routine>` and never expires (the prompt of 2026-12-07 wins over the 30 days of the inventory; the inventory condition "others share the role" is dropped). "Once" is the model's once-a-chat rule as in BASE-14; the app does not count offers | STK-8 |

## Amendments: output standard, the rest (2026-12-07, BASE-3, branch w64/output-standard)

App: `agents/error_words.py` (new), `agents/runner.py`, `agents/run_reply.py`, `agents/telegram_layouts.py`, `agents/telegram_groups.py`, `agents/telegram_buttons.py`. SPA: `lib/toolLabels.js`, `views/ChatView.vue`. No schema change, no tool-schema change, no new Telegram callback letter. Tests: `jarvis/tests/test_agents_output_standard.py`, `frontend/src/lib/toolLabels.spec.js`.

| # | Rule | Source |
|---|---|---|
| OS1 | The working line is ONE line made by code (`toolLabels.workingLine`): the tool's plain words, with the record type when the call names one ("Fetching Sales Order records", "Drafting a Quotation"). The record type is `args.doctype` (also `reference_doctype`, `ref_doctype`, `dt`, or the `doctype` inside `doc` / `values`; a report tool reads `report_name`), else what follows the tool name in the agent's own title of the call. A value that is not one short line of plain text (braces, quotes, `=`, more than 60 characters) is not shown. With no record type the line is the plain label ("Looking up records"), never a sentence with a hole. `ChatView.toolPhrase` and the expanded tool rows (`toolCallLabel`, via `recordLine`) read it. The live start event carries only the title, so the live line names the type only when the title does; real arguments reach a finished row | BASE-3 moment 1 |
| OS2 | Fixed error words (`error_words`): six kinds (`denied`, `not_found`, `invalid`, `limit`, `unavailable`, `failed`), ONE sentence each, ending with a next step. A slot holds only a record type or label the site wrote, one line, at most 60 characters. `CODE_KIND` maps every step error code, run exception code, ERP tool code (`steps._TOOL_CODES`), agent wire code (`agent_errors.CODES`) and connector failure key to a kind; tests scan the source for each `StepError("code"` and read the code tables, and fail until a new code is mapped. An unmapped code reads `failed`. `_failure_kind` (may the model retry a write) and `agent_errors.CODES` (what an agent's model reads) are different questions and are not changed | BASE-3 moment 4, Q6c |
| OS3 | `steps.tool_error` (every failed ERP read or write of a step, and the trial notes) no longer carries the ERP's own text: the person reads the kind's sentence; the ERP text stays on the error (`.detail`) for the Error Log. ONE exception, ASSUMED: `invalid_input` (the request itself can be fixed, e.g. "Please enter Delivery Date") keeps the ERP's sentence, because the field it names is the next step and fixed words cannot name it. A step that dies on an exception nobody expected reads its kind (`runner`): `PermissionError` `denied`, a missing record `not_found`, an exception `_failure_kind` calls fixable `invalid`, a lock wait or deadlock `unavailable`, a too-large result `limit`; a bare `ValidationError` (a credit limit, a closed period) stays `failed`. The step row's `error_code` is the kind (`internal` stays for `failed`). The run report, the bell, the group message and the Telegram result read the run's `error`, so they carry the fixed words | BASE-3 moment 4 |
| OS4 | A refused Telegram start (Run again, Run now) answers a `PermissionError` or a missing record in the fixed words (`denied` / `not_found` about "this routine"); a refusal the runner wrote itself is already a sentence and is shown as before | BASE-3 moment 4 |
| OS5 | Show more on the run report (found, not built here): a Telegram result of a run a button started is cut at `run_reply.TELEGRAM_FIRST` (1,500 characters) on a line boundary; the rest rides a single-use signed `show_more` button on the existing letter `m` (`Jarvis Channel Button.rest`, Long Text). No new letter | BASE-3 |
| OS6 | In a group a routine message is at most two lines (`telegram_layouts.group_cut`: the first two non-blank lines, each cut to 200 characters with "...", bold kept). Two exits use it: the result of a run asked for in a group (`run_reply._tell_telegram`: the title, then the state and the first report line, e.g. "Finished. Done: 12 emails sent"; a waiting message cut the same) and the routine's group delivery (`telegram_groups.send_routine_message`, same return values: the group gets the subject and ONE line of the text; the whole text stays in the owner's bell and own chat). A press in a group is refused (the plugin answers only `isGroup === false`), so a group has NO Show more button: it keeps the Open in Jarvis link, and the whole report (with Run again and Show more) goes to the person's own chat, where the buttons work. A routine delivered to a group keeps its bell and own-chat notice, which carry the whole text | BASE-3, base design section 4 |

## Amendments: security review fixes, routine engine and writes (2026-12-07, branch w66/sec-engine-fixes)

App only. No schema change, no migrate, no patch, no plugin change. Findings of `plans/2026-12-06-build-waves/SEC-REVIEW-2026-12-07-engine.md` (F1, F2, F3, F5, F6, F7, F9) and F3 of the Telegram review. Not done here: engine F4 (owner decision) and F8 (accepted). Tests: `test_agents_sec_engine.py`.

| # | Rule | Source |
|---|---|---|
| SE1 | The trial (`steps.trial`) tries at most `TRIAL_MAX` (20) creates or updates per run (it was `plan.MAX_CHANGES`, 150); the rest pass untried and are checked at the real write. A tried change counts whether it passed or failed. InnoDB keeps a row lock taken after a savepoint when the savepoint is rolled back, so a long trial held the naming series row and every target row until the step's next commit. `runner._prepare` now calls `_commit()` right after `trial.check` returns (the sandbox is gone). It is safe there: no write of the run is half done, because a real write commits its item, its committed key and the never-twice mark together (`_persist_committed`) and only the write steps after the plan step do that; what is uncommitted is bookkeeping and the in-memory plan | engine F1 |
| SE2 | A start from outside (`runner.KEPT_BY_CARD`: web call, app message, record event, state event; every automatic kind but `schedule`) never replaces a waiting approval card. `runner._keep_waiting` raises `runner.WaitingCard` (a `RoutineBusy`, with `.run` = the waiting run) before any budget is used. `triggers._start` keeps the start (`trigger_pending.hold`, as for a running routine) and, after its savepoint rollback, calls `routine_ask.tell_held`: ONE notice per waiting card (bell, plus Telegram when the owner is linked; `HELD_KEY` set with `nx`, lives `expire_hours`). The kept start runs when the card is answered or ends (`trigger_pending.drain` tries it every minute; it gets `BUSY` while the card waits). `drain` ages kept starts out after `max(24, expire_hours + 1)` hours, so a start never outlives its card silently. A hold that fails (50 kept) already tells the owner once a day (`note_skipped`). Manual "Run now" and a schedule slot still replace the waiting run (M-104, no stacking); a dry run is still refused. Existing waiting cards are unchanged | engine F2 |
| SE3 | Never twice per item. `plan.sources` now also traces the items of an `app.read` answer (pointers `[out, index]`, through think and check steps); `plan.build` keeps those pointers apart (they never feed `_origin`, `_record_of` or `_source_check`) and leaves out, silently like a committed item, an item whose every app item key (`outside_text.item_key`, the same 16 characters as `content_keys`) was first seen by ANOTHER lineage (`outside_text.handled_items`). One new mail in a list makes only the new item. A test run never skips; an item with no traced app item is never held back; a web call with data keeps its one body key (`handled_items` is empty for it). Replaces the known limit of AR11 for runs whose lineage reaches the app read. A best-match lineage (a think step over the whole list) can name the wrong mail; the held-back item is simply not made again and the next run offers it again only if its mail is new | engine F3 |
| SE4 | C4 is linear: `unfound_numbers` sorts the finite data numbers once (`run_checks._ordered`) and `_found` does a set look-up plus one `bisect` for the half-paisa window (same strict `< 0.005` rule); the list of missing numbers has a set beside it. 2,000 text numbers against 20,000 data numbers: 19 s before, about 0.05 s now | engine F5 |
| SE5 | At most ONE Error Log row per trial (`trial.check`): the first trace, with "N more trial error(s) in this run, not logged." | engine F7 |
| SE6 | `plan.amount_of` (the money cap) works the amount out inside `preview_sandbox` (rows, jobs, after-commit callbacks and request queues are undone), not a bare savepoint. A sandbox failure (`PreviewSandboxLost`) reads as "amount not known", so the change asks | engine F7 |
| SE7 | Known limits of the trial (documented, not fixed): a record type named by an auto-increment sequence burns a number per trial (MariaDB `nextval` is not rolled back; `tabSeries` naming is safe, PC5); HTTP or mail sent directly inside a hook of the owner's own site, and a realtime event with `after_commit=False`, are not undone (the sandbox's own limit). The never-twice key folds the text first (`outside_text._fold`: white space runs count as one space, the ends are trimmed; case is kept). Keys saved before this change for a text with irregular white space no longer match once; the list stays a 1,000 entry FIFO | engine F7, F9 |
| SE8 | `step_registry.outside_fed` fails closed: a producer step the walk does not know returns True (only the fetch steps return False), as `web_fed` does. The only saved shape this changes: a think, check, calculation or `erp.get` (`input_from` or `name_from`) whose source is the `out` of a WRITE step (`erp.create_draft`, `erp.update`, `erp.upsert`, `erp.send_email`); a write after it now always asks and carries the taint line. Every producer of the builder's own shapes (`erp.list`, `erp.get`, `think.json`, `check.*`, `code.method`, `app.read`) is handled as before | engine F6 |
| SE9 | `routine_ask.record_apply(run, status, error, state=None)` counts the committed keys (`<step>:<item>`, `S.COMMITTED_KEY`) against the planned items of the plan snapshot. `Applied` only when the run completed and every planned item landed. The select has no "partly" option, so anything less is `Failed` with the counts first in `apply_reason`: "Partly applied (2 of 5).", "Nothing was written (0 of 5).", or, for a failed or stopped run, "2 of 5 changes were written. <plain error>" (140 characters). `runner._finish` passes the run's own state; `runner.stop` now calls it too, so an approved run stopped half way no longer stays `Pending` | telegram review F3 |

## Amendments: security review fixes, Telegram and builder (2026-12-07, branch w67/sec-telegram-builder-fixes)

App: `agents/steps/__init__.py`, `agents/telegram_turn_on.py`, `agents/telegram_buttons.py`, `agents/run_reply.py`,
`agents/suggestions.py`, `agents/builder.py`, `agents/step_registry.py`, `jarvis_user_agent.py`; SPA `lib/toolLabels.js`.
No schema change, no tool-schema change, no migrate. A frontend build is needed (toolLabels). Tests:
`jarvis/tests/test_agents_sec_tg_builder.py` and `frontend/src/lib/toolLabels.spec.js`.

| # | Rule | Source |
|---|---|---|
| ST1 | `steps.tool_error` keeps the ERP sentence ONLY when its SHAPE is a missing-field request: "Please enter X", "X is mandatory" or "is required", "Value missing for: X" (field labels only: no digits, no punctuation but `,:()-_`), or Frappe's `[Doctype, new-...]: fieldname` of a new record. The kind is NOT used: ERPNext throws "Please enter Delivery Date" as a plain `ValidationError`, which is `not_fixable`. Every other `InvalidArgumentError` (credit limit, duplicate, stock, closed period) reads the fixed `invalid` sentence; the ERP text stays on `error.detail` for the Error Log | Telegram review F1 |
| ST2 | The precheck sentence "Please enter Delivery Date" is kept (it is the next step for the person) | Telegram review F1 |
| ST3 | A real `frappe.ValidationError` through `api._translate_write_error` then `tool_error` carries no customer or amount in `message` | Telegram review F1 |
| ST4 | [Turn back on] works only while the routine is off by the 3-failure rule (`failed_runs >= runner.MAX_FAILED_RUNS`; every switch-on resets the count). Otherwise the button is used up and answers "This routine was changed since. Open it in Jarvis." and nothing is switched on | Telegram review F4 |
| ST5 | `telegram_turn_on.send_notice` returns True when Telegram took the message OR the switch-off was told already, so `runner._tell_switched_off` never sends the plain notice as a second message. `telegram_buttons.send_with` returns the message id even if marking the button rows fails afterwards (logged, rolled back, rows stay not live) | Telegram review F5 |
| ST6 | `suggestions.offer_in` matches only a reply that STARTS with the offer line (after trimming and ignoring case and punctuation). The same words inside the text or a quoted mail get no "Not now" button | Builder review F1 |
| ST7 | The confirm card of a changed web call routine (`builder._routine_card`, an update whose trigger is `webhook`) has the line "It keeps its web address and secret." in `will`, before "Saving switches it off..." which stays last | Builder review F2 |
| ST8 | `toolLabels.js` (`slotText`): a record type or report name is shown only when it is letters, digits and spaces, at most 60 characters; the name goes into the template with a replacer function (a `$` pattern is never read) | Builder review F3 |
| ST9 | `jarvis_user_agent._validate_caps`: the per-owner count is a locking read (`owned_agents`) taken after the DocType row (`locked_site_agents`); the lock order DocType row, then agent rows (TL3), is kept | Builder review F4 |
| ST10 | `step_registry._check_link_defaults` reads the fixed Warehouse and Company defaults with one `get_all` per link type (`_link_rows`, system context; the owner's read permission is still checked per row) instead of one `get_value` per key | Builder review F5 |
| ST11 | Left as they were: the raw SQL in `telegram_buttons._lock` and `_count_refusal` (old code); `run_reply.report_lines` keeps `frappe.get_all` (the worker's own run, now commented); `replay_on_conflict` on the create path (not added) | Reviews F6 |

## Amendments: owner decisions (2026-12-08, branch w68/owner-decisions)

App: `agents/run_reply.py`, `agents/telegram_layouts.py`, `agents/telegram_groups.py`, `agents/runner.py`,
`agents/steps/flow.py`, `agents/outside_text.py`, `agents/step_registry.py`, `agents/self_routines.py` (two
sentences). No schema change, no tool-schema change, no migrate, no frontend. Tests:
`jarvis/tests/test_agents_owner_decisions.py`.

| # | Rule | Source |
|---|---|---|
| OD1 | A Telegram group sees a run's state in FIXED words plus counts, never report text, record names or values. `run_reply.group_line(state, status)`: "Done. 3 drafts made." / "Done. Nothing to change." / "Failed. Open it in Jarvis." / "Stopped. Open it in Jarvis." (counts follow when the run wrote or skipped something: "Skipped 2."). A run that waits for an answer shows "Waiting for the owner's OK. 3 changes." `telegram_layouts.group_result(title, line)` is the routine title in bold and that one line (it no longer takes the report body). The whole report still goes only to the asker's private chat, as before (Run again and Show more stay there) | telegram review F2, owner 12-08 |
| OD2 | A routine with `deliver_to_group` posts the routine title (the owner set it) and the counts line to the group, never the `notify.owner` text or a closing line. `runner._notify(..., group_text=)` is the only text the group gets (`run_reply.group_counts(state)`: "2 emails sent. Skipped 1."); with no counts the group gets the title alone. `telegram_groups.send_routine_message(routine, subject, counts)` takes counts, not report text. The owner's bell and own chat keep the full text. The "send to group" confirm says "title and counts (never its report)" | telegram review F2, owner 12-08 |
| OD3 | The text of a record a record event started the run for is OUTSIDE text when the record type takes text from outside people. `step_registry.RECORD_STARTS` = `document_event`, `state_reached`. An `erp.get` whose `name_from` is `context.docname` and whose `doctype` is outside (`step_registry.reads_record_text`) is outside text for `step_registry.outside_fed`, so every think step after it gets the outside-text sentence, and a write or email that follows it always asks first (card line "This came from Issue ISS-0001. Check that you asked for it.", the card's `from_outside` mark) unless the routine has `apps_by_itself`. The money cap still asks on top. The run's context holds only `doctype`, `docname` and `event` (the record text reaches a routine only through `erp.get`), so the rule is on that fetch; a fixed `name`, an `erp.get` fed by the owner's own `erp.list`, and other starts (manual, schedule) are unchanged. An `erp.get` by a name taken from outside text was already outside text (the walk follows `name_from`) | engine review F4, owner 12-08 |
| OD4 | ONE list of outside record types: `outside_text.OUTSIDE_DOCTYPES` = Issue, Lead, Opportunity, Communication, Contact, HD Ticket. `outside_text.is_outside_doctype(doctype)` also counts a type that is a mail target (`email_append_to`) and a type with a published Web Form (`Web Form.doc_type`, `published`). A type that does not exist is not outside; one whose meta cannot be read fails closed (outside). To cover another type add its name to the tuple (no settings screen) | engine review F4, owner 12-08 |
| OD5 | Never twice for a record start: `outside_text.content_keys` keys the started record per routine, as a web call's body is keyed: the hash of `{doctype, name, fetched text}` where the fetched text leaves out the fields every save changes (`RECORD_META`: modified, modified_by, creation, owner, idx, docstatus and the `_` columns) and white space is folded (SE7). A later save that leaves the text as it was makes no second draft ("This text was already handled by an earlier run"); changed text is a new key. Saved routines affected: only a routine that starts on a record event, fetches an outside type with `erp.get` by `context.docname` and then writes or mails. No shipped template does (all four are schedule routines, checked in `TestWhoIsAffected`); what existing sites hold is not known from code. Such a routine now asks first until its owner confirms `apps_by_itself` | engine review F4, owner 12-08 |

## Amendments: the routine page (2026-12-23, branch feat/routine-builder)

App: `agents/api_routine_editor.py`, `agents/routine_forms.py`, `agents/routine_store.py`, `agents/steps/__init__.py`,
`agents/steps/erp.py`, `agents/steps/code.py`, `agents/runner.py`; SPA page `/agents/:agent/routines/:routine`. No schema
change, no tool-schema change, no migrate. A frontend build is needed. Tests: `jarvis/tests/test_agents_routine_editor.py`.

| # | Rule | Source |
|---|---|---|
| RB1 | `api_routine_editor.create_routine(agent, title?)` makes an EMPTY routine (by hand, off). `routine_store.set_enabled` refuses to switch a routine with no steps on | owner 12-23 |
| RB2 | `save_routine_steps(name, seen, title, steps, ask_first)` saves all of them in one locked save (the lock order of `set_routine_start`). A change of the steps or `ask_first` saves it switched off; a new name alone does not. Refused while a run is in progress or when `modified` is not `seen` | owner 12-23 |
| RB3 | Steps the engine refuses are an ANSWER: `{saved: 0, problems: [{step, missing, text}]}`, nothing written. The step number comes from checking the first n steps in turn, never from the sentence | owner 12-23 |
| RB4 | `get_step_lists(name)` and `get_record_fields(name, doctype)` give the forms their choices: names and shapes only, for the caller's own routine. They are no gate: `check_steps` judges every save | owner 12-23 |
| RB5 | A run still reads at most `max_items` (50) records. `erp.list` at that cap asks for one more, so 50 records are whole and 51 are cut. The mark (`steps.CUT_KEY`) follows every later step that reads the output. `total_per`, `group_sum`, `ageing_buckets` and `join_rows` over a cut list stop the run (`too_much_data`). A smaller `limit` is the person's own choice and is no cut | owner 12-23 |
