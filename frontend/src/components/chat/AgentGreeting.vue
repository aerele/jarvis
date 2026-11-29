<template>
	<div
		data-agent-greeting
		class="mx-auto flex max-w-xl flex-col items-center gap-3 px-4 py-10 text-center"
	>
		<AgentAvatar :avatar="avatar || {}" size="lg" />
		<h2 class="text-xl font-medium text-ink-gray-9">
			Hello. I am {{ name || "your agent" }}.
		</h2>
		<p v-if="job" class="text-p-base text-ink-gray-6">{{ job }}</p>
		<div v-if="!locked" class="mt-2 flex flex-wrap justify-center gap-2">
			<Button v-for="s in SUGGESTIONS" :key="s" :label="s" @click="emit('pick', s)" />
		</div>
	</div>
</template>

<script setup>
// The first thing in an empty agent thread. Static: no backend call, no model. The three
// suggestions put a sentence in the composer; the person sends it.
import { Button } from "frappe-ui";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";

defineProps({
	avatar: { type: Object, default: null },
	name: { type: String, default: "" },
	// the first sentence of the agent's brief, 140 characters at most
	job: { type: String, default: "" },
	// the person can no longer use the agent: nothing to suggest
	locked: { type: Boolean, default: false },
});
const emit = defineEmits(["pick"]);

const SUGGESTIONS = [
	"What can you do for me?",
	"Show me what needs my attention.",
	"Help me add a routine to this agent.",
];
</script>
