<template>
	<div v-if="agent.draft && agent.is_owner" data-section="draft" class="flex flex-col gap-2 px-5">
		<div class="flex flex-wrap items-center justify-center gap-2">
			<Badge data-draft-badge variant="subtle" theme="orange" label="Draft, only you" />
			<Button data-go-live label="Go live" variant="solid" @click="confirmOpen = true" />
		</div>
		<div data-journey class="flex items-center justify-center gap-1.5 text-p-sm">
			<template v-for="(j, i) in journey" :key="j.label">
				<span v-if="i" class="text-ink-gray-5">·</span>
				<span
					:class="j.now ? 'font-semibold text-ink-gray-9' : 'text-ink-gray-7'"
					:data-journey-step="j.label"
					:data-state="j.state"
					>{{ j.label }}<template v-if="j.note"> ({{ j.note }})</template></span
				>
			</template>
		</div>
		<div data-try-hint class="text-center text-sm text-ink-gray-6">{{ hint }}</div>
		<div v-if="tests.length && !practicePending" data-tests class="flex flex-col gap-2">
			<div class="text-center text-sm text-ink-gray-7" data-test-marks>{{ marks }}</div>
			<div v-for="(t, i) in tests" :key="i" class="flex flex-wrap items-center gap-2">
				<Button
					data-test-ask
					class="min-w-0 max-w-full"
					variant="subtle"
					:label="t.question"
					@click="ask(i, t.question)"
				/>
				<template v-if="asked.includes(i) || t.verdict">
					<Button
						data-mark-right
						label="Right"
						:variant="t.verdict === 'right' ? 'solid' : 'subtle'"
						:loading="busy === i"
						@click="mark(i, 'right')"
					/>
					<Button
						data-mark-wrong
						label="Wrong"
						:variant="t.verdict === 'wrong' ? 'solid' : 'subtle'"
						:loading="busy === i"
						@click="mark(i, 'wrong')"
					/>
				</template>
			</div>
		</div>
		<AgentConfirmDialog
			v-model="confirmOpen"
			:title="`Take ${agent.agent_name} live?`"
			message="Once live, you can share it, turn its routines on and connect it to Telegram."
			confirm-label="Go live"
			theme="gray"
			:loading="going"
			@confirm="live"
		/>
	</div>
</template>

<script setup>
// A draft agent (BLD-1, BLD-5): the owner's own test run before it goes live. "Draft, only you",
// the Go live button, the test questions as buttons that fill the composer, and Right / Wrong
// marks with a count.
import { computed, ref } from "vue";
import { Badge, Button, toast } from "frappe-ui";
import { goLive, markTest } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["updated", "ask"]);

const tests = computed(() => props.agent.tests || []);
const marks = computed(() => {
	const right = tests.value.filter((t) => t.verdict === "right").length;
	return `${right} of ${tests.value.length} right`;
});

// The way to go live: Practice (the routines it was made with; skipped when it has none), Try
// (the test questions, asked here in the chat), Go live.
const MIN_RIGHT = 3;
const practicePending = computed(() => !!props.agent.needs_practice && !props.agent.practice_passed);
const right = computed(() => tests.value.filter((t) => t.verdict === "right").length);
const journey = computed(() => {
	const practice = !props.agent.needs_practice ? "skipped" : practicePending.value ? "now" : "done";
	const tryNow = practice !== "now";
	return [
		{
			label: "Practice",
			state: practice,
			now: practice === "now",
			note: practice === "skipped" ? "no routines" : practice === "done" ? "done" : "",
		},
		{ label: "Try", state: tryNow ? "now" : "next", now: tryNow, note: "" },
		{ label: "Go live", state: "next", now: false, note: "" },
	];
});
const hint = computed(() => {
	if (practicePending.value) return "Run practice on its routines first. Then ask it the test questions here.";
	const need = Math.max(MIN_RIGHT - right.value, 0);
	if (!tests.value.length) return "Ask it a few things in the chat below, then go live.";
	return need
		? `Ask each question below in the chat, then mark the answer Right or Wrong. ${need} more right to go live.`
		: "Three answers are right. You can go live.";
});

const asked = ref([]);
function ask(i, question) {
	if (!asked.value.includes(i)) asked.value.push(i);
	emit("ask", question);
}

const busy = ref(-1);
async function mark(i, verdict) {
	busy.value = i;
	try {
		// A second tap on the same mark clears it.
		const next = tests.value[i].verdict === verdict ? "" : verdict;
		emit("updated", await markTest(props.agent.name, i, next));
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = -1;
	}
}

const confirmOpen = ref(false);
const going = ref(false);
async function live() {
	going.value = true;
	try {
		emit("updated", await goLive(props.agent.name));
		confirmOpen.value = false;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		going.value = false;
	}
}
</script>
