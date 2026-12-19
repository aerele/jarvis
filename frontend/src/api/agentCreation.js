// The agent creation flow (jarvis.agents.creation.api). Every call works on one setup row, named
// by `name`. Each answers the setup view (see engine.view), except `create` and `templateQuestions`.
import { call } from "frappe-ui";

const CR = "jarvis.agents.creation.api.";
const post = (fn, args) => call(CR + fn, args);

export const start = (door) => post("start", { door });
// the person gives up an unfinished setup; the next start makes a fresh one
export const abandon = (name) => post("abandon", { name });
export const readYou = (name) => post("read_you", { name });
// ticks: [{work_part, included}], her ticks since the last list (kept, never removed)
export const proposeParts = (name, day_text, ticks) =>
	post("propose_parts", { name, day_text, ticks: ticks || [] });
// parts: [{work_part, included}]
export const setParts = (name, parts) => post("set_parts", { name, parts });
// transitions: [{key, agent_may, approver, condition}]
export const setFlow = (name, work_part, transitions) =>
	post("set_flow", { name, work_part, transitions });
export const match = (name) => post("match", { name });
export const chooseTemplate = (name, template) => post("choose_template", { name, template });
export const chooseAgent = (name, agent) => post("choose_agent", { name, agent });
// the typed day text, saved on its own (resume keeps it) -> setup view
export const saveDay = (name, day_text) => post("save_day", { name, day_text });
export const templateQuestions = (name) => call(CR + "template_questions", { name });
export const answer = (name, answers) => post("answer", { name, answers });
// plan: [{key, when, enabled}], the routines the agent will run
export const setPlan = (name, plan) => post("set_plan", { name, plan });
// -> the url that signs the person in to `app`
// -> {connector, label}: the row the shared sign-in helper (oauthSignin.signIn) signs in against
export const connectUrl = (name, app) => post("connect_app", { name, app });
export const runGate = (name) => post("run_gate", { name });
// -> {created, agent, agent_name, gate} or {created: false, gate, setup}
export const create = (name) => post("create", { name });
// the step the dialog is on now (resume opens there)
export const setStep = (name, step) => post("set_step", { name, step });
// "Approved by" picker: people she may name -> [{name, full_name}]
// work_part: her own part; the server narrows the list to people who hold a role for its steps
export const searchApprovers = (txt, work_part) =>
	call(CR + "search_approvers", { txt: txt || "", work_part: work_part || "" });
// change the rules of one of her own agents: opens a setup on Name and rules; save writes it to the agent
export const startEdit = (agent) => post("start_edit", { agent });
export const saveEdit = (name) => post("save_edit", { name });
