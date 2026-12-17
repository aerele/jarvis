<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: detail ? detail.stack_name : 'Browse stacks', size: '3xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<StackBrowser
				:active="modelValue"
				:agent="agent"
				:pins="pins"
				:maxPins="maxPins"
				@pins="(v) => emit('pins', v)"
				@detail="(d) => (detail = d)"
			/>
		</template>
	</Dialog>
</template>

<script setup>
// Browse stacks for ONE agent, in a dialog: opened from the agent settings Abilities tab (owner
// only) with that agent fixed. The body is StackBrowser, shared with the Stacks tab of the
// Marketplace pane, where an "Add to" picker chooses the agent.
import { ref, watch } from "vue";
import { Dialog } from "frappe-ui";
import StackBrowser from "@/pages/agents/components/StackBrowser.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	agent: { type: Object, required: true },
	// The agent's pins (agent.stacks), for the "Added" badge and the cap.
	pins: { type: Array, default: () => [] },
	maxPins: { type: Number, default: 6 },
});
const emit = defineEmits(["update:modelValue", "pins"]);

const detail = ref(null);
watch(
	() => props.modelValue,
	(open) => open && (detail.value = null),
);
</script>
