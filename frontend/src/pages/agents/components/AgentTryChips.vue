<template>
	<!-- Same box as the composer below it (.jv-composer-col: max 840px, centred), so the edges line up. -->
	<div
		v-if="questions.length"
		data-try-chips
		class="mx-auto flex w-full max-w-[840px] flex-col gap-1.5 pb-2.5"
	>
		<span class="text-p-xs text-ink-gray-6">Try asking</span>
		<div class="flex flex-wrap gap-2">
			<Button
				v-for="q in questions"
				:key="q"
				data-try-chip
				class="!h-auto max-w-full !py-1.5 text-left"
				variant="outline"
				:disabled="busy"
				@click="emit('send', q)"
			>
				<span class="whitespace-normal text-p-sm text-ink-gray-8">{{ q }}</span>
			</Button>
		</div>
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
