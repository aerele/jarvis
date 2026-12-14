// The agent creation flow (jarvis.agents.creation.api). Every call works on one setup row, named
// by `name`. Each answers the setup view (see engine.view), except `create` and `templateQuestions`.
import { call } from "frappe-ui";

const CR = "jarvis.agents.creation.api.";
const post = (fn, args) => call(CR + fn, args);

export const start = (door) => post("start", { door });
export const readYou = (name) => post("read_you", { name });
export const proposeParts = (name, day_text) => post("propose_parts", { name, day_text });
// parts: [{work_part, included}]
export const setParts = (name, parts) => post("set_parts", { name, parts });
// transitions: [{key, agent_may, approver, condition}]
export const setFlow = (name, work_part, transitions) =>
	post("set_flow", { name, work_part, transitions });
export const match = (name) => post("match", { name });
export const chooseTemplate = (name, template) => post("choose_template", { name, template });
export const templateQuestions = (name) => call(CR + "template_questions", { name });
export const answer = (name, answers) => post("answer", { name, answers });
export const dryRun = (name) => post("dry_run", { name });
export const markDryRun = (name, work_part, verdict) =>
	post("mark_dry_run", { name, work_part, verdict });
export const runGate = (name) => post("run_gate", { name });
// -> {created, agent, agent_name, gate} or {created: false, gate, setup}
export const create = (name) => post("create", { name });
