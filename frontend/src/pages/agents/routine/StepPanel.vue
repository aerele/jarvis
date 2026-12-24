<template>
	<div class="flex flex-col" data-step-panel>
		<div class="flex items-center gap-3 border-b px-6 py-4">
			<span
				class="flex size-10 shrink-0 items-center justify-center rounded-lg bg-surface-gray-2"
			>
				<FeatherIcon :name="type.icon" class="size-5 text-ink-gray-7" />
			</span>
			<div class="min-w-0 flex-1">
				<h2 class="truncate text-lg font-semibold text-ink-gray-9">
					{{ step.label || type.label }}
				</h2>
				<p class="mt-1 text-sm text-ink-gray-6">Step {{ index + 1 }} · {{ type.label }}</p>
			</div>
			<Button
				v-if="!busy"
				variant="ghost"
				icon="trash-2"
				label="Delete step"
				data-delete-step
				@click="emit('remove')"
			/>
			<Button variant="ghost" icon="x" label="Close" @click="emit('close')" />
		</div>
		<fieldset class="flex min-w-0 flex-col gap-4 p-6" :disabled="busy">
			<div
				v-if="problem"
				class="rounded-lg bg-surface-red-1 p-3 text-p-base text-ink-red-4"
				data-problem
			>
				{{ problem }}
			</div>
			<FormRow label="Name">
				<TextInput
					data-step-name
					:placeholder="type.label"
					:modelValue="step.label"
					@update:modelValue="(label) => emit('update', { ...step, label })"
				/>
			</FormRow>
			<component
				:is="form"
				v-if="form"
				:step="step"
				:index="index"
				@update="(s) => emit('update', s)"
				@ready="(ok) => emit('ready', ok)"
				@write="(w) => emit('write', w)"
			/>
			<p v-else class="text-p-base text-ink-gray-7">
				This step has no form here yet. Change it in the chat. Saving here keeps it.
			</p>
		</fieldset>
	</div>
</template>

<script setup>
// The settings of one step: its name, then the form of its type.
import { computed } from "vue";
import { Button, FeatherIcon, TextInput } from "frappe-ui";
import FormChange from "./FormChange.vue";
import FormRead from "./FormRead.vue";
import FormReport from "./FormReport.vue";
import FormRow from "./FormRow.vue";
import FormTell from "./FormTell.vue";
import FormThink from "./FormThink.vue";
import { STEP_TYPES, typeOf } from "@/lib/routineBuilder";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
	problem: { type: String, default: "" },
	busy: { type: Boolean, default: false },
});
const emit = defineEmits(["update", "remove", "close", "ready", "write"]);
const FORMS = { read: FormRead, think: FormThink, tell: FormTell, change: FormChange };
const type = computed(() => typeOf(props.step));
const form = computed(() =>
	props.step.step === "erp.report"
		? FormReport
		: STEP_TYPES[props.step.step]
		? FORMS[type.value.group]
		: null
);
</script>

<style scoped>
/* the shared value control sizes a Select to its text; here it fills its row */
:deep([data-row-value] button[role="combobox"]) {
	width: 100%;
}
</style>
