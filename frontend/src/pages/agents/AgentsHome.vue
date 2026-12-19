<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs :items="[{ label: 'Agents', route: { name: 'AgentsList' } }]" />
			</template>
			<template #right-header>
				<div class="flex items-center gap-2">
					<Button label="Templates" @click="router.push({ name: 'AgentsTemplates' })" />
					<Button
						variant="solid"
						label="New agent"
						iconLeft="plus"
						v-if="limits.feature_enabled"
						data-header-new
						:disabled="!limits.can_create"
						@click="openCreate()"
					/>
				</div>
			</template>
		</LayoutHeader>
		<AgentsPauseBar v-if="!loading && limits.feature_enabled" />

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
			class="flex flex-1 flex-col items-center justify-center gap-2 px-6 text-center"
			data-feature-off
		>
			<AgentAvatar :avatar="{ shape: 'circle', color: SLEEP }" size="xl" sleeping />
			<span class="mt-3 text-lg font-semibold text-ink-gray-9"
				>Agents are not turned on</span
			>
			<span class="text-p-base text-ink-gray-7"
				>Ask your workspace admin to turn them on.</span
			>
		</div>
		<div
			v-else-if="!agents.length"
			class="flex flex-1 flex-col items-center justify-center gap-2 overflow-y-auto px-6 py-8 text-center"
			data-empty
		>
			<AgentAvatar :avatar="{ shape: 'circle', color: AWAKE }" size="xl" animated />
			<span class="mt-3 text-lg font-semibold text-ink-gray-9">Make your first agent</span>
			<span class="max-w-sm text-p-base text-ink-gray-7">
				An agent does one job for you, every day. Tell it what to do in plain words.
			</span>
			<Button
				class="mt-2"
				variant="solid"
				label="New agent"
				iconLeft="plus"
				:disabled="!limits.can_create"
				@click="openCreate()"
			/>
			<span v-if="!limits.can_create" class="max-w-sm text-p-sm text-ink-gray-7" data-limit>
				{{ limitReason }}
			</span>
			<template v-else>
				<!-- The real templates (top 3). A generic heading, so playbooks can take a second row later. -->
				<template v-if="starters.length">
					<span class="mt-6 text-p-sm text-ink-gray-7">Start from a template</span>
					<div
						class="grid w-full max-w-4xl grid-cols-1 gap-3 text-left sm:grid-cols-3"
						data-starters
					>
						<TemplateCard
							v-for="t in starters"
							:key="t.name"
							:template="t"
							:data-starter="t.template_name"
							@open="openTemplate"
							@use="useTemplate"
						/>
					</div>
					<Button
						variant="ghost"
						label="Browse all templates"
						data-browse-templates
						@click="router.push({ name: 'AgentsTemplates' })"
					/>
				</template>
			</template>
		</div>
		<!-- The agent could not open its chat (it is off, or not synced yet): say why and keep the
		     panel, which holds the Enabled switch. -->
		<div v-else-if="current" class="flex min-h-0 flex-1 flex-col">
			<div class="flex shrink-0 items-center border-b px-5 py-2">
				<AgentStrip
					:agents="agents"
					:selected="current.name"
					:unread="unreadRows"
					@select="open"
					@create="openCreate()"
				/>
			</div>
			<AgentPractice
				v-if="practiceFor === current.name"
				:agent="current"
				:autofocus="fresh.name === current.name"
				class="min-h-0 flex-1"
				@chat-open="onPracticeOpen"
			/>
			<!-- The chat's layout while it is not open yet: the agent's warm-up loader in the centre
			     (the same one the empty thread plays), the panel at its normal width on the right. -->
			<div v-else class="flex min-h-0 flex-1">
				<div class="flex min-w-0 flex-1 flex-col items-center justify-center gap-3 px-5">
					<AgentChatLoader v-if="preparing" :agent="loaderAgent" data-agent-preparing />
					<template v-else>
						<span class="max-w-md text-center text-p-base text-ink-gray-7">{{
							startError
						}}</span>
						<Button
							v-if="current.enabled"
							label="Retry"
							@click="getReady(current.name)"
						/>
					</template>
				</div>
				<aside data-agent-panel class="flex h-full w-[380px] shrink-0 flex-col border-l">
					<AgentPanel
						:agent="current"
						:thread="false"
						@updated="onUpdated"
						@deleted="onDeleted"
					/>
				</aside>
			</div>
		</div>

		<AgentSetupDialog
			v-model="createOpen"
			door="home"
			:job="createJob"
			:template="createTemplate"
			@created="onCreated"
		/>
	</div>
</template>

<script setup>
// /agents: opens the agent's one chat. It picks the agent (?agent=, else the last one used, else
// the first), asks for the caller's thread with it and replaces the route with /c/:id, where
// the Agents frame adds the strip and the panel. The marketplace lives at /agents/marketplace;
// the legacy hashes on /agents forward there.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Breadcrumbs, Button, toast } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import AgentChatLoader from "@/components/AgentChatLoader.vue";
import { warmParts } from "@/lib/agentWarmup";
import { startUserAgentChat } from "@/api/userAgents";
import { isNotReady, waitForAgentChat } from "@/lib/agentStartLoop";
import { lastAgent, openAgentThread, takeRefusedStart } from "@/lib/agentThread";
import { isAgentUnread } from "@/lib/agentUnread";
import { enterAgentsScreen, leaveAgentsScreen } from "@/lib/agentsScreen";
import { errMessage } from "@/lib/errors";
import * as templatesApi from "@/api/agentsFramework";
import { AVATAR_COLORS } from "@/lib/agentAvatar";
import AgentsPauseBar from "./components/AgentsPauseBar.vue";
import AgentStrip from "./components/AgentStrip.vue";
import AgentPanel from "./components/AgentPanel.vue";
import AgentAvatar from "./components/AgentAvatar.vue";
import AgentSetupDialog from "./components/AgentSetupDialog.vue";
import TemplateCard from "./components/TemplateCard.vue";
import AgentPractice from "./components/AgentPractice.vue";
import { addedLine, fresh, isPracticeRefusal, needsPractice } from "@/lib/agentPractice";
import { useAgentRefresh, useAgentRoster } from "./useAgentRoster";

const route = useRoute();
const router = useRouter();
const { agents, limits, limitReason, load, refresh, upsert, remove } = useAgentRoster();

const loading = ref(true);
const error = ref("");
const createOpen = ref(false);
const createJob = ref("");
// The empty page: the first three job starters, with an icon and a one-line sub each.
const colorOf = (label) => AVATAR_COLORS.find((c) => c.label === label).value;
const AWAKE = colorOf("Teal");
const SLEEP = colorOf("Slate");
const createTemplate = ref(null);
function openCreate(job = "") {
	createJob.value = job;
	createTemplate.value = null;
	createOpen.value = true;
}

// The empty page offers the top 3 real templates; a failed read just hides the row.
const starters = ref([]);
async function loadStarters() {
	try {
		starters.value = ((await templatesApi.listTemplates()) || []).slice(0, 3);
	} catch {
		starters.value = [];
	}
}
const openTemplate = (t) => router.push({ name: "AgentsTemplateDetail", params: { id: t.name } });
// "Use": New agent opens with the template picked, as on the Templates page.
function useTemplate(t) {
	createJob.value = "";
	createTemplate.value = { id: t.template_id, name: t.template_name };
	createOpen.value = true;
}
const selected = ref("");
const startError = ref("");
const preparing = ref(false);

const current = computed(() => agents.value.find((a) => a.name === selected.value) || null);
// What the warm-up loader reads: the agent's face, name and own parts (as the thread frame sets it).
const loaderAgent = computed(() => ({
	agentName: current.value?.agent_name || "",
	avatar: current.value?.avatar || {},
	job: "",
	parts: warmParts(current.value),
}));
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
const practiceFor = ref("");
async function open(name, { quiet = false } = {}) {
	selected.value = name;
	if (practiceFor.value !== name) practiceFor.value = "";
	if (!quiet) {
		startError.value = "";
		readyRun++; // another pick ends a running retry loop
		preparing.value = false;
	}
	// A locked draft shows its practice card; asking the server to chat would only be refused.
	if (needsPractice(agents.value.find((a) => a.name === name))) {
		practiceFor.value = name;
		preparing.value = false;
		return false;
	}
	// An edited agent still syncing (the card says so): wait on the card, do not ask the server to chat
	// and be refused. A NEW agent (never synced) opens its chat at once: the server holds the message.
	const card = agents.value.find((a) => a.name === name);
	if (!quiet && card?.enabled && card.sync?.status === "Pending" && card.sync?.synced_at) {
		getReady(name);
		return false;
	}
	try {
		openAgentThread(router, await startUserAgentChat(name), { replace: true });
		return true;
	} catch (e) {
		lastStartError = errMessage(e);
		// A draft that has not practised: its page is the practice, not an error.
		if (isPracticeRefusal(e)) {
			practiceFor.value = name;
			preparing.value = false;
			return false;
		}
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
let refused = false;
async function readyThenOpen(name) {
	await refresh();
	const row = agents.value.find((a) => a.name === name);
	if (!row) return true; // deleted meanwhile: nothing to wait for
	if (needsPractice(row)) return open(name, { quiet: true });
	const waiting = row.enabled && row.sync?.status === "Pending" && row.sync?.synced_at;
	if (waiting) return false;
	const opened = await open(name, { quiet: true });
	if (!opened) refused = true; // asked once with a settled card: the refusal stands, stop asking
	return opened;
}
let lastStartError = "";
let gone = false;
let readyRun = 0;
async function getReady(name) {
	const run = ++readyRun;
	refused = false;
	preparing.value = true;
	// Read the card (cheap, read only) until it says ready, then ask for the thread once. A card
	// that is off or Failed never mends by itself: ask once so the panel shows the real refusal.
	await waitForAgentChat(() => readyThenOpen(name), {
		shouldStop: () => gone || refused || run !== readyRun || practiceFor.value === name,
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
	if (!agents.value.length && limits.value.feature_enabled) loadStarters();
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

// The setup made the agent: reload the roster, then open its chat (with "Getting the agent ready").
async function onCreated(name, made = {}) {
	if (made.added && made.routines)
		toast.success(addedLine(made.agent_name || "Your agent", made.routines));
	selected.value = name; // so the page is not blank if the dialog closes before the thread opens
	fresh.name = name;
	await refresh();
	// A new draft starts with its practice, focus on Run practice. A draft that was added to and has
	// new routines to practise is a draft that needs practice too: its chat is never asked for here.
	if (needsPractice(agents.value.find((a) => a.name === name))) practiceFor.value = name;
	else getReady(name);
}

// The practice report opened the chat: ask for the thread now.
async function onPracticeOpen() {
	const name = practiceFor.value;
	if (!name) return;
	await refresh(); // the row now says practised, so the thread does not lock again
	practiceFor.value = "";
	open(name);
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
