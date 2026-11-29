<template>
	<ChatView>
		<template v-if="active" #agent-strip>
			<div class="flex shrink-0 items-center border-b">
				<AgentStrip
					class="min-w-0 flex-1 !border-b-0"
					:agents="roster.agents.value"
					:selected="agentThread.agentRow"
					:disabled="!roster.limits.value.can_create"
					:disabled-reason="roster.limitReason.value"
					@select="pick"
					@create="createOpen = true"
				/>
				<Button
					v-if="current"
					class="mx-3 shrink-0"
					variant="ghost"
					icon="sidebar"
					label="Agent panel"
					@click="togglePanel"
				/>
			</div>
			<AgentCreateDialog v-model="createOpen" @created="onCreated" />
			<Dialog
				v-if="current && shell.mobile"
				v-model="sheetOpen"
				:options="{ title: current.agent_name, size: '3xl' }"
			>
				<template #body-content>
					<div class="flex h-[70vh] flex-col overflow-hidden">
						<AgentPanel
							:agent="current"
							@updated="roster.upsert"
							@deleted="onDeleted"
							@restarted="onRestarted"
						/>
					</div>
				</template>
			</Dialog>
		</template>
		<template v-if="active && current && !shell.mobile && panelOpen" #agent-panel>
			<aside data-agent-panel class="flex h-full w-[380px] shrink-0 flex-col border-l">
				<AgentPanel
					:agent="current"
					@updated="roster.upsert"
					@deleted="onDeleted"
					@restarted="onRestarted"
				/>
			</aside>
		</template>
	</ChatView>
</template>

<script setup>
// Wraps ChatView for /c/:id and /. For an agent thread (the caller's one chat with an agent)
// it adds the Agents chrome around the chat: strip above, panel on the right (a Dialog on a
// narrow screen). ChatView keeps its own route handling; it only tells this frame which agent
// the loaded conversation belongs to, through lib/agentThread.
import { computed, defineAsyncComponent, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Button, Dialog, toast } from "frappe-ui";
import ChatView from "@/views/ChatView.vue";
import { startUserAgentChat } from "@/api/userAgents";
import { setChatPrefill } from "@/composables/chatPrefill";
import {
	agentThread,
	isAgentThreadOn,
	openAgentThread,
	refuseAgentStart,
} from "@/lib/agentThread";
import { errMessage } from "@/lib/errors";
import { useShellStore } from "@/stores/shell";
import { useAgentRoster } from "./useAgentRoster";

// The Agents chrome stays out of the main chunk: it loads the first time an agent thread opens.
const AgentStrip = defineAsyncComponent(() => import("./components/AgentStrip.vue"));
const AgentPanel = defineAsyncComponent(() => import("./components/AgentPanel.vue"));
const AgentCreateDialog = defineAsyncComponent(() => import("./components/AgentCreateDialog.vue"));

const route = useRoute();
const router = useRouter();
const shell = useShellStore();
const roster = useAgentRoster();

const createOpen = ref(false);
const panelOpen = ref(true);
const sheetOpen = ref(false);

// The agent state is keyed by conversation: another chat, or the root, never shows the chrome.
const active = computed(() => isAgentThreadOn(route.params.id));
// No row means the caller can no longer use the agent: no panel.
const current = computed(
	() => roster.agents.value.find((a) => a.name === agentThread.agentRow) || null
);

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

function togglePanel() {
	if (shell.mobile) sheetOpen.value = !sheetOpen.value;
	else panelOpen.value = !panelOpen.value;
}

// Another agent: its one thread. An agent that cannot start (it is off) is handled on
// /agents, which shows the refusal and the panel that holds its Enabled switch.
async function pick(row) {
	if (row === agentThread.agentRow) return;
	try {
		openAgentThread(router, await startUserAgentChat(row));
	} catch (e) {
		refuseAgentStart(row, errMessage(e)); // /agents shows it; no second start call
		router.push({ name: "AgentsList", query: { agent: row } });
	}
}

// A new agent is set up in the root chat: the builder tools are refused inside agent sessions.
function onCreated(agent) {
	roster.upsert(agent);
	setChatPrefill({ text: `Help me set up my agent ${agent.agent_name}.`, autoSend: true });
	router.push("/");
}

function onRestarted(res) {
	sheetOpen.value = false;
	openAgentThread(router, res, { replace: true });
}

// After a delete: the next agent's thread, or /agents when none is left.
async function onDeleted(name) {
	sheetOpen.value = false;
	await roster.remove(name);
	const next = roster.agents.value[0];
	if (!next) return router.replace("/agents");
	try {
		openAgentThread(router, await startUserAgentChat(next.name), { replace: true });
	} catch {
		router.replace("/agents");
	}
}
</script>
