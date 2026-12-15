<template>
	<!-- Same box as the "Try asking" chips below it, so the left edges line up. -->
	<div
		v-if="visible"
		data-routine-suggestion
		class="mx-auto mb-2.5 flex w-full max-w-[1280px] flex-col gap-3 rounded-[14px] border border-[var(--border-2)] bg-[var(--surface)] px-4 py-3"
	>
		<span class="text-p-sm font-medium text-[var(--text)]">{{ heading }}</span>
		<div
			v-for="(r, i) in routines"
			:key="i"
			data-routine
			class="flex flex-col gap-1.5"
		>
			<span class="text-p-base font-medium text-[var(--text)]">{{ r.title }}</span>
			<span v-if="r.when" class="text-p-sm text-[var(--text-2)]">{{ r.when }}</span>
			<ol class="list-decimal pl-5 text-p-sm text-[var(--text-2)]">
				<li v-for="(step, j) in r.steps" :key="j">{{ step }}</li>
			</ol>
			<span v-if="r.outcome" class="text-p-sm text-[var(--text)]">{{ r.outcome }}</span>
			<span v-if="r.needs && r.needs.length" data-needs class="text-p-xs text-[var(--text-2)]">
				Needs: {{ r.needs.join(", ") }}
			</span>
			<div>
				<Button
					data-set-up
					variant="solid"
					label="Set it up"
					:loading="starting === i"
					:disabled="busy || starting !== null"
					@click="setUp(i)"
				/>
			</div>
		</div>
		<div>
			<Button data-not-now variant="subtle" label="Not now" @click="notNow" />
		</div>
	</div>
</template>

<script setup>
// "A routine I can run for you": up to 2 routines the agent suggested after Create, shown above the
// "Try asking" chips in the agent's empty chat. "Set it up" starts the step-by-step setup by sending
// the message the server returns; "Not now" hides the card for good.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Button, toast } from "frappe-ui";
import {
	dismissRoutineSuggestions,
	getRoutineSuggestions,
	startRoutineSuggestion,
} from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";

const props = defineProps({
	agent: { type: Object, required: true },
	messages: { type: Array, default: () => [] },
	busy: { type: Boolean, default: false },
});
const emit = defineEmits(["send"]);

// The background job can finish a few seconds after Create: look again, then stop.
// The suggestion job runs on the short queue after Create: ~80 s seen live (2026-12-16).
const RECHECKS = 12;
const RECHECK_MS = 10000;

const routines = ref([]);
const state = ref("");
const hidden = ref(false);
const starting = ref(null);
let timer = null;
let tries = 0;
let alive = true;

const empty = computed(() => !(props.messages || []).length);
const visible = computed(
	() =>
		!hidden.value &&
		empty.value &&
		routines.value.length > 0 &&
		state.value !== "dismissed" &&
		state.value !== "started"
);
const heading = computed(() =>
	routines.value.length > 1 ? "Routines I can run for you" : "A routine I can run for you"
);

async function load() {
	timer = null;
	if (!props.agent?.name || !empty.value) return;
	try {
		const data = await getRoutineSuggestions(props.agent.name);
		if (!alive) return;
		state.value = data?.state || "";
		routines.value = Array.isArray(data?.routines) ? data.routines : [];
	} catch {
		routines.value = [];
	}
	const waiting = !routines.value.length && !["dismissed", "started"].includes(state.value);
	if (waiting && tries < RECHECKS && alive) {
		tries += 1;
		timer = setTimeout(load, RECHECK_MS);
	}
}

async function setUp(index) {
	starting.value = index;
	try {
		const data = await startRoutineSuggestion(props.agent.name, index);
		hidden.value = true;
		if (data?.message) emit("send", data.message);
	} catch (e) {
		toast.error(errMessage(e));
	} finally {
		starting.value = null;
	}
}

async function notNow() {
	hidden.value = true;
	try {
		await dismissRoutineSuggestions(props.agent.name);
	} catch (e) {
		hidden.value = false;
		toast.error(errMessage(e));
	}
}

function reset() {
	clearTimeout(timer);
	tries = 0;
	hidden.value = false;
	routines.value = [];
	state.value = "";
	load();
}

onMounted(load);
watch(() => props.agent?.name, reset);
onBeforeUnmount(() => {
	alive = false;
	clearTimeout(timer);
});
</script>
