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
  step, label, params}], last_run: {name, status, finished_at} | null, next_run_at}`.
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
