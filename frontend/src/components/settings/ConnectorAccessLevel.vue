<template>
	<div class="flex flex-col gap-1.5" data-access-level>
		<FormControl
			type="select"
			size="sm"
			label="Access to ask for"
			:options="options"
			:modelValue="modelValue"
			:disabled="disabled"
			@update:modelValue="(key) => key !== modelValue && $emit('change', key)"
		/>
		<p class="text-xs leading-snug text-ink-gray-5">
			Each person gets this when they sign in. {{ agentName }} can only use what they allow
			on the provider's page.
		</p>
	</div>
</template>

<script setup>
// The admin's choice of what a sign-in asks the provider for (scope_access levels).
// The parent saves it; the picker only reports the choice.
import { computed } from "vue";
import { FormControl } from "frappe-ui";

const props = defineProps({
	// [{key, label}] from the row's access_levels.
	levels: { type: Array, required: true },
	// The row's current level key; "" when its scopes match no level.
	modelValue: { type: String, default: "" },
	disabled: { type: Boolean, default: false },
	agentName: { type: String, default: "Jarvis" },
});
defineEmits(["change"]);

const options = computed(() => {
	const list = props.levels.map((level) => ({ label: level.label, value: level.key }));
	// A row set up outside these levels still shows what it asks for today.
	return props.modelValue ? list : [{ label: "Custom", value: "" }, ...list];
});
</script>
