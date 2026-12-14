<template>
	<div class="flex flex-col gap-4" data-step="day">
		<FormControl
			type="textarea"
			label="Your day"
			:rows="5"
			placeholder="Describe what you do in a normal day or week."
			:modelValue="text"
			@update:modelValue="(v) => (text = v)"
		/>
		<div>
			<Button label="Find my work parts" :loading="busy" @click="emit('propose', text)" />
		</div>
		<div v-if="parts.length" class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
			<div v-for="p in parts" :key="p.work_part" class="flex items-center gap-3 px-4 py-3">
				<FormControl
					type="checkbox"
					:modelValue="!!included[p.work_part]"
					@update:modelValue="(v) => (included[p.work_part] = !!v)"
				/>
				<span class="min-w-0 flex-1 text-base text-ink-gray-9">{{ p.title }}</span>
				<Badge v-if="p.status === 'not_backed'" theme="gray" label="no records yet" />
				<span v-else class="text-p-sm text-ink-gray-7">
					made {{ (p.evidence && p.evidence.made) || 0 }} in 90 days
				</span>
			</div>
		</div>
		<div v-if="parts.length">
			<Button variant="solid" label="Next" :loading="busy" @click="next" />
		</div>
	</div>
</template>

<script setup>
import { computed, reactive, ref, watch } from "vue";
import { Badge, Button, FormControl } from "frappe-ui";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["propose", "next"]);

const text = ref(props.setup.day_text || "");
const parts = computed(() => props.setup.parts || []);
const included = reactive({});
watch(
	parts,
	(rows) => rows.forEach((p) => (included[p.work_part] = p.included)),
	{ immediate: true }
);

function next() {
	emit(
		"next",
		parts.value.map((p) => ({ work_part: p.work_part, included: !!included[p.work_part] }))
	);
}
</script>
