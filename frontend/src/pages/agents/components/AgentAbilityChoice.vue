<template>
	<div class="flex flex-col gap-2" data-ability-choice>
		<div class="flex flex-wrap gap-2">
			<Button
				v-for="o in ABILITY_OPTIONS"
				:key="o.value"
				:label="o.label"
				:variant="modelValue === o.value ? 'solid' : 'subtle'"
				:disabled="disabled"
				:aria-pressed="modelValue === o.value ? 'true' : 'false'"
				:data-ability="o.value"
				@click="emit('update:modelValue', o.value)"
			/>
		</div>
		<div v-if="modelValue === 'custom'" class="flex items-center gap-2">
			<Badge variant="subtle" theme="gray" label="Custom" />
			<p class="text-p-sm text-ink-gray-6">This agent has a custom set of abilities.</p>
		</div>
		<ul
			v-if="lines.length"
			data-ability-lines
			class="list-inside list-disc text-p-sm text-ink-gray-6"
		>
			<li v-for="(line, i) in lines" :key="i">{{ line }}</li>
		</ul>
		<ul
			v-else-if="chosen && chosen.lines"
			data-ability-lines
			class="list-inside list-disc text-p-sm text-ink-gray-6"
		>
			<li v-for="(line, i) in chosen.lines" :key="i">{{ line }}</li>
		</ul>
	</div>
</template>

<script setup>
// "What it may do": two choices, Read only or Can make changes. The agent's own plain lines
// (`abilities` of the AgentDTO) show under the choice. A custom set shows a Badge and still
// lets the person pick one of the two.
import { computed } from "vue";
import { Badge, Button } from "frappe-ui";
import { ABILITY_OPTIONS } from "@/lib/agentAbility";

const props = defineProps({
	modelValue: { type: String, default: "read" },
	abilities: { type: Array, default: () => [] },
	disabled: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue"]);

const chosen = computed(() => ABILITY_OPTIONS.find((o) => o.value === props.modelValue));
const lines = computed(() => (props.abilities || []).filter(Boolean));
// With no lines from the agent (the create wizard), the chosen option's own short list shows.
</script>
