<template>
	<div
		v-if="questions.length"
		data-try-chips
		class="mx-auto flex max-w-[720px] flex-wrap items-center gap-2 px-5 pb-2"
	>
		<span class="text-p-sm text-ink-gray-7">Try asking</span>
		<Button
			v-for="q in questions"
			:key="q"
			data-try-chip
			class="max-w-full"
			variant="outline"
			:label="q"
			:disabled="busy"
			@click="emit('send', q)"
		/>
	</div>
</template>

<script setup>
// "Try asking": the test questions of a draft agent that were not asked yet, above the composer.
// One click sends the question; the answer then carries Right / Wrong (AgentAnswerVerdict).
import { computed } from "vue";
import { Button } from "frappe-ui";
import { chipQuestions } from "@/lib/agentTry";

const props = defineProps({
	agent: { type: Object, required: true },
	// the thread's messages, to leave out a question already asked
	messages: { type: Array, default: () => [] },
	busy: { type: Boolean, default: false },
});
const emit = defineEmits(["send"]);

const questions = computed(() => chipQuestions(props.agent, props.messages));
</script>
