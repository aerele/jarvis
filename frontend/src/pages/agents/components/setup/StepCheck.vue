<template>
	<div class="flex flex-col gap-4" data-step="check">
		<div><Button label="Run the check" :loading="busy" @click="emit('check')" /></div>
		<template v-if="gate">
			<div class="rounded-xl bg-surface-gray-2">
				<div v-for="c in hard" :key="c.id" class="flex items-center gap-3 px-4 py-3">
					<FeatherIcon :name="c.ok ? 'check' : 'x'" class="size-4 shrink-0" :class="c.ok ? 'text-ink-green-3' : 'text-ink-red-3'" />
					<span class="min-w-0 flex-1 text-base text-ink-gray-9">{{ c.words }}</span>
					<Badge v-if="!c.ok" theme="red" label="Blocks" />
				</div>
				<div v-for="c in fix" :key="c.id || c.words || c" class="flex items-center gap-3 px-4 py-3">
					<FeatherIcon name="info" class="size-4 shrink-0 text-ink-gray-7" />
					<span class="min-w-0 flex-1 text-base text-ink-gray-9">{{ c.words || c }}</span>
					<Badge theme="blue" label="Fixed claim" />
				</div>
			</div>
			<div>
				<Button variant="solid" label="Create agent" :disabled="!gate.passed" :loading="busy" @click="emit('create')" />
			</div>
		</template>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["check", "create"]);

const gate = computed(() => (props.setup.gate && "passed" in props.setup.gate ? props.setup.gate : null));
const hard = computed(() => (gate.value && gate.value.hard) || []);
const fix = computed(() => (gate.value && gate.value.fix) || []);
</script>
