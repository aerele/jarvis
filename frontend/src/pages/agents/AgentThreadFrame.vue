<template>
	<ChatView :class="themed ? 'agent-themed' : null" :style="themeVars">
		<!-- The conversation is not known yet (a reload of /c/<id>): a neutral screen, never the
		     main chat's look. It goes as soon as the server says which chat this is. -->
		<template v-if="pending || pendingGate.visible.value" #agent-pending>
			<div
				data-agent-pending
				class="absolute inset-0 z-10 flex flex-col"
				style="background: var(--surface)"
			>
				<ThreadSkeleton offset />
			</div>
		</template>
		<!-- In the middle of the chat header (it shows no title for an agent): every agent as a small
		     face to switch, "+" for a new one. -->
		<template v-if="active" #agent-center>
			<AgentStrip
				v-if="roster.loaded.value"
				:agents="roster.agents.value"
				:selected="agentThread.agentRow"
				:unread="unreadRows"
				@select="pick"
				@create="createOpen = true"
			/>
			<!-- The agents are not read yet: the faces' room is held, so nothing jumps. -->
			<div v-else data-strip-hold class="h-8 w-40" />
		</template>
		<!-- The panel's one show/hide button, at the right end of the header. -->
		<template v-if="active" #agent-actions>
			<Tooltip v-if="current" :text="panelShown ? 'Hide agent panel' : 'Show agent panel'">
				<Button
					data-panel-toggle
					:variant="panelShown ? 'subtle' : 'ghost'"
					icon="sidebar"
					:label="panelShown ? 'Hide agent panel' : 'Show agent panel'"
					:aria-pressed="String(panelShown)"
					@click="togglePanel"
				/>
			</Tooltip>
		</template>
		<template v-if="active" #agent-strip>
			<!-- Pause all agents (admins) and the paused banner: a strip under the header. -->
			<AgentsPauseBar v-if="roster.loaded.value" />
			<AgentSetupDialog
				v-if="roster.loaded.value"
				v-model="createOpen"
				door="page"
				@created="onCreated"
			/>
			<Dialog
				v-if="current && shell.mobile"
				v-model="sheetOpen"
				:options="{ title: current.agent_name, size: '3xl' }"
			>
				<template #body-content>
					<div class="flex h-[70vh] flex-col overflow-hidden">
						<AgentPanel
							:agent="current"
							:refresh-key="activityKey"
							@updated="roster.upsert"
							@deleted="onDeleted"
							@restarted="onRestarted"
							@ask="onAsk"
						/>
					</div>
				</template>
			</Dialog>
		</template>
		<!-- A draft agent that has not practised yet: the practice page covers the chat. -->
		<template v-if="active && practiceLocked" #agent-practice>
			<AgentPractice
				:agent="current"
				:autofocus="fresh.name === current.name"
				@chat-open="onChatOpen"
			/>
		</template>
		<!-- A draft agent being tried: "Try asking" chips above the composer, and Right / Wrong under
		     each answer. Both hide themselves unless the owner's draft is on screen. -->
		<template v-if="active && current" #agent-try="{ send, messages, busy }">
			<AgentTryChips :agent="current" :messages="messages" :busy="busy" @send="send" />
		</template>
		<template v-if="active && current" #agent-answer="{ question, last }">
			<AgentAnswerVerdict
				:agent="current"
				:question="question"
				:last="last"
				@updated="roster.upsert"
			/>
		</template>
		<!-- The agent catches up after a settings change: a slim line above the composer. -->
		<template v-if="active && current && agentThread.sync" #agent-sync-note>
			<div
				data-sync-note
				class="flex items-center gap-2 px-5 pb-2 text-p-sm text-ink-gray-6"
			>
				<template v-if="agentThread.sync === 'syncing'">
					<JvSpinner />
					<span>Updating the agent</span>
				</template>
				<template v-else>
					<span>This agent is not ready yet.</span>
					<Button v-if="current.is_owner" label="Retry sync" @click="retrySync" />
				</template>
			</div>
		</template>
		<template
			v-if="active && !shell.mobile && panelOpen && (current || !roster.loaded.value)"
			#agent-panel
		>
			<aside data-agent-panel class="flex h-full w-[380px] shrink-0 flex-col border-l">
				<AgentPanel
					v-if="current"
					:agent="current"
					:refresh-key="activityKey"
					@updated="roster.upsert"
					@deleted="onDeleted"
					@restarted="onRestarted"
					@ask="onAsk"
				/>
			</aside>
		</template>
	</ChatView>
</template>

<script setup>
// Wraps ChatView for /c/:id and /. For an agent thread (the caller's one chat with an agent)
// it adds the Agents chrome around the chat: the agents' faces and the panel's show/hide button
// in the chat header, the panel on the right (a Dialog on a narrow screen). ChatView keeps its own route handling; it only tells this frame which agent
// the loaded conversation belongs to, through lib/agentThread.
import {
	computed,
	defineAsyncComponent,
	inject,
	onBeforeUnmount,
	onMounted,
	ref,
	watch,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import { Button, Dialog, Tooltip, toast } from "frappe-ui";
import ChatView from "@/views/ChatView.vue";
import { getAgent } from "@/api/agentsFramework";
import { retryUserAgentSync, startUserAgentChat } from "@/api/userAgents";
import JvSpinner from "@/components/JvSpinner.vue";
import ThreadSkeleton from "@/components/chat/ThreadSkeleton.vue";
import { useSkeletonGate } from "@/lib/skeletonGate";
import { fillAgentComposer } from "@/composables/agentComposer";
import {
	agentJobLine,
	agentThread,
	isAgentThreadOn,
	openAgentThread,
	pageState,
	refuseAgentStart,
	rememberThreadLook,
	seedFromThreadCache,
	settlePage,
} from "@/lib/agentThread";
import { agentThemeVars } from "@/lib/agentTheme";
import { useJarvisTheme } from "@/theme";
import { waitForAgentSync } from "@/lib/agentSync";
import { isAgentUnread, setOpenAgent } from "@/lib/agentUnread";
import { enterAgentsScreen, leaveAgentsScreen } from "@/lib/agentsScreen";
import { errMessage } from "@/lib/errors";
import { isNotReady } from "@/lib/agentStartLoop";
import { addedLine, fresh, needsPractice } from "@/lib/agentPractice";
import { useShellStore } from "@/stores/shell";
import { useAgentRefresh, useAgentRoster } from "./useAgentRoster";

// The Agents chrome stays out of the main chunk: it loads the first time an agent thread opens.
const AgentsPauseBar = defineAsyncComponent(() => import("./components/AgentsPauseBar.vue"));
const AgentStrip = defineAsyncComponent(() => import("./components/AgentStrip.vue"));
const AgentPanel = defineAsyncComponent(() => import("./components/AgentPanel.vue"));
const AgentTryChips = defineAsyncComponent(() => import("./components/AgentTryChips.vue"));
const AgentAnswerVerdict = defineAsyncComponent(() => import("./components/AgentAnswerVerdict.vue"));
const AgentPractice = defineAsyncComponent(() => import("./components/AgentPractice.vue"));
const AgentSetupDialog = defineAsyncComponent(() => import("./components/AgentSetupDialog.vue"));

const route = useRoute();
const router = useRouter();
const shell = useShellStore();
const roster = useAgentRoster();

const createOpen = ref(false);
const panelOpen = ref(true);
const sheetOpen = ref(false);

// A reload of /c/<id> knows nothing about the chat yet. A per-viewer hint from the last visit
// (lib/agentThread) fills the agent's frame at once; the server answer still decides and removes it.
if (route.name === "Conversation") seedFromThreadCache(route.params.id);
if (!route.params.id) settlePage();

// The agent state is keyed by conversation: another chat, or the root, never shows the chrome.
const active = computed(() => isAgentThreadOn(route.params.id));
// The first load of a /c/<id> whose kind is unknown: neutral until the server says (8 s at most).
const gaveUp = ref(false);
const pending = computed(
	() =>
		!pageState.settled &&
		!gaveUp.value &&
		route.name === "Conversation" &&
		!!route.params.id &&
		!active.value &&
		agentThread.resolved !== route.params.id
);
// The neutral skeleton starts at once and stays at least a moment, so it never blinks.
const pendingGate = useSkeletonGate(() => pending.value, { delay: 0, hold: true });
let giveUpTimer = null;
if (!pageState.settled) giveUpTimer = setTimeout(() => (gaveUp.value = true), 8000);
onBeforeUnmount(() => clearTimeout(giveUpTimer));
// No row means the caller can no longer use the agent: no panel.
const current = computed(
	() => roster.agents.value.find((a) => a.name === agentThread.agentRow) || null
);

// The agent's accent (never on a normal chat or an agent without a preset colour): CSS variables
// on the chat root plus a class that scopes the rules in the style block below. The accent
// variables of the open agent thread, or null (normal chat, no preset colour).
const { effectiveDark } = useJarvisTheme();
// The agent's look: the row once the roster is read, the hint from the last visit before that.
const themeAvatar = computed(() =>
	!active.value || !agentThread.agentRow ? null : current.value?.avatar || agentThread.avatar
);
const themeVars = computed(() =>
	themeAvatar.value ? agentThemeVars(themeAvatar.value.color, effectiveDark.value) : null
);
const themed = computed(() => !!themeVars.value);

// The panel is on screen: the side column on a wide screen, the sheet on a phone.
const panelShown = computed(() => (shell.mobile ? sheetOpen.value : panelOpen.value));
// Agents with a reply the person has not looked at yet: a dot on their face.
const unreadRows = computed(() =>
	roster.agents.value.filter((a) => isAgentUnread(a.name)).map((a) => a.name)
);

// A clean view: the app sidebar collapses while an agent thread is open and comes back as it
// was when the person leaves (lib/agentsScreen). A switch from one agent to the next lets go
// and asks again within a moment, so a sidebar the person opened by hand stays open.
let held = false;
watch(
	active,
	(on) => {
		// The wizard never survives a swap of the page around it: no frame reopens it.
		if (!on) createOpen.value = false;
		if (on && !held) enterAgentsScreen();
		else if (!on && held) leaveAgentsScreen();
		held = on;
	},
	{ immediate: true }
);

// The thread on screen is seen. A reply that came while it was open also counts as seen, so the
// list is read once more when the person leaves it, before its mark is cleared.
watch(
	() => (active.value ? agentThread.agentRow : ""),
	async (row, was) => {
		if (was) await roster.refresh();
		setOpenAgent(row);
	},
	{ immediate: true }
);
// The marks stay fresh while an agent thread is open: every 60 s and when the page regains focus.
useAgentRefresh(() => active.value && roster.refresh());
onBeforeUnmount(() => {
	if (held) leaveAgentsScreen({ immediate: true });
	held = false;
	if (active.value) roster.refresh().finally(() => setOpenAgent(""));
	else setOpenAgent("");
});

// A card settled in this chat (a routine saved from it, say) or a reply that ended: the panel
// reads its routines and runs again. The panel also does it on focus and every 30 s.
const socket = inject("$socket", null);
const activityKey = ref(0);
let activityTimer = null;
function onSocketEvent(ev) {
	if (!active.value || !ev) return;
	const conv = ev.conversation_id || ev.conversation;
	const mine = ev.kind === "run:end" && conv === agentThread.conversation;
	if (ev.kind !== "action:settled" && !mine) return;
	clearTimeout(activityTimer);
	activityTimer = setTimeout(() => activityKey.value++, 400);
}
onMounted(() => socket?.on("jarvis:event", onSocketEvent));
onBeforeUnmount(() => {
	socket?.off("jarvis:event", onSocketEvent);
	clearTimeout(activityTimer);
});

// After a settings change the agent syncs, and a message sent meanwhile is refused: the composer
// waits (ChatView reads agentThread.sync) until get_agent says Synced, for up to 2 minutes, then
// it opens again and offers Retry sync.
let syncRun = 0;
let syncing = "";
async function watchSync(row) {
	const run = ++syncRun;
	syncing = row;
	agentThread.sync = "syncing";
	const res = await waitForAgentSync(() => getAgent(row), {
		onAgent: roster.upsert,
		shouldStop: () => run !== syncRun || !active.value || agentThread.agentRow !== row,
	});
	if (run !== syncRun) return;
	syncing = "";
	agentThread.sync = res === "timeout" || res === "failed" ? "stuck" : "";
}
watch(
	() => [active.value, current.value?.name, current.value?.sync?.status],
	([on, name, status]) => {
		if (!on || !name) {
			syncRun++;
			syncing = "";
			agentThread.sync = "";
		} else if (status === "Pending") {
			if (syncing !== name) watchSync(name);
		} else if (status === "Synced" && agentThread.sync) {
			syncRun++;
			syncing = "";
			agentThread.sync = "";
		}
	},
	{ immediate: true }
);
onBeforeUnmount(() => {
	syncRun++;
	agentThread.sync = "";
});
async function retrySync() {
	try {
		roster.upsert(await retryUserAgentSync(current.value.name));
	} catch (e) {
		toast.error(errMessage(e));
		return;
	}
	if (current.value?.sync?.status === "Pending") watchSync(current.value.name);
}

let reloadedFor = "";
async function ensureRoster() {
	if (roster.loaded.value && (!agentThread.agentRow || current.value)) return;
	// One reload per agent row: an agent created or shared since the last read.
	if (roster.loaded.value && reloadedFor === agentThread.agentRow) return;
	reloadedFor = agentThread.agentRow;
	try {
		await roster.load();
	} catch (e) {
		toast.error(errMessage(e));
	}
}
watch(
	() => [active.value, agentThread.agentRow],
	([on]) => {
		if (on) ensureRoster();
	},
	{ immediate: true }
);

// The agent's own model decides the model: ChatView hides its per-chat picker.
watch(
	() => [active.value, current.value?.model_ref || ""],
	([on, ref_]) => {
		if (on) agentThread.modelRef = ref_;
	},
	{ immediate: true }
);

// What the greeting and the empty thread need to know about the agent.
watch(
	() => [
		active.value,
		current.value?.avatar?.shape,
		current.value?.avatar?.color,
		current.value?.instructions,
		roster.loaded.value,
	],
	([on]) => {
		if (!on) return;
		// Before the roster is read the hint stays; once it is read, the row decides.
		if (!current.value && !roster.loaded.value) return;
		agentThread.avatar = current.value?.avatar || null;
		agentThread.job = agentJobLine(current.value);
		if (current.value) rememberThreadLook(agentThread.conversation);
	},
	{ immediate: true }
);

function togglePanel() {
	if (shell.mobile) sheetOpen.value = !sheetOpen.value;
	else panelOpen.value = !panelOpen.value;
}

// Another agent: its one thread. An agent that cannot start (it is off) is handled on
// /agents, which shows the refusal and the panel that holds its Enabled switch.
async function pick(row) {
	if (row === agentThread.agentRow) return;
	// A locked draft opens on its practice card (the Agents page), not through a refused start.
	if (needsPractice(roster.agents.value.find((a) => a.name === row))) {
		router.push({ name: "AgentsList", query: { agent: row } });
		return;
	}
	try {
		openAgentThread(router, await startUserAgentChat(row));
	} catch (e) {
		refuseAgentStart(row, errMessage(e), isNotReady(e)); // /agents shows it; no second start call
		router.push({ name: "AgentsList", query: { agent: row } });
	}
}

// The setup made the agent (its row name): the roster is read again, then the Agents page
// selects it and shows its practice, as it does for a setup started there.
async function onCreated(name, made = {}) {
	if (made.added && made.routines) toast.success(addedLine(made.agent_name || "Your agent", made.routines));
	fresh.name = name;
	try {
		await roster.refresh();
	} catch {
		// the Agents page reads the list again
	}
	router.push({ name: "AgentsList", query: { agent: name } });
}

// A draft agent that must practise before its chat opens: the practice page covers the chat.
// The report saying "chat open" unlocks it at once; the agent is read again to keep the row true.
const practiceOpened = ref({});
const practiceLocked = computed(
	() => !!current.value && needsPractice(current.value) && !practiceOpened.value[current.value.name]
);
watch(
	() => active.value && practiceLocked.value,
	(on) => (agentThread.practice = !!on),
	{ immediate: true }
);
onBeforeUnmount(() => (agentThread.practice = false));
async function onChatOpen() {
	const name = current.value?.name;
	if (!name) return;
	practiceOpened.value = { ...practiceOpened.value, [name]: true };
	try {
		roster.upsert(await getAgent(name));
	} catch {
		// the page already unlocked; the next roster read catches up
	}
}

// A sentence from the panel goes into this thread's composer. It never sends.
function onAsk(text) {
	sheetOpen.value = false;
	fillAgentComposer(text);
}

function onRestarted(res) {
	sheetOpen.value = false;
	openAgentThread(router, res, { replace: true });
}

// After a delete: out of the deleted thread at once, to the next agent (or /agents when none is left).
async function onDeleted(name) {
	sheetOpen.value = false;
	// Leave the deleted thread at once; /agents opens the named agent's thread, or says none is left.
	const next = roster.agents.value.find((a) => a.name !== name);
	router.replace(next ? { name: "AgentsList", query: { agent: next.name } } : "/agents");
	await roster.remove(name);
}
</script>

<style>
/* Agent accent, scoped to the chat root of an agent that has a preset colour. ACCENT ONLY: the
   selected pill, a 2px line on the chat header, the user's own bubble, the send button. Never a
   background of the page or the colour of body text. --agent-accent is dark enough for a white
   label (lib/agentTheme.js: every preset keeps 4.5:1 or more). The soft tint is mixed with the
   theme's own surface, so the dark theme gets a dark tint. The rules need !important and the
   extra class: the chat sets these colours inline and in scoped rules of its own. */
.jv-root.agent-themed .jv-chat-header {
	border-top: 2px solid var(--agent-accent);
}
/* The composer: a 1px edge in the agent's colour and a slightly stronger ring on focus. The
   chat draws an always-on brand ring over the edge (a masked ::after), which would hide the
   colour: it is off here. The border and shadow are inline, so they need !important. */
.jv-root.agent-themed .jv-composer {
	border-color: var(--agent-accent) !important;
}
.jv-root.agent-themed .jv-composer::after {
	display: none;
}
.jv-root.agent-themed .jv-composer:focus-within {
	box-shadow: 0 0 0 3px color-mix(in srgb, var(--agent-accent) 28%, transparent) !important;
}
.jv-root.agent-themed [data-agent][aria-pressed="true"] {
	background: var(--agent-accent-soft) !important;
}
.jv-root.agent-themed .jv-ububble {
	background: var(--agent-accent-soft) !important;
}
.jv-root.agent-themed .jv-sendbtn.ready:not(:disabled),
.jv-root.agent-themed .jv-sendbtn.ready:hover:not(:disabled) {
	background: var(--agent-accent) !important;
	border-color: var(--agent-accent) !important;
}
.jv-root.agent-themed .jv-sendbtn.ready:hover:not(:disabled) {
	background: var(--agent-accent-hover) !important;
	border-color: var(--agent-accent-hover) !important;
}
.jv-root.agent-themed .jv-sendbtn.ready svg,
.jv-root.agent-themed .jv-sendbtn.ready:hover:not(:disabled) svg {
	stroke: var(--agent-on-accent) !important;
}
/* The rest of the Jarvis purple in the agent's chat comes from tokens, not from rules: the frame
   sets --brand-1, --brand-2, --brand-grad, --link and --focus-ring on this root (lib/agentTheme.js),
   so the spinner, the steps dot, the reply-quote bar, the context ring and every link follow. */
</style>
