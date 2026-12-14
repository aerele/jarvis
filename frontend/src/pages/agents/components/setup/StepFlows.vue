<template>
	<div class="flex flex-col gap-4" data-step="flows">
		<p v-if="!parts.length" class="text-p-base text-ink-gray-7">
			No work parts are picked. Go back and pick at least one.
		</p>
		<div v-for="p in parts" :key="p.work_part" class="rounded-xl bg-surface-gray-2 p-4">
			<div class="mb-2 text-base font-medium text-ink-gray-9">{{ p.title }}</div>
			<div
				v-for="t in p.transitions"
				:key="t.key"
				class="flex flex-col gap-2 border-t border-outline-gray-1 py-3 first:border-t-0"
			>
				<div class="flex flex-wrap items-center gap-2 text-p-base text-ink-gray-9">
					<span>{{ t.state }}</span>
					<FeatherIcon name="arrow-right" class="size-3 text-ink-gray-6" />
					<span>{{ t.action }}</span>
					<FeatherIcon name="arrow-right" class="size-3 text-ink-gray-6" />
					<span>{{ t.next_state }}</span>
					<Badge
						v-if="t.readiness && t.readiness !== 'ready'"
						theme="orange"
						label="helps in chat only"
					/>
				</div>
				<div class="grid grid-cols-3 gap-2">
					<FormControl
						type="select"
						label="The agent may"
						:options="MAY"
						:modelValue="draft[t.key].agent_may"
						@update:modelValue="(v) => (draft[t.key].agent_may = v)"
					/>
					<FormControl
						type="text"
						label="Who approves"
						:modelValue="draft[t.key].approver"
						@update:modelValue="(v) => (draft[t.key].approver = v)"
					/>
					<FormControl
						type="text"
						label="Only when"
						:modelValue="draft[t.key].condition"
						@update:modelValue="(v) => (draft[t.key].condition = v)"
					/>
				</div>
			</div>
		</div>
		<div v-if="parts.length">
			<Button variant="solid" label="Save and continue" :loading="busy" @click="save" />
		</div>
	</div>
</template>

<script setup>
import { computed, reactive, watch } from "vue";
import { Badge, Button, FeatherIcon, FormControl } from "frappe-ui";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["save"]);

const MAY = [
	{ label: "Never do this", value: "never" },
	{ label: "Ask first", value: "ask" },
	{ label: "Prepare it", value: "prepare" },
];
const parts = computed(() => (props.setup.parts || []).filter((p) => p.included));
// one editable row per transition key, filled from the server view
const draft = reactive({});
watch(
	parts,
	(rows) =>
		rows.forEach((p) =>
			p.transitions.forEach((t) => {
				draft[t.key] = { agent_may: t.agent_may, approver: t.approver, condition: t.condition };
			})
		),
	{ immediate: true }
);

function save() {
	emit(
		"save",
		parts.value.map((p) => ({
			work_part: p.work_part,
			transitions: p.transitions.map((t) => ({ key: t.key, ...draft[t.key] })),
		}))
	);
}
</script>
