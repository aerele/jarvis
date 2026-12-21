<template>
	<div v-if="mode" data-answer-verdict class="mt-2 flex flex-col items-start gap-2">
		<!-- The rule is saved and the mark is cleared: ask the same question again to check it. -->
		<div
			v-if="mode === 'fixed'"
			data-fix-saved
			class="flex items-center gap-2 rounded-lg border px-2.5 py-1.5"
		>
			<span class="text-p-sm text-ink-gray-8">
				{{ last ? "Rule saved. Ask again to check it." : "Rule saved." }}
			</span>
			<Button
				v-if="last"
				data-ask-again
				label="Ask again"
				iconLeft="rotate-cw"
				:disabled="waiting"
				@click="emit('ask', question)"
			/>
		</div>
		<div
			v-else-if="mode === 'ask'"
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
		<!-- Wrong: the owner says what it should do; the line becomes a rule of this agent.
		     520 px = the 840 px chat column / 1.618, on the 8 px grid. jv-fui: the chat surface
		     leaves this frappe-ui field its own look (see index.css). -->
		<form
			v-if="trying && mode === 'wrong'"
			data-fix-box
			class="jv-fui flex w-full max-w-[520px] items-center gap-2"
			@submit.prevent="saveFix"
		>
			<FormControl
				v-model="fix"
				type="text"
				class="min-w-0 flex-1"
				placeholder="What should it do instead?"
				aria-label="What should it do instead?"
				maxlength="300"
				:disabled="busy === 'fix'"
				data-fix-input
			/>
			<Button
				data-fix-save
				variant="solid"
				label="Save rule"
				:loading="busy === 'fix'"
				:disabled="!fix.trim()"
				@click="saveFix"
			/>
		</form>
	</div>
</template>

<script setup>
// Under an answer of a draft agent being tried (and, read only, of the same agent once live): "Is this answer right?  Wrong / Right". Once marked
// it is a pill, "Marked right" (green) or "Marked wrong" (red); a click on the pill clears the mark.
// A question typed in the chat gets the box too (on the latest answer only), however many test
// questions the agent already has, and is stored with its verdict.
// A wrong answer asks "What should it do instead?": the line is saved as a rule of this agent (its
// own instructions, never the template), the mark is cleared, and Ask again sends the question
// once the agent has caught up with the new rule.
import { computed, ref } from "vue";
import { Badge, Button, FormControl, toast } from "frappe-ui";
import { correctChatAnswer, markChatAnswer, markTest } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import { isTrying, practicePending, testFor } from "@/lib/agentTry";

const props = defineProps({
	agent: { type: Object, required: true },
	// the question this answer replies to
	question: { type: String, default: "" },
	// it is the latest answer of the thread
	last: { type: Boolean, default: false },
	// the agent is catching up with a settings change, or a reply is on its way: Ask again waits
	waiting: { type: Boolean, default: false },
});
// ask: send this question again
const emit = defineEmits(["updated", "ask"]);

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
	// the rule of this answer was just saved: it is not judged again, the next answer is
	if (fixed.value && !t?.verdict) return "fixed";
	if (t) return t.verdict || "ask";
	return props.last ? "ask" : "";
});

const busy = ref("");
const fix = ref("");
const fixed = ref(false);
async function save(call, verdict) {
	busy.value = verdict || "clear";
	try {
		emit("updated", await call());
		return true;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}
const mark = (verdict) =>
	save(() => markChatAnswer(props.agent.name, props.question, verdict), verdict);
const clear = () => save(() => markTest(props.agent.name, found.value.index, ""), "");
async function saveFix() {
	const text = fix.value.trim();
	if (!text || busy.value) return;
	if (await save(() => correctChatAnswer(props.agent.name, props.question, text), "fix")) {
		fixed.value = true;
		fix.value = "";
	}
}
</script>
