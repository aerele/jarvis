// Which agent the open conversation belongs to. ChatView writes it where it loads a
// conversation; the Agents frame (pages/agents/AgentThreadFrame.vue) and the sidebar read
// it. It is keyed by conversation id, so a stale value never shows agent chrome on another
// chat: every reader asks isAgentThreadOn(<the id on screen>).
// Kept free of heavy imports: it ships in the main chunk with ChatView.
import { reactive } from "vue";

const LAST_CONV_KEY = "jarvis-last-conv";
const LAST_AGENT_KEY = "jarvis-last-agent";

export const agentThread = reactive({
	conversation: "", // the conversation this was read for
	agentThread: false, // it is the caller's one thread with an agent
	agentRow: "", // Jarvis User Agent row name, "" when the caller can no longer use the agent
	agentId: "",
	agentName: "",
	modelRef: "", // the agent's own model, set by the Agents frame once it has the agent row
	thinkingLevel: "", // the agent's own effort, set with modelRef
	avatar: null, // {shape, color} of the agent, set by the Agents frame (greeting, theme)
	job: "", // the first sentence of the agent's brief, set by the Agents frame (greeting)
	parts: [], // the agent's own parts [{kind, label}] for the warm-up loader (lib/agentWarmup.js)
	sync: "", // "" | "syncing" | "stuck": the agent is catching up after a settings change
	resolved: "", // the conversation the server has said "agent thread or not" for
});

// The first answer of the page load: until then a /c/<id> route does not know what it is, and the
// Agents frame shows a neutral loading state instead of the main chat.
export const pageState = reactive({ settled: false });
export const settlePage = () => {
	pageState.settled = true;
};

export function clearAgentThread() {
	Object.assign(agentThread, {
		conversation: "",
		agentThread: false,
		agentRow: "",
		agentId: "",
		agentName: "",
		modelRef: "",
		thinkingLevel: "",
		avatar: null,
		job: "",
		parts: [],
		sync: "",
		resolved: "",
	});
}

// The first sentence of a brief, at most 140 characters, for the empty-thread greeting.
export function briefJob(text, max = 140) {
	const flat = String(text || "")
		.replace(/\s+/g, " ")
		.trim();
	if (!flat) return "";
	const first = flat.match(/^.*?[.!?](?=\s|$)/);
	const sentence = first ? first[0] : flat;
	return sentence.length > max ? sentence.slice(0, max - 1).trimEnd() + "\u2026" : sentence;
}

// The greeting's job line: the person's own job text. The create wizard keeps it after "Your job,
// in the words of the person who made you:" in the brief. For any other brief, the first sentence
// that is not "You are ..." and not the stock line every brief starts with. "" when nothing is left.
const JOB_MARK = /Your job, in the words of the person who made you:\s*/i;
const STOCK = /^(Help the person who uses you with their work in Jarvis|Use only your tools)\.?$/i;
// A brief written under "## Job" headings: the job's own first line, in plain words (no "#", bullet
// or emphasis marks), so the greeting never shows markdown.
const JOB_HEAD = /^#{1,3}\s*job\s*:?\s*$/im;
const plain = (line) =>
	line
		.replace(/^\s*(?:#{1,6}\s*|[-*]\s+)/, "")
		.replace(/[*_`]/g, "")
		.trim();
function headedJob(text) {
	const m = text.match(JOB_HEAD);
	if (!m) return "";
	const body = text.slice(m.index + m[0].length).split(/^#{1,3}\s/m)[0];
	const line = body.split("\n").map(plain).find(Boolean) || "";
	return line.replace(/[:;,]$/, ".");
}
export function agentJobLine(agent, max = 140) {
	if (typeof agent?.job === "string" && agent.job.trim()) return briefJob(plain(agent.job), max);
	const text = String(agent?.instructions || "");
	const headed = headedJob(text);
	if (headed) return briefJob(headed, max);
	const mark = text.match(JOB_MARK);
	if (mark) {
		const after = text.slice(mark.index + mark[0].length).split(/\n\s*\nRules:/i)[0];
		return briefJob(after, max);
	}
	const sentences =
		text
			.replace(/\s+/g, " ")
			.trim()
			.match(/[^.!?]+[.!?]?(?=\s|$)/g) || [];
	const own = sentences
		.map((s) => s.trim())
		.filter((s) => s && !/^You are /i.test(s) && !STOCK.test(s));
	return own.length ? briefJob(own[0], max) : "";
}

export const isAgentThreadOn = (id) =>
	!!id && agentThread.agentThread && agentThread.conversation === id;

// The root chat ("/", route name "Chat") must never sit on an agent thread.
export const isRootAgentThread = (routeName, id) => routeName === "Chat" && isAgentThreadOn(id);

export function lastAgent() {
	try {
		return localStorage.getItem(LAST_AGENT_KEY) || "";
	} catch {
		return "";
	}
}

export function rememberAgent(row) {
	if (!row) return;
	try {
		localStorage.setItem(LAST_AGENT_KEY, row);
	} catch {
		// storage can be blocked
	}
}

// A per-viewer hint, never the truth: conversation id -> the agent it belongs to and how it looks,
// so a hard reload paints the agent's frame at once. The server answer replaces or removes it.
const THREAD_CACHE_KEY = "jarvis-agent-threads";
const THREAD_CACHE_MAX = 20;
function readThreadCache() {
	try {
		const raw = JSON.parse(localStorage.getItem(THREAD_CACHE_KEY) || "{}");
		return raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
	} catch {
		return {};
	}
}
function writeThreadCache(map) {
	try {
		const keys = Object.keys(map);
		for (const k of keys.slice(0, Math.max(0, keys.length - THREAD_CACHE_MAX))) delete map[k];
		localStorage.setItem(THREAD_CACHE_KEY, JSON.stringify(map));
	} catch {
		// storage can be blocked
	}
}
export function rememberThreadLook(id) {
	if (!id) return;
	const map = readThreadCache();
	const old = map[id] || {};
	const same = old.row === agentThread.agentRow;
	const entry = {
		row: agentThread.agentRow,
		agentId: agentThread.agentId,
		name: agentThread.agentName,
		avatar: agentThread.avatar || (same ? old.avatar : null) || null,
		job: agentThread.job || (same ? old.job : "") || "",
	};
	delete map[id];
	map[id] = entry;
	writeThreadCache(map);
}
// The agent's name for a chat this browser has opened as an agent thread, else "". The notifier
// uses it so a reply from an agent is announced under that agent's name.
export function agentNameOfThread(id) {
	if (!id) return "";
	if (isAgentThreadOn(id)) return agentThread.agentName || "";
	return readThreadCache()[id]?.name || "";
}
export function forgetThreadLook(id) {
	const map = readThreadCache();
	if (!(id in map)) return;
	delete map[id];
	writeThreadCache(map);
}
// Fill the agent state for a conversation the server has not answered for yet. Returns true when
// a hint was used. Only the agent's row, name, avatar and job: the server still decides.
export function seedFromThreadCache(id) {
	if (!id || isAgentThreadOn(id) || agentThread.resolved === id) return false;
	const e = readThreadCache()[id];
	if (!e || !e.row) return false;
	const avatar = e.avatar && typeof e.avatar === "object" ? e.avatar : null;
	Object.assign(agentThread, {
		conversation: id,
		agentThread: true,
		agentRow: String(e.row),
		agentId: String(e.agentId || ""),
		agentName: String(e.name || ""),
		avatar,
		job: String(e.job || ""),
	});
	return true;
}

// From get_conversation's `conversation`: the server is the authority.
export function syncAgentThread(id, conv) {
	if (!conv?.agent_thread) {
		clearAgentThread();
		forgetThreadLook(id);
		agentThread.resolved = id;
		settlePage();
		return;
	}
	Object.assign(agentThread, {
		conversation: id,
		agentThread: true,
		agentRow: conv.user_agent_row || "",
		agentId: conv.user_agent || "",
		// An agent the caller lost has no name for them: the thread's own title is the name.
		agentName: conv.user_agent_name || (conv.user_agent_row ? "" : conv.title || ""),
	});
	agentThread.resolved = id;
	settlePage();
	if (agentThread.agentRow) rememberThreadLook(id);
	rememberAgent(agentThread.agentRow);
	// An agent thread is never the root chat's "last conversation".
	try {
		if (localStorage.getItem(LAST_CONV_KEY) === id) localStorage.removeItem(LAST_CONV_KEY);
	} catch {
		// storage can be blocked
	}
}

// From a start / reset answer, before the route changes, so the chrome does not blink.
export function seedAgentThread(res) {
	// Another agent: nothing of the last one's look stays until the new one's row arrives.
	if ((res.agent || "") !== agentThread.agentRow)
		Object.assign(agentThread, { avatar: null, job: "" });
	Object.assign(agentThread, {
		resolved: res.conversation,
		conversation: res.conversation,
		agentThread: true,
		agentRow: res.agent || "",
		agentId: res.agent_id || "",
		agentName: res.agent_name || "",
	});
	rememberAgent(agentThread.agentRow);
}

// Reasons of a refused send that mean the person cannot use this agent any more. Every other
// refusal (switched off, still syncing, budget used, busy) is a notice: the panel stays.
// "agent_unavailable" is the old catch-all and still locks, as before.
const LOCKING_REASONS = ["agent_deleted", "agent_unshared", "agent_unavailable"];
export function refusalLocksThread(reason) {
	return LOCKING_REASONS.includes(reason);
}

// A refused send said the agent is gone: the panel goes, the thread stays readable.
export function markAgentUnavailable() {
	agentThread.agentRow = "";
}

// An agent that refused to start (off, not synced yet) from the strip: /agents shows the
// refusal without asking the server a second time.
let refusedStart = null;
export function refuseAgentStart(row, message, notReady = false) {
	refusedStart = { row, message, notReady };
}
export function takeRefusedStart(row) {
	const r = refusedStart && refusedStart.row === row ? refusedStart : null;
	refusedStart = null;
	return r;
}

// Seed, then route to the one thread. {replace: true} for a redirect, push for a click.
export function openAgentThread(router, res, { replace = false } = {}) {
	if (!res?.conversation) return;
	seedAgentThread(res);
	const to = "/c/" + res.conversation;
	if (replace) router.replace(to);
	else router.push(to);
}
