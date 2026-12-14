<template>
	<div class="flex flex-col gap-3" data-step="read-you">
		<p class="text-p-base text-ink-gray-7">
			Jarvis looks at your role and the records you made in the last 90 days.
		</p>
		<div v-if="looked" class="rounded-xl bg-surface-gray-2 p-4 text-base text-ink-gray-9">
			<div v-if="employee.name">{{ employee.name }}</div>
			<div class="text-p-sm text-ink-gray-7">
				{{ [employee.designation, employee.department].filter(Boolean).join(", ") }}
			</div>
			<div v-if="managers.length" class="mt-2 text-p-sm text-ink-gray-7">
				Your manager: {{ managers.map((m) => m.name || m).join(", ") }}
			</div>
		</div>
		<ul v-if="counts.length" class="flex flex-col gap-1 text-p-base text-ink-gray-8">
			<li v-for="c in counts" :key="c.doctype">
				{{ c.doctype }}: made {{ c.made }} in 90 days
			</li>
		</ul>
		<div>
			<Button
				variant="solid"
				:label="looked ? 'Look again' : 'Look at my work'"
				:loading="busy"
				@click="emit('read')"
			/>
		</div>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { Button } from "frappe-ui";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["read"]);

const profile = computed(() => props.setup.profile || {});
const employee = computed(() => profile.value.employee || {});
const managers = computed(() => profile.value.managers || []);
const looked = computed(() => !!profile.value.looked_up_at);
const counts = computed(() =>
	(props.setup.parts || [])
		.filter((p) => p.evidence && p.evidence.made)
		.map((p) => ({ doctype: p.doctype, made: p.evidence.made }))
);
</script>
