<template>
	<div class="flex flex-col gap-4" data-start-schedule>
		<div v-if="custom" class="flex flex-col gap-1" data-schedule-custom>
			<p class="text-p-base text-ink-gray-9">{{ custom.text }}</p>
			<p class="text-p-sm text-ink-gray-5">
				This schedule was set another way. Pick a new one to change it.
			</p>
		</div>
		<div>
			<label class="mb-1.5 block text-xs text-ink-gray-5">Repeat</label>
			<Select
				data-sched-repeat
				:modelValue="model.repeat"
				:options="REPEATS"
				@update:modelValue="(v) => patch({ repeat: v, touched: true })"
			/>
		</div>
		<div v-if="model.repeat === 'weekly'" data-sched-days>
			<label class="mb-1.5 block text-xs text-ink-gray-5">Days</label>
			<div class="flex flex-wrap gap-x-4 gap-y-2">
				<Checkbox
					v-for="d in DAYS"
					:key="d"
					:label="d"
					:modelValue="model.days.includes(d)"
					@update:modelValue="(on) => toggleDay(d, on)"
				/>
			</div>
		</div>
		<div v-if="model.repeat === 'monthly'">
			<label class="mb-1.5 block text-xs text-ink-gray-5">Day of the month</label>
			<TextInput
				data-sched-dom
				type="number"
				min="1"
				max="31"
				:modelValue="model.dom"
				@update:modelValue="(v) => patch({ dom: v })"
			/>
			<p
				v-if="Number(model.dom) >= 29"
				class="mt-1.5 text-p-sm text-ink-gray-5"
				data-sched-dom-note
			>
				Months with fewer days are skipped.
			</p>
		</div>
		<div>
			<label class="mb-1.5 block text-xs text-ink-gray-5">Time</label>
			<TextInput
				data-sched-time
				type="time"
				:modelValue="model.time"
				@update:modelValue="(v) => patch({ time: v, touched: true })"
			/>
		</div>
		<div class="flex flex-col gap-2">
			<Checkbox
				data-sched-skip
				label="Skip holidays"
				:modelValue="model.skip"
				@update:modelValue="(on) => patch({ skip: !!on })"
			/>
			<div v-if="model.skip" data-sched-holiday>
				<Combobox
					:options="holidayOptions"
					:loading="holidays.loading.value"
					:modelValue="model.holiday || null"
					placeholder="Pick a holiday list"
					emptyText="No holiday lists yet."
					open-on-focus
					@focus="holidays.prime"
					@update:query="holidays.onQuery"
					@update:modelValue="(v) => patch({ holiday: v ? String(v) : '' })"
				/>
			</div>
		</div>
		<p class="text-p-sm text-ink-gray-5" data-sched-zone>Time zone: {{ zone }}</p>
	</div>
</template>

<script setup>
// A simple schedule: Repeat, days or day of the month, Time, skip holidays. The time zone is
// shown, not edited, in this slice. Days are seven Checkboxes: the macros editor's chips are
// hand-made, and no frappe-ui component picks several week days.
import { computed, onBeforeUnmount, watch } from "vue";
import { Checkbox, Combobox, Select, TextInput } from "frappe-ui";
import { searchLink } from "@/api";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { DAYS, REPEATS } from "@/lib/startControls";

const props = defineProps({
	model: { type: Object, required: true },
	custom: { type: Object, default: null },
	zone: { type: String, default: "" },
});
const emit = defineEmits(["update:model"]);

const patch = (p) => emit("update:model", { ...props.model, ...p });
function toggleDay(day, on) {
	const set = new Set(props.model.days);
	if (on) set.add(day);
	else set.delete(day);
	patch({ days: DAYS.filter((d) => set.has(d)), touched: true });
}

const holidays = useLinkSearch((q) => searchLink("Holiday List", q, 20), {
	mapper: (rows) => (rows || []).map((x) => ({ label: x.value, value: x.value })),
});
const holidayOptions = computed(() => {
	const rows = holidays.options.value;
	const v = props.model.holiday;
	return v && !rows.some((r) => r.value === v) ? [{ label: v, value: v }, ...rows] : rows;
});
// The list loads when "Skip holidays" is ticked, so the picker opens with choices.
watch(
	() => props.model.skip,
	(on) => on && holidays.prime(),
	{ immediate: true }
);
onBeforeUnmount(() => holidays.cleanup());
</script>
