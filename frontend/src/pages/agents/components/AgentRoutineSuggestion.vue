<template>
	<!-- Same box as the "Try asking" chips below it, so the left edges line up. -->
	<div
		v-if="visible"
		data-routine-suggestion
		class="mx-auto mb-2.5 flex w-full max-w-[840px] flex-col gap-3 rounded-[14px] border border-[var(--border-2)] bg-[var(--surface)] px-4 py-3"
	>
		<span v-if="routines.length" class="text-p-sm font-medium text-[var(--text)]">{{
			heading
		}}</span>
		<span data-lead class="text-p-sm text-[var(--text)]">
			I work best when I do a job on my own and bring you the result. Here is what I can
			start with.
		</span>
		<div v-for="(r, i) in routines" :key="i" data-routine class="flex flex-col gap-1.5">
			<span class="text-p-base font-medium text-[var(--text)]">{{ r.title }}</span>
			<span v-if="r.when" class="text-p-sm text-[var(--text-2)]">{{ r.when }}</span>
			<ol class="list-decimal pl-5 text-p-sm text-[var(--text-2)]">
				<li v-for="(step, j) in r.steps" :key="j">{{ step }}</li>
			</ol>
			<span v-if="r.outcome" class="text-p-sm text-[var(--text)]">{{ r.outcome }}</span>
			<span
				v-if="r.needs && r.needs.length"
				data-needs
				class="text-p-xs text-[var(--text-2)]"
			>
				Needs: {{ r.needs.join(", ") }}
			</span>
			<div class="flex flex-wrap items-center gap-2">
				<Button
					data-set-up
					variant="solid"
					label="Set it up"
					:loading="starting === i"
					:disabled="busy || starting !== null"
					@click="setUp(i)"
				/>
				<span class="text-p-xs text-[var(--text-2)]">You try it before it runs.</span>
			</div>
		</div>
		<div class="flex flex-wrap items-center gap-2">
			<Button
				data-describe-own
				variant="subtle"
				label="Describe my own"
				:loading="starting === 'own'"
				:disabled="busy || starting !== null"
				@click="setUp('own')"
			/>
			<Button data-not-now variant="ghost" label="Not now" @click="notNow" />
		</div>
	</div>
</template>

<script setup>
// The first step after go live: the owner of a live agent with no routine is offered one, above the
// composer, until they pick or say "Not now". "Set it up" and "Describe my own" start the
// step-by-step setup by sending the message the server returns.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Button, toast } from "frappe-ui";
import {
	describeOwnRoutine,
	dismissRoutineSuggestions,
	getRoutineSuggestions,
	startRoutineSuggestion,
} from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import { firstRoutineShown, routineOfferChanged } from "@/lib/routineOffer";

const props = defineProps({
	agent: { type: Object, required: true },
	messages: { type: Array, default: () => [] },
	busy: { type: Boolean, default: false },
	// bumped by the frame when a turn ends or a card settles: a routine may have been saved
	tick: { type: Number, default: 0 },
});
const emit = defineEmits(["send"]);

// The background job can finish a few seconds after Create: look again, then stop.
// The suggestion job runs on the short queue after Create: ~80 s seen live (2026-12-16).
const RECHECKS = 12;
const RECHECK_MS = 10000;

const routines = ref([]);
const state = ref("");
// null until the server has answered: nothing shows on a guess
const hasRoutine = ref(null);
const hidden = ref(false);
const starting = ref(null);
let timer = null;
let tries = 0;
let alive = true;

const empty = computed(() => !(props.messages || []).length);
// Routines come after go live, and only the owner sets the first one up.
const eligible = computed(
	() => !!props.agent?.name && !!props.agent.is_owner && !props.agent.draft
);
const visible = computed(
	() =>
		!hidden.value &&
		eligible.value &&
		hasRoutine.value === false &&
		state.value !== "dismissed" &&
		state.value !== "started"
);
const heading = computed(() =>
	routines.value.length > 1 ? "Routines I can run for you" : "A routine I can run for you"
);

async function load() {
	clearTimeout(timer);
	const agent = props.agent?.name;
	if (!eligible.value) return;
	try {
		const data = await getRoutineSuggestions(agent);
		if (!alive || agent !== props.agent.name) return;
		state.value = data?.state || "";
		hasRoutine.value = !!data?.has_routine;
		routines.value = Array.isArray(data?.routines) ? data.routines : [];
	} catch {
		// keep what is shown; the timer or the next tick asks again
	}
	// Starters stand in until the background job has stored its own suggestions.
	const waiting =
		empty.value &&
		!hasRoutine.value &&
		!routines.value.some((r) => !r.starter) &&
		!["dismissed", "started"].includes(state.value);
	if (waiting && tries < RECHECKS && alive) {
		tries += 1;
		clearTimeout(timer);
		timer = setTimeout(load, RECHECK_MS);
	}
}

// index of a routine, or "own" for the person's own job
async function setUp(index) {
	starting.value = index;
	try {
		const data =
			index === "own"
				? await describeOwnRoutine(props.agent.name)
				: await startRoutineSuggestion(
						props.agent.name,
						index,
						routines.value[index]?.title
				  );
		hidden.value = true;
		if (data?.message) emit("send", data.message);
		routineOfferChanged.value++;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		starting.value = null;
	}
}

async function notNow() {
	hidden.value = true;
	try {
		await dismissRoutineSuggestions(props.agent.name);
		routineOfferChanged.value++;
	} catch (e) {
		hidden.value = false;
		toast.error(errHtml(e));
	}
}

function reset() {
	clearTimeout(timer);
	tries = 0;
	hidden.value = false;
	routines.value = [];
	state.value = "";
	hasRoutine.value = null;
	load();
}

onMounted(load);
watch(() => [props.agent?.name, eligible.value].join(), reset);
watch([() => props.tick, routineOfferChanged], load);
watch(visible, (v) => (firstRoutineShown.value = v), { immediate: true });
onBeforeUnmount(() => {
	alive = false;
	clearTimeout(timer);
	firstRoutineShown.value = false;
});
</script>
