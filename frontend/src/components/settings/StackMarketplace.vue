<template>
	<div class="flex flex-col gap-4">
		<div v-if="loading" class="grid place-items-center py-10">
			<JvSpinner />
		</div>
		<p
			v-else-if="!agents.length"
			data-no-agents
			class="py-8 text-center text-p-sm text-ink-gray-6"
		>
			Make an agent first.
			<a
				href="/agents"
				class="text-ink-gray-9 underline"
				@click.prevent="$emit('go-agents')"
				>Go to agents</a
			>
		</p>
		<template v-else>
			<div class="flex items-center gap-3" data-agent-picker>
				<span class="shrink-0 text-sm text-ink-gray-7">Add to</span>
				<Select
					class="w-64 max-w-full"
					placeholder="Pick an agent"
					:options="options"
					:modelValue="pickedName"
					@update:modelValue="(v) => (pickedName = v)"
				/>
			</div>
			<StackBrowser
				:agent="picked"
				:pins="pins"
				:maxPins="MAX_PINS"
				@pins="onPins"
			/>
		</template>
	</div>
</template>

<script setup>
// The Stacks tab of the Marketplace pane. Stacks work per agent, so an "Add to" picker lists the
// person's own agents; the grid, the "Added" badges and Add / Remove follow the picked agent.
// The grid and detail are StackBrowser, the same body the agent settings dialog uses.
import { computed, onMounted, ref } from "vue";
import { Select } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import * as api from "@/api/agentsFramework";
import StackBrowser from "@/pages/agents/components/StackBrowser.vue";

const MAX_PINS = 6;

defineEmits(["go-agents"]);

const loading = ref(true);
const agents = ref([]);
const pickedName = ref("");

// Only the person's own agents: stacks are an owner action, and only the owner's list carries pins.
onMounted(async () => {
	try {
		const all = (await api.listAgents()) || [];
		agents.value = all.filter((a) => a.is_owner);
	} catch (e) {
		agents.value = [];
	} finally {
		loading.value = false;
	}
});

const options = computed(() =>
	agents.value.map((a) => ({ label: a.agent_name || a.name, value: a.name })),
);
const picked = computed(() => agents.value.find((a) => a.name === pickedName.value) || null);
const pins = computed(() => (picked.value && picked.value.stacks) || []);

function onPins(list, agentName) {
	const a = agents.value.find((x) => x.name === agentName);
	if (a) a.stacks = list;
}
</script>
