<template>
	<!-- The same box as the "first routine" card above the composer. -->
	<div
		v-if="visible"
		data-repeat-offer
		class="mt-2 flex w-full max-w-[840px] flex-col gap-3 rounded-[14px] border border-[var(--border-2)] bg-[var(--surface)] px-4 py-3"
	>
		<span data-lead class="text-p-sm text-[var(--text)]">
			You asked me this 3 times in 2 weeks. I can do it on my own and bring you the result.
		</span>
		<div class="flex flex-wrap items-center gap-2">
			<Button
				data-set-up
				variant="solid"
				label="Set it up"
				:loading="starting"
				:disabled="busy || starting"
				@click="setUp"
			/>
			<Button
				data-not-now
				variant="ghost"
				label="Not now"
				:disabled="starting"
				@click="notNow"
			/>
		</div>
	</div>
</template>

<script setup>
// Under the latest answer of an agent's chat: the agent offers a routine because its owner asked
// the same kind of thing 3 times in 2 weeks (jarvis/agents/routine_offer.py). The server says
// whether an offer is open; "Set it up" sends the message it returns, "Not now" ends it for good.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Button, toast } from "frappe-ui";
import { declineRepeatOffer, getRepeatOffer, startRepeatOffer } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import { firstRoutineShown } from "@/lib/routineOffer";

const props = defineProps({
	agent: { type: Object, required: true },
	busy: { type: Boolean, default: false },
	// bumped by the frame when a turn ends or the server says an offer was made
	tick: { type: Number, default: 0 },
	// a new routine's proposal card waits in this chat
	proposalWaits: { type: Boolean, default: false },
});
const emit = defineEmits(["send"]);

const offer = ref(false);
const hidden = ref(false);
const starting = ref(false);
let alive = true;

const eligible = computed(
	() => !!props.agent?.name && !!props.agent.is_owner && !props.agent.draft
);
const visible = computed(
	() =>
		eligible.value &&
		offer.value &&
		!hidden.value &&
		!firstRoutineShown.value &&
		!props.proposalWaits
);

async function load() {
	const agent = props.agent?.name;
	if (!eligible.value) return;
	try {
		const data = await getRepeatOffer(agent);
		if (!alive || agent !== props.agent.name) return;
		offer.value = !!data?.offer;
	} catch {
		// keep what is shown; the next tick asks again
	}
}

async function setUp() {
	starting.value = true;
	try {
		const data = await startRepeatOffer(props.agent.name);
		hidden.value = true;
		if (data?.message) emit("send", data.message);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		starting.value = false;
	}
}

async function notNow() {
	hidden.value = true;
	try {
		await declineRepeatOffer(props.agent.name);
	} catch (e) {
		hidden.value = false;
		toast.error(errHtml(e));
	}
}

onMounted(load);
watch(
	() => props.agent?.name,
	() => {
		offer.value = false;
		hidden.value = false;
		load();
	}
);
watch(() => props.tick, load);
onBeforeUnmount(() => {
	alive = false;
});
</script>
