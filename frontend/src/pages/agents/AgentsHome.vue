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

		<div v-if="loading" class="py-10 text-center text-sm text-ink-gray-5">Loading your agents…</div>
		<div v-else-if="error" class="flex flex-col items-center gap-3 py-16">
			<span class="text-sm text-ink-red-4">{{ error }}</span>
			<Button label="Try again" @click="load" />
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
			<Button class="mt-3" variant="solid" label="New agent" @click="createOpen = true" />
		</div>
		<div v-else class="flex min-h-0 flex-1">
			<AgentRail
				:agents="agents"
				:selected="current ? current.name : ''"
				@select="(n) => (selected = n)"
				@create="createOpen = true"
			/>
			<AgentPanel v-if="current" :agent="current" @updated="upsert" />
		</div>

		<AgentCreateDialog v-model="createOpen" @created="onCreated" />
	</div>
</template>

<script setup>
// /agents: the Grok-style agents home. An agent list column, the selected agent's
// header and five tabs (Brief, Routines, Integrations, Memories, Runs). The old
// marketplace lives at /agents/marketplace; the legacy hashes on /agents forward there.
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Breadcrumbs, Button, FeatherIcon } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import { listAgents } from "@/api/agentsFramework";
import { setChatPrefill } from "@/composables/chatPrefill";
import { errMessage } from "@/lib/errors";
import AgentRail from "./components/AgentRail.vue";
import AgentPanel from "./components/AgentPanel.vue";
import AgentCreateDialog from "./components/AgentCreateDialog.vue";

const route = useRoute();
const router = useRouter();

const agents = ref([]);
const selected = ref("");
const loading = ref(true);
const error = ref("");
const createOpen = ref(false);

const current = computed(
	() => agents.value.find((a) => a.name === selected.value) || agents.value[0] || null
);

// Hashes the marketplace used to own: #marketplace and its four tabs.
const MARKETPLACE_HASHES = ["#marketplace", "#featured", "#available", "#installed", "#activity", "#mine"];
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
		agents.value = (await listAgents()) || [];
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
