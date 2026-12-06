<template>
	<div v-if="agent.draft && agent.is_owner" data-section="draft" class="flex flex-col gap-2 px-5">
		<div class="flex flex-wrap items-center justify-center gap-2">
			<Badge data-draft-badge variant="subtle" theme="orange" label="Draft, only you" />
			<Button data-go-live label="Go live" variant="solid" @click="confirmOpen = true" />
		</div>
		<div data-try-hint class="text-center text-sm text-ink-gray-6">
			Try a routine first: open its menu and choose Try it.
		</div>
		<div v-if="tests.length" data-tests class="flex flex-col gap-2">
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
