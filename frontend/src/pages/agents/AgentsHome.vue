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

		<div v-if="loading" class="py-10 text-center text-sm text-ink-gray-5">
			Loading your agents…
		</div>
		<div v-else-if="error" class="flex flex-col items-center gap-3 py-16">
			<span class="text-sm text-ink-red-4">{{ error }}</span>
			<Button label="Try again" @click="load" />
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
				Create an agent, then set it up in the chat.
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
		<div v-else class="flex min-h-0 flex-1 flex-col">
			<AgentStrip
				:agents="agents"
				:selected="current ? current.name : ''"
				:disabled="!limits.can_create"
				:disabled-reason="limitReason"
				@select="(n) => (selected = n)"
				@create="createOpen = true"
			/>
			<AgentPanel v-if="current" :agent="current" @updated="upsert" @deleted="onDeleted" />
		</div>

		<AgentCreateDialog v-model="createOpen" @created="onCreated" />
	</div>
</template>

<script setup>
// /agents: the agents home. A strip of agents under the header, the selected agent's
// header and five tabs (Brief, Routines, Integrations, Memories, Runs). The old
// marketplace lives at /agents/marketplace; the legacy hashes on /agents forward there.
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Breadcrumbs, Button, FeatherIcon, Tooltip } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import { getAgentLimits, listAgents } from "@/api/agentsFramework";
import { setChatPrefill } from "@/composables/chatPrefill";
import { errMessage } from "@/lib/errors";
import AgentStrip from "./components/AgentStrip.vue";
import AgentPanel from "./components/AgentPanel.vue";
import AgentCreateDialog from "./components/AgentCreateDialog.vue";

const route = useRoute();
const router = useRouter();

const agents = ref([]);
const selected = ref("");
const loading = ref(true);
const error = ref("");
const createOpen = ref(false);

// A failed limits call must not hide the page: treat it as allowed, the server refuses.
const limits = ref({ feature_enabled: true, can_create: true, owned: 0, max_per_owner: 0 });
const limitReason = computed(() =>
	limits.value.max_per_owner
		? `You have ${limits.value.owned} of ${limits.value.max_per_owner} agents. Delete one to add another.`
		: "You cannot add another agent."
);

const current = computed(
	() => agents.value.find((a) => a.name === selected.value) || agents.value[0] || null
);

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

async function load() {
	loading.value = true;
	error.value = "";
	try {
		const [list, lim] = await Promise.all([listAgents(), getAgentLimits().catch(() => null)]);
		agents.value = list || [];
		if (lim) limits.value = lim;
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

function upsert(agent) {
	const i = agents.value.findIndex((a) => a.name === agent.name);
	if (i >= 0) agents.value.splice(i, 1, agent);
	else agents.value.push(agent);
}

// The next agent (or the empty state) takes over; the limits are read again.
async function onDeleted(name) {
	agents.value = agents.value.filter((a) => a.name !== name);
	selected.value = "";
	try {
		limits.value = (await getAgentLimits()) || limits.value;
	} catch {
		// the old limits stay until the next load
	}
}

// A new agent is set up in the root chat, not in a form.
function onCreated(agent) {
	upsert(agent);
	selected.value = agent.name;
	setChatPrefill({ text: `Help me set up my agent ${agent.agent_name}.`, autoSend: true });
	router.push("/");
}

onMounted(() => {
	if (!forwardMarketplaceHash()) load();
});
watch(
	() => route.hash,
	() => {
		if (route.name === "AgentsList") forwardMarketplaceHash();
	}
);
</script>
