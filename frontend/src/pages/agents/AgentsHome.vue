<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs :items="[{ label: 'Agents', route: { name: 'AgentsList' } }]" />
			</template>
			<template #right-header>
				<Button
					label="Marketplace"
					iconLeft="shopping-bag"
					@click="router.push({ name: 'AgentsMarketplace' })"
				/>
			</template>
		</LayoutHeader>

		<div v-if="loading" class="flex flex-1 flex-col items-center justify-center gap-2">
			<JvSpinner />
			<span class="text-sm text-ink-gray-5">Loading your agents…</span>
		</div>
		<div v-else-if="error" class="flex flex-col items-center gap-3 py-16">
			<span class="text-sm text-ink-red-4">{{ error }}</span>
			<Button label="Try again" @click="resolve" />
		</div>
		<div
			v-else-if="!limits.feature_enabled"
			class="flex flex-1 flex-col items-center justify-center gap-1 text-center"
		>
			<FeatherIcon name="cpu" class="size-7.5 text-ink-gray-5" />
			<span class="mt-2 text-lg font-medium text-ink-gray-8">No agents yet</span>
			<span class="text-p-base text-ink-gray-6"
				>Agents are not turned on for your workspace.</span
			>
		</div>
		<div
			v-else-if="!agents.length"
			class="flex flex-1 flex-col items-center justify-center gap-1 text-center"
		>
			<FeatherIcon name="cpu" class="size-7.5 text-ink-gray-5" />
			<span class="mt-2 text-lg font-medium text-ink-gray-8">No agents yet</span>
			<span class="text-p-base text-ink-gray-6">
				Create an agent and tell it what to do.
			</span>
			<Tooltip :text="limitReason" :disabled="limits.can_create">
				<Button
					class="mt-3"
					variant="solid"
					label="New agent"
					:disabled="!limits.can_create"
					@click="createOpen = true"
				/>
			</Tooltip>
		</div>
		<!-- The agent could not open its chat (it is off, or not synced yet): say why and keep the
		     panel, which holds the Enabled switch. -->
		<div v-else-if="current" class="flex min-h-0 flex-1 flex-col">
			<AgentStrip
				:agents="agents"
				:selected="current.name"
				:unread="unreadRows"
				:disabled="!limits.can_create"
				:disabled-reason="limitReason"
				@select="open"
				@create="createOpen = true"
			/>
			<div
				class="flex shrink-0 items-center gap-3 border-b px-5 py-3 text-p-base text-ink-gray-7"
			>
				<template v-if="preparing">
					<JvSpinner />
					<span>Getting the agent ready</span>
				</template>
				<template v-else>
					<span class="min-w-0 flex-1">{{ startError }}</span>
					<Button v-if="current.enabled" label="Retry" @click="getReady(current.name)" />
				</template>
			</div>
			<AgentPanel
				:agent="current"
				:thread="false"
				@updated="onUpdated"
				@deleted="onDeleted"
			/>
		</div>

		<AgentCreateDialog v-model="createOpen" @created="onCreated" />
	</div>
</template>

<script setup>
// /agents: opens the agent's one chat. It picks the agent (?agent=, else the last one used, else
// the first), asks for the caller's thread with it and replaces the route with /c/:id, where
// the Agents frame adds the strip and the panel. The marketplace lives at /agents/marketplace;
// the legacy hashes on /agents forward there.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Breadcrumbs, Button, FeatherIcon, Tooltip } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import { startUserAgentChat } from "@/api/userAgents";
import { isNotReady, waitForAgentChat } from "@/lib/agentStartLoop";
import { lastAgent, openAgentThread, takeRefusedStart } from "@/lib/agentThread";
import { isAgentUnread } from "@/lib/agentUnread";
import { enterAgentsScreen, leaveAgentsScreen } from "@/lib/agentsScreen";
import { errMessage } from "@/lib/errors";
import AgentStrip from "./components/AgentStrip.vue";
import AgentPanel from "./components/AgentPanel.vue";
import AgentCreateDialog from "./components/AgentCreateDialog.vue";
import { useAgentRefresh, useAgentRoster } from "./useAgentRoster";

const route = useRoute();
const router = useRouter();
const { agents, limits, limitReason, load, refresh, upsert, remove } = useAgentRoster();

const loading = ref(true);
const error = ref("");
const createOpen = ref(false);
const selected = ref("");
const startError = ref("");
const preparing = ref(false);

const current = computed(() => agents.value.find((a) => a.name === selected.value) || null);
// Agents with a reply the person has not looked at yet: a dot on their pill.
const unreadRows = computed(() =>
	agents.value.filter((a) => isAgentUnread(a.name)).map((a) => a.name)
);
// The marks stay fresh while this screen is open: every 60 s and when the page regains focus.
useAgentRefresh(refresh);

// A clean view like an agent thread: the app sidebar collapses while this screen is open and
// comes back as it was after (lib/agentsScreen).
let held = false;

// Hashes the marketplace used to own: #marketplace and its four tabs.
const MARKETPLACE_HASHES = [
	"#marketplace",
	"#featured",
	"#available",
	"#installed",
	"#activity",
	"#mine",
];
function forwardMarketplaceHash() {
	const h = route.hash || "";
	if (!MARKETPLACE_HASHES.includes(h)) return false;
	router.replace({ name: "AgentsMarketplace", hash: h === "#marketplace" ? "" : h });
	return true;
}

// The agent's thread (true), or (when the server refuses) its panel with the refusal (false).
// `quiet` keeps the message on screen while a retry loop asks again.
async function open(name, { quiet = false } = {}) {
	selected.value = name;
	if (!quiet) {
		startError.value = "";
		readyRun++; // another pick ends a running retry loop
		preparing.value = false;
	}
	try {
		openAgentThread(router, await startUserAgentChat(name), { replace: true });
		return true;
	} catch (e) {
		lastStartError = errMessage(e);
		if (!quiet) {
			startError.value = lastStartError;
			if (isNotReady(e)) getReady(name); // still syncing: keep asking, then open by itself
		}
		return false;
	}
}

// An agent that was off or not synced: ask again every 3 s for up to 2 minutes (the loop is
// shared with the create wizard), then open the thread by itself. It stops when the page goes
// or another agent is picked.
let lastStartError = "";
let gone = false;
let readyRun = 0;
async function getReady(name) {
	const run = ++readyRun;
	preparing.value = true;
	await waitForAgentChat(() => open(name, { quiet: true }), {
		shouldStop: () => gone || run !== readyRun,
	});
	if (gone || run !== readyRun) return;
	preparing.value = false;
	startError.value = lastStartError || startError.value;
}
onBeforeUnmount(() => {
	gone = true;
	if (held) leaveAgentsScreen({ immediate: true });
	held = false;
});

// The Enabled switch saved: an agent that could not start tries again.
function onUpdated(agent) {
	const wasOff = current.value && !current.value.enabled;
	upsert(agent);
	if (wasOff && agent.enabled && startError.value && agent.name === selected.value) {
		getReady(agent.name);
	}
}

async function resolve() {
	loading.value = true;
	error.value = "";
	try {
		await load();
	} catch (e) {
		error.value = errMessage(e);
		loading.value = false;
		return;
	}
	const has = (n) => agents.value.some((a) => a.name === n);
	const pick = [route.query?.agent, lastAgent()].find(has) || agents.value[0]?.name;
	// The strip already asked and was refused: show that, do not ask again.
	const refused = takeRefusedStart(pick);
	if (limits.value.feature_enabled && refused) {
		selected.value = pick;
		startError.value = refused.message;
		loading.value = false;
		if (refused.notReady) getReady(pick); // the strip met a still-syncing agent
		return;
	}
	// On success the route is replaced: keep the loading page until the chat takes over.
	if (limits.value.feature_enabled && pick && (await open(pick))) return;
	loading.value = false;
}

// The next agent opens (or the empty state shows); the limits are read again.
async function onDeleted(name) {
	await remove(name);
	const next = agents.value[0];
	if (next) await open(next.name);
}

// The wizard made the agent and opens its thread itself (with "Getting the agent ready").
function onCreated(agent) {
	upsert(agent);
	selected.value = agent.name; // so the page is not blank if the wizard closes before the thread opens
}

onMounted(() => {
	if (forwardMarketplaceHash()) return; // the marketplace is another page: no clean view
	enterAgentsScreen();
	held = true;
	resolve();
});
watch(
	() => route.hash,
	() => {
		if (route.name === "AgentsList") forwardMarketplaceHash();
	}
);
</script>
