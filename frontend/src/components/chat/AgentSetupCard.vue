<template>
	<div data-agent-setup-card class="my-2 flex">
		<div
			v-if="!madeName"
			class="flex max-w-[420px] flex-1 items-center gap-3 rounded-xl border px-3.5 py-3"
		>
			<AgentAvatar :avatar="REST" size="md" />
			<div class="min-w-0 flex-1">
				<div class="text-base font-medium text-ink-gray-9">New agent</div>
				<div class="text-p-sm text-ink-gray-7">6 short steps · saved as you go</div>
			</div>
			<Button data-open-setup variant="solid" label="Open agent setup" @click="open = true" />
		</div>
		<div
			v-else
			data-agent-setup-done
			class="flex flex-wrap items-center gap-2.5 text-p-base text-ink-gray-8"
		>
			<span>{{ madeName }} is made as a draft. Next, it practises on your records.</span>
			<Button data-open-agent variant="solid" label="Open it" @click="openAgent" />
		</div>
		<AgentSetupDialog v-if="loaded" v-model="open" door="chat" @created="onCreated" />
	</div>
</template>

<script setup>
// The agent setup in the main chat (door A). The card opens the same setup dialog as the Agents
// page, over the chat, with no route change. When the agent is made, the card becomes one line
// that says so and links to the agent on the Agents page.
import { onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Button } from "frappe-ui";
import { AVATAR_COLORS } from "@/lib/agentAvatar";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";
import { getAgent } from "@/api/agentsFramework";
import { fresh } from "@/lib/agentPractice";
import AgentSetupDialog from "@/pages/agents/components/AgentSetupDialog.vue";

const props = defineProps({
	// open the dialog at once (the chat was opened with ?agent_setup=1)
	autoOpen: { type: Boolean, default: false },
	// the agent this card already made: it starts as the done line
	madeRow: { type: String, default: "" },
});
const emit = defineEmits(["created"]);

// the grey resting face: no agent yet
const REST = { shape: "circle", color: AVATAR_COLORS.find((c) => c.label === "Gray")?.value || "" };
const router = useRouter();
const open = ref(false);
const loaded = ref(false);
const madeName = ref("");
const row = ref(props.madeRow);

// the dialog is built the first time it is opened
watch(open, (on) => on && (loaded.value = true), { immediate: true });
onMounted(() => {
	if (props.autoOpen) open.value = true;
	if (row.value) nameIt(row.value);
});

async function nameIt(name) {
	madeName.value = "Your agent";
	try {
		madeName.value = (await getAgent(name))?.agent_name || madeName.value;
	} catch {
		// the line keeps its plain words
	}
}

function onCreated(name) {
	row.value = name;
	fresh.name = name;
	nameIt(name);
	emit("created", name);
}

function openAgent() {
	router.push({ name: "AgentsList", query: { agent: row.value } });
}
</script>
