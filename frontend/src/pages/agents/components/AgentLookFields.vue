<template>
	<div class="flex flex-col items-center gap-4">
		<AgentAvatar
			v-if="preview"
			data-look-preview
			:avatar="{ shape: shapeValue, color }"
			size="xl"
		/>
		<!-- The caller's own field (the name in the create wizard), right under the preview. -->
		<div v-if="$slots.default" class="w-full"><slot /></div>
		<div
			class="flex w-full flex-col items-center gap-4"
			:class="card ? 'rounded-xl bg-surface-gray-2 p-4' : ''"
		>
			<div role="group" aria-label="Shape" data-shapes class="flex items-center gap-2">
				<Button
					v-for="s in AVATAR_SHAPES"
					:key="s.value"
					class="!size-12 !p-0"
					:variant="s.value === shapeValue ? 'outline' : 'ghost'"
					:disabled="disabled"
					:aria-label="s.label"
					:aria-pressed="s.value === shapeValue ? 'true' : 'false'"
					:data-shape="s.value"
					@click="emit('update:shape', s.value)"
				>
					<AgentAvatar :avatar="{ shape: s.value, color }" size="md" />
				</Button>
			</div>
			<div
				role="group"
				aria-label="Colour"
				data-colors
				class="flex flex-wrap items-center justify-center gap-3"
			>
				<Button
					v-for="c in AVATAR_COLORS"
					:key="c.value"
					class="!size-7 !min-w-0 !rounded-full !p-0 hover:!opacity-90"
					:class="
						color && c.value === color
							? 'ring-2 ring-ink-gray-7 ring-offset-2 ring-offset-surface-white'
							: ''
					"
					:style="{ backgroundColor: c.value }"
					variant="ghost"
					:disabled="disabled"
					:aria-label="c.label"
					:aria-pressed="color && c.value === color ? 'true' : 'false'"
					:data-color="c.value"
					@click="emit('update:color', c.value)"
				/>
			</div>
		</div>
	</div>
</template>

<script setup>
// The look of an agent: a large live avatar preview, four shape tiles and the 8 preset colours
// as round swatches, all direct choices (no dropdown). The default slot sits between the
// preview and the choices (the create wizard puts the name there). Shared by the create wizard
// and the agent settings; `disabled` is the read-only view of a shared person.
import { computed } from "vue";
import { Button } from "frappe-ui";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import AgentAvatar from "./AgentAvatar.vue";

const props = defineProps({
	shape: { type: String, default: "" },
	color: { type: String, default: "" },
	disabled: { type: Boolean, default: false },
	// false: the caller shows the face itself (the create wizard's head)
	preview: { type: Boolean, default: true },
	// true: shapes and colours sit in a grey card
	card: { type: Boolean, default: false },
});
const emit = defineEmits(["update:shape", "update:color"]);

const shapeValue = computed(() => props.shape || AVATAR_SHAPES[0].value);
// No stored colour: the neutral avatar and no swatch picked (the wizard always starts with one).
</script>
