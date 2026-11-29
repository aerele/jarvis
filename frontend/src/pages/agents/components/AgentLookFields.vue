<template>
	<div class="flex items-end gap-3">
		<AgentAvatar :avatar="{ shape: shapeValue, color: colorValue }" size="lg" />
		<FormControl
			class="min-w-0 flex-1"
			type="select"
			label="Shape"
			:disabled="disabled"
			:options="AVATAR_SHAPES"
			:modelValue="shapeValue"
			@update:modelValue="(v) => emit('update:shape', v)"
		/>
		<FormControl
			class="min-w-0 flex-1"
			type="select"
			label="Colour"
			:disabled="disabled"
			:options="AVATAR_COLORS"
			:modelValue="colorValue"
			@update:modelValue="(v) => emit('update:color', v)"
		/>
	</div>
</template>

<script setup>
// The look of an agent: a live avatar preview, the tile shape and the colour (8 presets).
// Shared by the create wizard and the agent settings.
import { computed } from "vue";
import { FormControl } from "frappe-ui";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import AgentAvatar from "./AgentAvatar.vue";

const props = defineProps({
	shape: { type: String, default: "" },
	color: { type: String, default: "" },
	disabled: { type: Boolean, default: false },
});
const emit = defineEmits(["update:shape", "update:color"]);

const shapeValue = computed(() => props.shape || AVATAR_SHAPES[0].value);
const colorValue = computed(() => props.color || AVATAR_COLORS[0].value);
</script>
