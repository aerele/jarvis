// Agents framework API wrappers: one function per endpoint of
// docs/agents-framework-contract.md (modules jarvis.agents.api_agents, api_memory,
// api_routines, api_channels). Every endpoint answers {ok, data}; each wrapper
// unwraps `.data` like api/triggers.js. All argument naming lives in this file.
import { call } from "frappe-ui";

const AG = "jarvis.agents.api_agents.";
const ME = "jarvis.agents.api_memory.";
const RT = "jarvis.agents.api_routines.";
const CH = "jarvis.agents.api_channels.";

function unwrap(res) {
	return res && typeof res === "object" && res.data !== undefined ? res.data : res;
}
const post = (path, args) => call(path, args).then(unwrap);

// ── agents ────────────────────────────────────────────────────────────────────
export const listAgents = () => post(AG + "list_agents");
export const getAgent = (name) => post(AG + "get_agent", { name });
export const createAgent = ({ agent_name, avatar_shape, avatar_color }) =>
	post(AG + "create_agent", { agent_name, avatar_shape, avatar_color });
// fields: the card fields to change. Pinned keys only: agent_name, instructions,
// enabled, avatar_shape, avatar_color, model_ref, tools, connector_actions, skills,
// memory_enabled, telegram_enabled, telegram_bot_token. Only the keys passed change.
export const updateAgent = (name, fields = {}) => post(AG + "update_agent", { name, ...fields });
export const deleteAgent = (name) => post(AG + "delete_agent", { name });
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
// -> [{connector, connector_label, action, action_label}]
export const listConnectorActionsForPick = () => post(AG + "list_connector_actions_for_pick");
// -> [{name, title, description}]
export const listSkillsForPick = () => post(AG + "list_skills_for_pick");

// ── memory (the caller's own, per agent) ──────────────────────────────────────
// -> {agent, content, version, bytes, max_bytes}
export const getMyMemory = (agent) => post(ME + "get_my_memory", { agent });
export const setMyMemory = (agent, content, base_version) =>
	post(ME + "set_my_memory", { agent, content, base_version });
export const clearMyMemory = (agent) => post(ME + "clear_my_memory", { agent });

// ── routines and runs ─────────────────────────────────────────────────────────
export const listRoutines = (agent) => post(RT + "list_routines", { agent });
export const getRoutine = (name) => post(RT + "get_routine", { name });
export const copyRoutine = (name) => post(RT + "copy_routine", { name });
export const setRoutineEnabled = (name, enabled) =>
	post(RT + "set_routine_enabled", { name, enabled: enabled ? 1 : 0 });
export const deleteRoutine = (name) => post(RT + "delete_routine", { name });
export const runRoutineNow = (name) => post(RT + "run_routine_now", { name });
export const listRuns = (routine, limit = 20) => post(RT + "list_runs", { routine, limit });
export const listAgentRuns = (agent, limit = 50) => post(RT + "list_agent_runs", { agent, limit });
export const getRun = (name) => post(RT + "get_run", { name });
// -> the stopped run (queued, running or waiting runs only)
export const stopRun = (name) => post(RT + "stop_run", { name });
// -> the NEW run
export const retryRun = (name) => post(RT + "retry_run", { name });
export const listSteps = () => post(RT + "list_steps");

// ── Telegram link ─────────────────────────────────────────────────────────────
// -> {code, expires_at, bot_username}
export const startChannelLink = (agent) => post(CH + "start_channel_link", { agent });
export const unlinkChannel = (agent) => post(CH + "unlink_channel", { agent });
