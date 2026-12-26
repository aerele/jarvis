<template>
	<div class="flex flex-col items-center px-6 py-8" data-flow>
		<div class="relative">
			<span class="stage">Starts</span>
			<FlowBlock
				data-start
				:icon="startLook.icon"
				:title="startLook.label"
				:line="start.kind === 'manual' ? 'Only when you run it' : start.when"
				@click="emit('start')"
			/>
		</div>
		<template v-for="(item, n) in items" :key="item.key">
			<div class="line">
				<button
					v-if="item.at !== null"
					type="button"
					class="plus"
					:class="picking === item.at ? 'plus-on' : ''"
					:aria-label="`Add a step at place ${item.at + 1}`"
					:data-add="item.at"
					:disabled="busy"
					@click="emit('add', item.at)"
				>
					<FeatherIcon name="plus" class="size-3.5" />
				</button>
			</div>
			<template v-if="item.when">
				<div class="tag" :title="item.when" :data-when-tag="item.index + 1">
					<FeatherIcon name="filter" class="size-3 shrink-0" />
					<span class="truncate leading-5">{{ item.when }}</span>
				</div>
				<div class="line-short" />
			</template>
			<div v-if="item.kind === 'end'" class="end">Done</div>
			<div v-else class="relative">
				<span v-if="item.stage !== items[n - 1]?.stage" class="stage">{{
					item.stage
				}}</span>
				<FlowBlock
					v-if="item.kind === 'ask'"
					data-ask
					icon="shield"
					:title="asks || works ? 'Asks you first' : 'Runs by itself'"
					:line="
						asks
							? telegramToo
								? 'On Jarvis and Telegram'
								: 'Only on Jarvis'
							: works
							? 'Only for changes an agent makes'
							: 'It makes its changes without asking'
					"
					:active="selected === 'ask'"
					@click="emit('select', 'ask')"
				/>
				<FlowBlock
					v-else
					:data-step="item.index + 1"
					:icon="typeOf(item.step).icon"
					:title="stepName(steps, item.index)"
					:line="problems[item.index + 1] || blockLine(item.step, lists)"
					:filter="item.filter"
					:active="selected === item.step.key"
					:bad="!!problems[item.index + 1]"
					@click="emit('select', item.step.key)"
				/>
			</div>
		</template>
		<Button
			v-if="!steps.length"
			class="mt-4"
			iconLeft="plus"
			label="Add the first step"
			data-first
			:disabled="busy"
			@click="emit('add', 0)"
		/>
	</div>
</template>

<script setup>
// The routine as one line of blocks: how it starts, each step, "Asks you first" before the first
// change, and Done. A + sits on the line where a step may go in.
import { computed, inject } from "vue";
import { Button, FeatherIcon } from "frappe-ui";
import FlowBlock from "./FlowBlock.vue";
import { conditionFields, ROUTINE_FORM } from "./useRoutineForm";
import {
	agentWorks,
	alwaysAsks,
	askPlace,
	blockLine,
	filterLine,
	startType,
	stepName,
	sourceKey,
	typeOf,
	whenKind,
	whenLine,
} from "@/lib/routineBuilder";

const props = defineProps({
	steps: { type: Array, required: true },
	start: { type: Object, required: true },
	lists: { type: Object, default: null },
	askFirst: { type: Boolean, default: false },
	// it asks on Telegram too: the switch is on and the agent's bot can ask there
	telegramToo: { type: Boolean, default: false },
	selected: { type: String, default: "" },
	picking: { type: Number, default: -1 },
	problems: { type: Object, default: () => ({}) },
	busy: { type: Boolean, default: false },
});
const emit = defineEmits(["start", "add", "select"]);

const form = inject(ROUTINE_FORM);
function whenOf(step, index) {
	if (whenKind(step) === "always") return "";
	const { data } = conditionFields(form, index, step.params[sourceKey(step)], false);
	return whenLine(props.steps, index, data);
}

function filterOf(step) {
	const { doctype, filters, report } = step.params;
	if (step.step === "erp.report")
		return filterLine(step, report && form.reports.settings(report)?.data?.filters);
	const known = doctype && filters ? form.fieldsOf(doctype) : null;
	return filterLine(step, known?.data?.conditions);
}

const STAGES = {
	read: "Reads and thinks",
	think: "Reads and thinks",
	tell: "Tells you",
	change: "Makes changes",
};
const stageOf = (s) => (s.step.startsWith("agent.") ? "Asks an agent" : STAGES[typeOf(s).group]);
const startLook = computed(() => startType(props.start.kind));
const asks = computed(() => props.askFirst || alwaysAsks(props.steps));
const works = computed(() => agentWorks(props.steps));
const items = computed(() => {
	const out = [];
	const place = askPlace(props.steps);
	props.steps.forEach((step, index) => {
		const first = index === place;
		if (first) out.push({ key: "ask", kind: "ask", stage: "Asks", at: index });
		out.push({
			key: step.key,
			kind: "step",
			stage: stageOf(step),
			step,
			index,
			when: whenOf(step, index),
			filter: filterOf(step),
			at: first ? null : index,
		});
	});
	const last = place === props.steps.length && place > 0;
	if (last) out.push({ key: "ask", kind: "ask", stage: "Asks", at: place });
	if (props.steps.length)
		out.push({ key: "end", kind: "end", stage: "", at: last ? null : props.steps.length });
	return out;
});
</script>

<style scoped>
/* line = 64 / 1.618 = 40 */
.line {
	@apply relative flex h-10 w-px items-center justify-center bg-surface-gray-4;
}
/* label = 40 / 1.618 = 24, its line = 24 / 1.618 = 16, at most as wide as a block */
.tag {
	@apply flex h-6 max-w-[328px] items-center gap-1.5 rounded-full border border-outline-gray-2 bg-surface-white px-2.5 text-sm text-ink-gray-7;
}
.line-short {
	@apply h-4 w-px bg-surface-gray-4;
}
.plus {
	@apply absolute flex size-6 items-center justify-center rounded-full border border-outline-gray-2 bg-surface-white text-ink-gray-7 hover:border-outline-gray-4;
}
.plus-on {
	@apply border-outline-gray-5 bg-surface-gray-7 text-ink-white;
}
.stage {
	@apply absolute right-full top-6 mr-4 hidden w-32 text-right text-sm text-ink-gray-6 xl:block;
}
.end {
	@apply rounded-full border border-outline-gray-2 bg-surface-white px-3 py-1 text-sm text-ink-gray-7;
}
</style>
