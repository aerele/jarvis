<template>
	<div v-if="mode" data-answer-verdict class="mt-2 flex">
		<div
			v-if="mode === 'ask'"
			data-verdict-box
			class="flex items-center gap-2 rounded-lg border px-2.5 py-1.5"
		>
			<span class="text-p-sm text-ink-gray-8">Is this answer right?</span>
			<Button
				data-mark-wrong
				label="Wrong"
				:loading="busy === 'wrong'"
				@click="mark('wrong')"
			/>
			<Button
				data-mark-right
				label="Right"
				:loading="busy === 'right'"
				@click="mark('right')"
			/>
		</div>
		<button
			v-else
			type="button"
			data-verdict-pill
			:data-verdict="mode"
			:title="trying ? 'Click to change the mark' : ''"
			:class="trying ? '' : 'cursor-default'"
			:disabled="!trying"
			@click="trying && clear()"
		>
			<Badge
				variant="subtle"
				:theme="mode === 'right' ? 'green' : 'red'"
				:label="mode === 'right' ? 'Marked right' : 'Marked wrong'"
			/>
		</button>
	</div>
</template>

<script setup>
// Under an answer of a draft agent being tried (and, read only, of the same agent once live): "Is this answer right?  Wrong / Right". Once marked
// it is a pill, "Marked right" (green) or "Marked wrong" (red); a click on the pill clears the mark.
// A question typed in the chat gets the box too (on the latest answer only) and is stored as a new
// test question with its verdict, within the cap of five.
import { computed, ref } from "vue";
import { Badge, Button, toast } from "frappe-ui";
import { markChatAnswer, markTest } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import { MAX_TESTS, isTrying, practicePending, testFor, testsOf } from "@/lib/agentTry";

const props = defineProps({
	agent: { type: Object, required: true },
	// the question this answer replies to
	question: { type: String, default: "" },
	// it is the latest answer of the thread
	last: { type: Boolean, default: false },
});
const emit = defineEmits(["updated"]);

const found = computed(() => testFor(props.agent, props.question));
const trying = computed(() => isTrying(props.agent));
const mode = computed(() => {
	// Once live, the answers that were marked while trying keep their pill (read only, no new boxes).
	if (!trying.value) {
		return props.agent?.is_owner && props.question.trim()
			? found.value?.test?.verdict || ""
			: "";
	}
	if (!isTrying(props.agent) || practicePending(props.agent) || !props.question.trim())
		return "";
	const t = found.value?.test;
	if (t) return t.verdict || "ask";
	return props.last && testsOf(props.agent).length < MAX_TESTS ? "ask" : "";
});

const busy = ref("");
async function save(call, verdict) {
	busy.value = verdict || "clear";
	try {
		emit("updated", await call());
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}
const mark = (verdict) =>
	save(() => markChatAnswer(props.agent.name, props.question, verdict), verdict);
const clear = () => save(() => markTest(props.agent.name, found.value.index, ""), "");
</script>
