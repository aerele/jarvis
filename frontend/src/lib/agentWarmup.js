// What the agent warm-up loader (components/AgentChatLoader.vue) shows: the agent's OWN parts
// as chips, paired when there are many, and the words that name only the kinds it has.
// Pure functions so a node test can load them.

// The kinds, in the order the sentence names them.
const KINDS = [
	{ kind: "stack", plural: "stacks" },
	{ kind: "connector", plural: "connectors" },
	{ kind: "routine", plural: "routines" },
	{ kind: "computer", plural: "computer" },
	{ kind: "memory", plural: "memory" },
];

const PAIR_ABOVE = 4; // more parts than this show two chips at once
const RUN_MS = 9400; // the Jarvis loader's timed run (4 steps of 2350 ms)

// [{kind, label}] from an agent DTO (api_agents.get_agent). A part the agent does not have, or that
// the caller may not see (stacks are the owner's), is skipped.
export function warmParts(agent) {
	const a = agent || {};
	const parts = [];
	for (const s of a.stacks || []) {
		if (s && s.enabled !== false && s.state !== "unavailable" && (s.stack_name || s.name))
			parts.push({ kind: "stack", label: `${s.stack_name || s.name} stack` });
	}
	for (const c of a.apps || []) {
		if (c && (c.label || c.key))
			parts.push({ kind: "connector", label: `${c.label || c.key} connector` });
	}
	if (a.computer) parts.push({ kind: "computer", label: "Private computer" });
	if (a.memory_enabled) parts.push({ kind: "memory", label: "Memory" });
	if (a.routines_count > 0) parts.push({ kind: "routine", label: "Routines" });
	return parts;
}

// The chips in groups: one at a time up to PAIR_ABOVE parts, two at once above that. Each chip
// carries its side (alternating left and right; a pair is left + right). `step` is the time one
// group takes, so the run stays about the Jarvis loader's length (the last group waits for ready).
export function warmPlan(parts) {
	const size = parts.length > PAIR_ABOVE ? 2 : 1;
	const groups = [];
	for (let i = 0; i < parts.length; i += size) {
		groups.push(
			parts.slice(i, i + size).map((p, j) => ({
				...p,
				index: i + j,
				side: size === 2 ? (j ? 1 : -1) : (i / size) % 2 ? 1 : -1,
			}))
		);
	}
	const timed = Math.max(groups.length - 1, 1);
	return { groups, step: Math.min(2350, Math.max(1500, Math.round(RUN_MS / timed))) };
}

// "stacks, connectors, routines and computer": only the kinds the agent has.
export function warmKinds(parts) {
	const have = new Set(parts.map((p) => p.kind));
	const words = KINDS.filter((k) => have.has(k.kind)).map((k) => k.plural);
	if (words.length < 2) return words.join("");
	return `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

export function warmCopy({ name, parts, job, slow, complete }) {
	const who = name || "your agent";
	if (complete)
		return {
			title: `${name || "Your agent"} is ready`,
			sub: job || "Ask it anything to get started.",
		};
	if (slow)
		return {
			title: `Still waking up ${who}`,
			sub: `You can type now. ${who} will answer as soon as it is ready.`,
		};
	const kinds = warmKinds(parts);
	return { title: `Waking up ${who}`, sub: kinds ? `Loading its ${kinds}` : "Getting it ready" };
}

// The stage lines under a new agent's loader. Each ticks when its real stage is over: the agent
// is saved (always, the chat only opens after that), the push job has picked it up (`pushed`),
// the runtime has it (`syncing` is over), and the warm-up is done (`done`). The first line not
// done is the active one.
export function warmStages({ pushed, syncing, done }) {
	const flags = [true, !!pushed || !syncing, !syncing, !!done];
	const labels = ["Saved", "Sent to your Jarvis", "Loading it", "Getting ready"];
	let active = true;
	return labels.map((label, i) => {
		const state = flags[i] ? "done" : active ? "active" : "todo";
		if (!flags[i]) active = false;
		return { label, state };
	});
}

const ICONS = {
	stack: '<path d="M12 3l9 5-9 5-9-5 9-5z"/><path d="M3 13l9 5 9-5"/>',
	connector:
		'<path d="M9 2v6M15 2v6"/><path d="M6 8h12v4a6 6 0 0 1-12 0z"/><path d="M12 18v4"/>',
	computer: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
	memory: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
	routine:
		'<path d="M17 2l4 4-4 4"/><path d="M3 11V9a3 3 0 0 1 3-3h15"/><path d="M7 22l-4-4 4-4"/><path d="M21 13v2a3 3 0 0 1-3 3H3"/>',
};
export const warmIcon = (kind) => ICONS[kind] || ICONS.stack;

// Chip and band share one shade of the agent's colour: darker at the bottom, always readable
// under white text.
export function warmShade(color, index, count) {
	const t = count > 1 ? 1 - index / (count - 1) : 0.5;
	return `color-mix(in srgb, ${color} ${Math.round(100 - t * 30)}%, black)`;
}

// The ready screen hands its big face to the greeting that replaces it: the loader leaves the
// face's box here as it goes, and AgentGreeting slides its own face in from it.
export const handoff = { rect: null, at: 0 };
const HANDOFF_MAX_MS = 300;
export function leaveHandoff(rect) {
	handoff.rect = rect;
	handoff.at = Date.now();
}
export function takeHandoff() {
	const r = handoff.rect && Date.now() - handoff.at < HANDOFF_MAX_MS ? handoff.rect : null;
	handoff.rect = null;
	return r;
}
