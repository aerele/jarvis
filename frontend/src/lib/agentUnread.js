// The unread mark of the Agents screen: a dot on an agent's pill in the strip, and one on the
// "Agents" item of the app sidebar, while an agent has replied in its thread and the person has
// not looked at it. Two sources, no schema:
//   1. the shell store's unreadConvs: the global notifier marks a conversation when a run ends
//      off-screen and ChatView clears it on open. This is the live signal.
//   2. list_agents' `last_reply_at` against a seen-at kept per agent in this browser. This
//      survives a reload. An agent with no seen-at yet counts as seen, so a new browser shows
//      no dots; a reply that comes after that first read does.
// Kept free of heavy imports: the sidebar (main chunk) reads it.
import { computed, reactive } from "vue";
import { useShellStore } from "@/stores/shell";

const SEEN_KEY = "jarvis-agent-seen";
const shell = useShellStore();

function readSeen() {
	try {
		const raw = JSON.parse(localStorage.getItem(SEEN_KEY) || "{}");
		return raw && typeof raw === "object" ? raw : {};
	} catch {
		return {};
	}
}

const state = reactive({
	rows: {}, // agent row name -> {thread, last_reply_at}
	seen: readSeen(), // agent row name -> last_reply_at the person has seen
	open: "", // the agent whose thread is on screen
});

function persist() {
	try {
		localStorage.setItem(SEEN_KEY, JSON.stringify(state.seen));
	} catch {
		// storage can be blocked: the dots then last until the next reload
	}
}

// From every list_agents answer. The first answer for an agent sets its baseline.
export function publishAgents(list) {
	const rows = {};
	let changed = false;
	for (const a of list || []) {
		rows[a.name] = { thread: a.thread || "", last_reply_at: a.last_reply_at || null };
		if (!(a.name in state.seen)) {
			state.seen[a.name] = a.last_reply_at || "";
			changed = true;
		}
	}
	state.rows = rows;
	if (state.open && rows[state.open]) markAgentSeen(state.open);
	else if (changed) persist();
}

// The person has the agent's thread in front of them (or just left it): everything it said is seen.
export function markAgentSeen(row) {
	const sig = state.rows[row];
	if (!sig) return;
	if (sig.thread) shell.clearUnread(sig.thread);
	const at = sig.last_reply_at || state.seen[row] || "";
	if (state.seen[row] !== at) {
		state.seen[row] = at;
		persist();
	}
}

// The Agents frame tells which agent's thread is on screen ("" when none).
export function setOpenAgent(row) {
	state.open = row || "";
	if (state.open) markAgentSeen(state.open);
}

export function isAgentUnread(row) {
	const sig = state.rows[row];
	if (!sig || row === state.open) return false;
	if (sig.thread && shell.unreadConvs.has(sig.thread)) return true;
	return !!sig.last_reply_at && sig.last_reply_at > (state.seen[row] || "");
}

// True while any agent has an unread reply: the sidebar's dot.
export const anyAgentUnread = computed(() => Object.keys(state.rows).some(isAgentUnread));

// The sidebar's one read, so its dot is right before the Agents screen is ever opened. It never
// throws: the dot is a convenience.
let started = false;
export async function loadAgentSignals() {
	if (started) return;
	started = true;
	try {
		const { listAgents } = await import("@/api/agentsFramework");
		publishAgents(await listAgents());
	} catch {
		started = false;
	}
}

// For specs: back to what storage holds, with nothing loaded.
export function resetAgentUnread() {
	state.rows = {};
	state.seen = readSeen();
	state.open = "";
	started = false;
}
