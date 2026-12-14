// The practice run of a new draft agent (jarvis.agents.creation.api). Each call answers the
// practice report of one agent; see pages/agents/components/AgentPractice.vue for its shape.
import { call } from "frappe-ui";

const CR = "jarvis.agents.creation.api.";
const post = (fn, args) => call(CR + fn, args);

export const practiceStart = (agent) => post("practice_start", { agent });
export const practice = (agent) => post("practice", { agent });
// verdict: "right" | "wrong"
export const practiceMark = (agent, routine, verdict) =>
	post("practice_mark", { agent, routine, verdict });
export const practiceTurnOff = (agent, routine) => post("practice_turn_off", { agent, routine });
// -> {connector, label} to hand to the shared sign-in (components/settings/oauthSignin)
export const connectApp = (name, app) => post("connect_app", { name, app });
