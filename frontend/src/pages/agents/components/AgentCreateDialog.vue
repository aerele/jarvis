<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'New agent', size: 'sm' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="flex flex-col gap-4">
				<FormControl
					type="text"
					label="Name"
					placeholder="e.g. Overdue invoices"
					:modelValue="name"
					@update:modelValue="(v) => (name = v)"
					@keydown.enter="submit"
				/>
				<div class="flex items-end gap-3">
					<AgentAvatar :avatar="{ shape, color }" size="lg" />
					<FormControl
						class="min-w-0 flex-1"
						type="select"
						label="Shape"
						:options="AVATAR_SHAPES"
						:modelValue="shape"
						@update:modelValue="(v) => (shape = v)"
					/>
					<FormControl
						class="min-w-0 flex-1"
						type="select"
						label="Colour"
						:options="AVATAR_COLORS"
						:modelValue="color"
						@update:modelValue="(v) => (color = v)"
					/>
				</div>
				<ErrorMessage :message="error" />
			</div>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Cancel" @click="emit('update:modelValue', false)" />
				<Button variant="solid" label="Create" :loading="saving" @click="submit" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Create dialog: a name and the look of the avatar (tile shape and colour). Everything else happens in the chat.
import { ref, watch } from "vue";
import { Button, Dialog, ErrorMessage, FormControl } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import { errMessage } from "@/lib/errors";
import AgentAvatar from "./AgentAvatar.vue";

const props = defineProps({ modelValue: { type: Boolean, default: false } });
const emit = defineEmits(["update:modelValue", "created"]);

const name = ref("");
const shape = ref(AVATAR_SHAPES[0].value);
const color = ref(AVATAR_COLORS[0].value);
const saving = ref(false);
const error = ref("");

watch(
	() => props.modelValue,
	(open) => {
		if (!open) return;
		name.value = "";
		shape.value = AVATAR_SHAPES[0].value;
		color.value = AVATAR_COLORS[0].value;
		error.value = "";
	}
);

async function submit() {
	const agent_name = name.value.trim();
	if (!agent_name) {
		error.value = "Give your agent a name.";
		return;
	}
	saving.value = true;
	error.value = "";
	try {
		const agent = await api.createAgent({
			agent_name,
			avatar_shape: shape.value,
			avatar_color: color.value,
		});
		emit("created", agent);
		emit("update:modelValue", false);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		saving.value = false;
	}
}
</script>
