<template>
	<!-- frappe-ui's confirmDialog only has a Confirm button, so a delete asks in a Dialog with Cancel and Delete. -->
	<Dialog
		:modelValue="modelValue"
		:options="{ title, size: 'sm' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<p class="whitespace-pre-line text-p-base text-ink-gray-6">{{ message }}</p>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Cancel" @click="emit('update:modelValue', false)" />
				<Button
					variant="solid"
					:theme="theme"
					:label="confirmLabel"
					:loading="loading"
					data-confirm
					@click="emit('confirm')"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// A confirm with Cancel and one action button, for the agent page's deletes.
import { Button, Dialog } from "frappe-ui";

defineProps({
	modelValue: { type: Boolean, default: false },
	title: { type: String, default: "" },
	message: { type: String, default: "" },
	confirmLabel: { type: String, default: "Delete" },
	theme: { type: String, default: "red" },
	loading: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue", "confirm"]);
</script>
