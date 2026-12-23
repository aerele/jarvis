<template>
	<div class="flex flex-col gap-2 border-t pt-3" data-try-verdict>
		<p v-if="empty && !verdict" data-try-empty class="text-sm text-ink-gray-6">
			It found nothing to act on this time, so this try shows little.
		</p>
		<div v-if="verdict === 'right' && !isOn" class="flex flex-wrap items-center gap-2">
			<span data-try-ask-on class="flex-1 text-p-base text-ink-gray-9">
				It is right. Switch it on?
			</span>
			<Button
				data-try-keep-off
				variant="subtle"
				label="Keep it off"
				:disabled="!!busy"
				@click="emit('done')"
			/>
			<Button
				data-try-switch-on
				variant="solid"
				label="Switch on"
				:loading="busy === 'on'"
				@click="switchOn"
			/>
		</div>
		<p v-else-if="verdict === 'right'" data-try-right class="text-p-base text-ink-gray-9">
			It is right.
		</p>
		<p v-else-if="verdict === 'wrong'" data-try-wrong class="text-p-base text-ink-gray-9">
			Change what it got wrong, then try it again.
		</p>
		<div v-else class="flex flex-wrap items-center gap-2">
			<span class="flex-1 text-p-base text-ink-gray-9">Is this how you would do it?</span>
			<Button
				data-mark-wrong
				label="Wrong"
				variant="subtle"
				:disabled="!!busy"
				@click="mark('wrong')"
			/>
			<Button
				data-mark-right
				label="Right"
				variant="subtle"
				:disabled="!!busy"
				@click="mark('right')"
			/>
		</div>
	</div>
</template>

<script setup>
// Right or Wrong for one try of a routine, then "Switch it on?" after Right. A try changes and
// sends nothing; the server keeps the mark for the routine version that was tried.
import { ref, watch } from "vue";
import { Button, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";

const props = defineProps({
	routine: { type: String, required: true },
	run: { type: String, required: true },
	// the try found nothing to act on: Right proves little, so say so
	empty: { type: Boolean, default: false },
});
// done: Keep it off or Switch on was pressed; the host closes and reads the routine again
const emit = defineEmits(["done"]);

const verdict = ref("");
const isOn = ref(false);
const busy = ref("");
watch(
	() => props.run,
	() => {
		verdict.value = "";
		isOn.value = false;
	}
);

async function mark(v) {
	busy.value = v;
	try {
		const res = await api.markTry(props.routine, props.run, v);
		verdict.value = v;
		isOn.value = !!res?.enabled;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function switchOn() {
	busy.value = "on";
	try {
		const res = await api.setRoutineEnabled(props.routine, true);
		// a draft's routine is only put in what starts at go live
		if (res?.practice) toast.success("It starts when the agent goes live.");
		else if (!res?.enabled) {
			toast.error(res?.watch?.text || "Could not switch it on. Try again.");
			return;
		} else toast.success("Switched on.");
		emit("done");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}
</script>
