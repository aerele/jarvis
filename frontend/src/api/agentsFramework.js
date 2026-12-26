// Agents framework API wrappers: one function per endpoint of
// docs/agents-framework-contract.md (modules jarvis.agents.api_agents, api_memory,
// api_routines, api_channels). Every endpoint answers {ok, data}; each wrapper
// unwraps `.data` like api/triggers.js. All argument naming lives in this file.
import { call } from "frappe-ui";

const AG = "jarvis.agents.api_agents.";
const ME = "jarvis.agents.api_memory.";
const RT = "jarvis.agents.api_routines.";
const CH = "jarvis.agents.api_channels.";
const CT = "jarvis.agents.api_controls.";
const RE = "jarvis.agents.api_routine_editor.";
const RS = "jarvis.agents.api_routine_suggest.";
const ST = "jarvis.agents.api_settings.";

function unwrap(res) {
	return res && typeof res === "object" && res.data !== undefined ? res.data : res;
}
const post = (path, args) => call(path, args).then(unwrap);

// ── agents ────────────────────────────────────────────────────────────────────
export const listAgents = () => post(AG + "list_agents");
export const getAgent = (name) => post(AG + "get_agent", { name });
export const listTeammates = (name) => post(AG + "list_teammates", { name });
// One level (Amendments 21): the answer carries ability_label, can_change and abilities (plain
// lines to show). ``ability`` is no longer sent.
export const createAgent = ({
	agent_name,
	avatar_shape,
	avatar_color,
	job = "",
	enabled = 1,
	computer,
}) =>
	post(AG + "create_agent", {
		agent_name,
		avatar_shape,
		avatar_color,
		job,
		enabled: enabled ? 1 : 0,
		// only sent when the wizard offered the switch
		...(computer === undefined ? {} : { computer: computer ? 1 : 0 }),
	});
// fields: the card fields to change. Pinned keys the screen sends: agent_name, instructions,
// enabled, avatar_shape, avatar_color, model_ref, thinking_level. Only the keys
// passed change.
export const updateAgent = (name, fields = {}) => post(AG + "update_agent", { name, ...fields });
export const deleteAgent = (name) => post(AG + "delete_agent", { name });
// BLD-1: a draft agent goes live (owner only) -> AgentDTO
export const goLive = (name) => post(AG + "go_live", { name });
// BLD-5: mark the answer to test question `index` (from 0) "right" / "wrong" ("" clears) -> AgentDTO
export const markTest = (name, index, verdict) => post(AG + "mark_test", { name, index, verdict });
// Mark the answer to `question` right / wrong while trying the agent in its chat; a question that is
// not a test question yet is added as one -> AgentDTO
export const markChatAnswer = (name, question, verdict) =>
	post(AG + "mark_chat_answer", { name, question, verdict });
// The answer to `question` was wrong: `correction` (what it should do instead) becomes a rule of
// this agent's own instructions, and the wrong mark is cleared -> AgentDTO
export const correctChatAnswer = (name, question, correction) =>
	post(AG + "correct_chat_answer", { name, question, correction });
// -> {feature_enabled, can_create, owned, max_per_owner}
export const getAgentLimits = () => post(AG + "get_agent_limits");
// -> [{type: "User" | "Role", principal, label}]
export const searchShareTargets = (txt, limit = 10) =>
	post(AG + "search_share_targets", { txt: txt || "", limit });
// access: [{type: "User" | "Role", principal}]
export const setAccess = (name, visibility, access) =>
	post(AG + "set_access", { name, visibility, access });
// -> [{ref, label, is_default}]
export const listModels = () => post(AG + "list_models");
// The apps the person has connected, for the Apps section of the panel.
// -> {apps: [{connector, label, connected}], catalogue_route}
export const listMyApps = () => post(AG + "list_my_apps");
// One app for the chat Connect card -> {app, label, connector, connected}
export const connectCard = (app) => post(AG + "connect_card", { app });
// Turn a connected app on for one agent (the Connect card in that agent's chat)
// -> {granted, agent}
export const addAgentApp = (name, app) => post(AG + "add_agent_app", { name, app });

// ── memory (the caller's own, per agent) ──────────────────────────────────────
// -> {agent, content, version, bytes, max_bytes}
export const getMyMemory = (agent) => post(ME + "get_my_memory", { agent });
export const setMyMemory = (agent, content, base_version) =>
	post(ME + "set_my_memory", { agent, content, base_version });
export const clearMyMemory = (agent) => post(ME + "clear_my_memory", { agent });

// ── the agent's own settings (owner only; routines read them as {{settings.key}}) ──
// -> [{key, label, type, default, value, choices?, doctype?, min?, max?}]
export const getAgentSettings = (agent) => post(ST + "get_agent_settings", { agent });
// values: {key: value}; an empty value puts the default back -> the settings again
export const setAgentSettings = (agent, values) =>
	post(ST + "set_agent_settings", { agent, values });

// ── routines and runs ─────────────────────────────────────────────────────────
export const listRoutines = (agent) => post(RT + "list_routines", { agent });
export const getRoutine = (name) => post(RT + "get_routine", { name });
export const copyRoutine = (name) => post(RT + "copy_routine", { name });
export const setRoutineEnabled = (name, enabled) =>
	post(RT + "set_routine_enabled", { name, enabled: enabled ? 1 : 0 });
// Owner only; "Acts on its own" off (off is always safe, on stays the card's answer) -> the routine
export const setRoutineAppsByItselfOff = (name) =>
	post(RT + "set_routine_apps_by_itself_off", { name });
export const deleteRoutine = (name) => post(RT + "delete_routine", { name });
export const runRoutineNow = (name) => post(RT + "run_routine_now", { name });
export const tryRoutine = (name) => post(RT + "try_routine", { name });
// Owner only; verdict "right" | "wrong" for her try run -> the routine (its `try` key is fresh)
export const markTry = (name, run, verdict) => post(RT + "mark_try", { name, run, verdict });
export const getTryDetail = (name, run) => post(RT + "get_try_detail", { name, run });
export const listRuns = (routine, limit = 20) => post(RT + "list_runs", { routine, limit });
export const listAgentRuns = (agent, limit = 50) => post(RT + "list_agent_runs", { agent, limit });
export const getRun = (name) => post(RT + "get_run", { name });
// -> the stopped run (queued, running or waiting runs only)
export const stopRun = (name) => post(RT + "stop_run", { name });
// The person submits drafts their run made (STEP-3). items: [{doctype, name, modified}] as the run
// showed them. -> {results: [{doctype, name, ok, message}], submitted, run: RunDTO}
export const submitRunDrafts = (run, items) => post(RT + "submit_run_drafts", { run, items });
// -> the NEW run
export const retryRun = (name) => post(RT + "retry_run", { name });
// How a routine starts (owner only). -> StartDTO {name, kind, enabled, when, busy, schedule,
// record_event, state, app_event, webhook}; the secret is never in it.
export const getRoutineStart = (name) => post(RT + "get_routine_start", { name });
export const setRoutineStart = (name, kind, settings = {}) =>
	post(RT + "set_routine_start", { name, kind, settings });
// The simple start controls (SC1, SC7): the fields a condition may use on a record type, and the
// connected apps with what each can watch.
export const getStartFields = (name, doctype) => post(RT + "get_start_fields", { name, doctype });
export const getStartApps = (name) => post(RT + "get_start_apps", { name });
// One real read of the app a saved routine watches (SC19) -> {watch: {ok, code, count, text} | null}.
// The save itself reads no app, so the screen asks right after it.
export const checkRoutineWatch = (name) => post(RT + "check_routine_watch", { name });
// -> {url, header, secret}: the secret is in this answer only
export const makeRoutineSecret = (name) => post(RT + "make_routine_secret", { name });
export const listSteps = () => post(RT + "list_steps");

// The routine page (steps by hand). EditorDTO: {routine: RoutineDTO, seen, busy}
export const createRoutine = (agent, title) => post(RE + "create_routine", { agent, title });
export const getRoutineEditor = (name) => post(RE + "get_routine_editor", { name });
// -> EditorDTO + {saved, problems: [{step, missing, text}]}: refused steps are an answer
export const saveRoutineSteps = (name, { seen, title, steps, ask_first, ask_on_telegram }) =>
	post(RE + "save_routine_steps", {
		name,
		seen,
		title,
		steps: JSON.stringify(steps),
		ask_first: ask_first ? 1 : 0,
		ask_on_telegram: ask_on_telegram ? 1 : 0,
	});
// -> {steps, calculations, agents, apps, max_steps}
export const getStepLists = (name) => post(RE + "get_step_lists", { name });
// -> {doctype, label, submittable, read, write, conditions}. `name` is the routine's name, or
// {proposal} for a routine the agent proposed that is not made yet.
export const getRecordFields = (name, doctype) =>
	name && name.proposal
		? post(RE + "get_proposal_record_fields", { proposal: name.proposal, doctype })
		: post(RE + "get_record_fields", { name, doctype });
// The "Run a report" form; `name` as in getRecordFields.
const pageOf = (name) => (name && name.proposal ? { proposal: name.proposal } : { name });
// -> [{name, about}]
export const searchReports = (name, query) =>
	post(RE + "search_reports", { ...pageOf(name), query });
// -> {report, slow, total, filters: [{fieldname, label, kind, reqd, start, options?, default, link_doctype?, type_from?}]}
export const getReportSettings = (name, report) =>
	post(RE + "get_report_settings", { ...pageOf(name), report });
// Runs the report once. -> {columns: [{fieldname, label, kind}], problem}
export const getReportColumns = (name, report, filters) =>
	post(RE + "get_report_columns", {
		...pageOf(name),
		report,
		filters: JSON.stringify(filters || {}),
	});
// A new routine the agent proposed in chat, not made yet.
// -> {editor: EditorDTO, lists, start: StartDTO, saved_as}; saved_as names the routine once saved
export const getRoutineProposal = (proposal) => post(RE + "get_routine_proposal", { proposal });
// Makes it, switched off. -> as saveRoutineSteps, plus start (StartDTO)
export const saveRoutineProposal = (proposal, { title, steps, ask_first, ask_on_telegram }) =>
	post(RE + "save_routine_proposal", {
		proposal,
		title,
		steps: JSON.stringify(steps),
		ask_first: ask_first ? 1 : 0,
		ask_on_telegram: ask_on_telegram ? 1 : 0,
	});

// ── Telegram link ─────────────────────────────────────────────────────────────
// -> {code, expires_at, bot_username}
export const startChannelLink = (agent) => post(CH + "start_channel_link", { agent });
export const unlinkChannel = (agent) => post(CH + "unlink_channel", { agent });
export const removeChannelGroup = (agent, group) =>
	post(CH + "remove_channel_group", { agent, group });

// ── computer (the person's own, per agent; jarvis.agents.api_computer) ───────
const CP = "jarvis.agents.api_computer.";
// -> {available, enabled, state: "off" | "closed" | "ready", control: "agent" | "person", url, title,
//     can_watch, logins_available}
export const getComputer = (name) => post(CP + "get_computer", { name });
// -> {view_url, expires_at, control: "person"} (an interactive link)
export const takeControl = (name) => post(CP + "take_control", { name });
// -> {view_url, expires_at, control} (a view-only link; does not change who is in control)
export const watchComputer = (name) => post(CP + "watch", { name });
// -> {image: "data:image/png;base64,...", at}; refused with a plain sentence when closed
export const getPreview = (name) => post(CP + "get_preview", { name });
// -> the getComputer shape
export const handBack = (name) => post(CP + "hand_back", { name });
export const closeComputer = (name) => post(CP + "close_computer", { name });
// -> [{at, kind, target, ok}] the person's own recent computer actions, newest first
export const listComputerActivity = (name, limit = 20) =>
	post(CP + "list_computer_activity", { name, limit });
// -> {files: [{name, path, size, saved_at, file_url}], count, bytes} the person's own kept work folder
export const listSavedFiles = (name) => post(CP + "list_saved_files", { name });
// -> the listSavedFiles shape after the delete
export const deleteSavedFile = (name, file) => post(CP + "delete_saved_file", { name, file });

// ── saved logins (the person's own; never read back with the password) ───────
// -> [{name, host, username, label, last_used, created}]
// With an agent name each row also has {allowed, no_ask} for that agent.
export const listSiteLogins = (name) => post(CP + "list_site_logins", name ? { name } : {});
// The password goes ONLY here. card = the id of the sign-in card it answers (optional).
// card = the token of the waiting sign-in card (it has no id of its own); conversation = its chat.
// -> {name, host, username, label, last_used, created, continued}; continued: the agent's turn goes on.
export const saveSiteLogin = ({
	host,
	username,
	password,
	label = "",
	card = "",
	conversation = "",
	agent = "",
}) =>
	post(CP + "save_site_login", {
		host,
		username,
		password,
		label,
		card,
		...(card && conversation ? { conversation } : {}),
		...(agent ? { agent } : {}),
	});
// The agent `name` may use the caller's saved login `login` (it still asks before each sign-in).
export const allowSiteLogin = (name, login) => post(CP + "allow_site_login", { name, login });
// The agent `name` asks again before each sign-in with `login` (undoes "Do not ask again").
export const askBeforeSignIn = (name, login) => post(CP + "ask_before_sign_in", { name, login });
// The person's yes on a "Sign in to <host> as <user>?" card. remember = do not ask again.
export const confirmSiteLogin = ({ card, conversation = "", remember = false }) =>
	post(CP + "confirm_site_login", {
		card,
		...(conversation ? { conversation } : {}),
		remember: remember ? 1 : 0,
	});
// The person signed in by hand: closes their sign-in card. `call`, not `post`: the caller reads
// the whole discard reply (ok, reason_code) with dismissReplyOutcome.
export const signedInByHand = ({ card, conversation = "" }) =>
	call(CP + "signed_in_by_hand", { card, ...(conversation ? { conversation } : {}) });
// The person's yes on an "Approve payment" card: the sealed pay click is made once.
export const confirmPay = ({ card, conversation = "" }) =>
	post(CP + "confirm_pay", { card, ...(conversation ? { conversation } : {}) });
// w71: the person's own name for a NEW agent on their waiting builder card. -> {card, name}
export const renameAgentCard = ({ token, name }) =>
	post(AG + "rename_agent_card", { token, name });
export const deleteSiteLogin = (name) => post(CP + "delete_site_login", { name });

// ── owner controls ────────────────────────────────────────────────────────────
// BASE-7: the site's "Pause all agents" switch. -> {paused, paused_by, paused_by_name, paused_at, can_change}
export const getAgentsPause = () => post(CT + "get_agents_pause");
// Same, plus {changed, runs_stopped}. System Managers only.
export const setAgentsPause = (paused, reason = "") =>
	post(CT + "set_agents_pause", { paused: paused ? 1 : 0, ...(reason ? { reason } : {}) });
// BASE-8: the changes an agent made. -> {rows, has_more, scope: "all" | "mine"}
export const listAgentActivity = (agent, start = 0, page_length = 20) =>
	post(CT + "list_agent_activity", { agent, start, page_length });

// ── stacks an agent uses (M-126). Each answers the agent's [StackPin] ─────────
const SK = "jarvis.agents.stacks.api.";
export const listStacks = () => post(SK + "list_stacks");
// -> the owner's working copy, or a shared stack's newest published version:
// {skills: [{name, description, body}], playbooks: [{title, summary, ...}], principles, needs: {apps}, ...}
export const getStack = (name) => post(SK + "get_stack", { name });
export const listAgentStacks = (agent) => post(SK + "list_agent_stacks", { agent });
export const addAgentStack = (agent, stack, version) =>
	post(SK + "add_agent_stack", version ? { agent, stack, version } : { agent, stack });
// version: "latest" or "1.2.0"; enabled: 0 or 1. Send only what changes.
export const changeAgentStack = (agent, stack, { version, enabled } = {}) =>
	post(SK + "change_agent_stack", {
		agent,
		stack,
		...(version ? { version } : {}),
		...(enabled === undefined ? {} : { enabled }),
	});
export const removeAgentStack = (agent, stack) =>
	post(SK + "remove_agent_stack", { agent, stack });

// ── site templates (S4; jarvis.agents.site_templates.api). The Templates list and its dialogs ──
const TP = "jarvis.agents.site_templates.api.";
// -> [TemplateCard], the person's own first, then the ones shared with them
export const listTemplates = () => post(TP + "list_templates");
// -> TemplateView: the card + {agent, skills, routines, questions, stripped, residual}; the
// owner also gets {source_agent, access: [{principal_type, principal}], findings}
export const getTemplate = (name) => post(TP + "get_template", { name });
// access: [{type: "User" | "Role", principal}] (the share dialog's shape); the template
// endpoint names the key principal_type. -> TemplateView
export const setTemplateAccess = (name, visibility, access) =>
	post(TP + "set_template_access", {
		name,
		visibility,
		access: (access || []).map(({ type, principal }) => ({
			principal_type: type,
			principal,
		})),
	});
// -> {name}. Owner only; agents made from it stay.
export const deleteTemplate = (name) => post(TP + "delete_template", { name });
// -> TemplateView. Owner only; the snapshot and the version stay.
export const renameTemplate = (name, template_name) =>
	post(TP + "rename_template", { name, template_name });
// -> the portable form {format, template_id, template_name, summary, version, framework_version,
// checksum, snapshot}. A System Manager who can read it.
export const exportTemplate = (name) => post(TP + "export_template", { name });
// -> {name}. A Jarvis admin takes any template down.
export const removeTemplate = (name) => post(TP + "remove_template", { name });
// The Runs view of the agent panel. One row per run (caller's own): {name, routine, title, kind
// "practice" | "live", status done|failed|running|waiting|stopped, started_at, duration_s, outcome}
export const listRunView = (agent, limit = 50) =>
	post("jarvis.agents.api_run_view.list_run_view", { agent, limit });
// One run: the row plus headline, steps [{state ok|warn|wrong|running, label}], records [{doctype,
// name, title, amount, status, url}], and for a failed run reason, made_nothing, fix {kind, app_connect}
export const getRunView = (name) => post("jarvis.agents.api_run_view.get_run_view", { name });

// ── routine suggestions (first chat of a new agent) ───────────────────────────
export const getRoutineSuggestions = (agent) => post(RS + "get_routine_suggestions", { agent });
export const startRoutineSuggestion = (agent, index, title) =>
	post(RS + "start_routine_suggestion", { agent, index, title });
export const describeOwnRoutine = (agent) => post(RS + "describe_own_routine", { agent });
export const dismissRoutineSuggestions = (agent) =>
	post(RS + "dismiss_routine_suggestions", { agent });
// The offer after the same kind of ask 3 times in 2 weeks: {offer}; start gives {message}.
export const getRepeatOffer = (agent) => post(RS + "get_repeat_offer", { agent });
export const startRepeatOffer = (agent) => post(RS + "start_repeat_offer", { agent });
export const declineRepeatOffer = (agent) => post(RS + "decline_repeat_offer", { agent });
