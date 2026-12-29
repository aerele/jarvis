<template>
	<div
		class="flex flex-col items-center gap-1 rounded-lg border border-outline-gray-1 px-4 py-6 text-center"
	>
		<FeatherIcon name="alert-triangle" class="size-7.5 text-ink-gray-5" aria-hidden="true" />
		<div class="flex flex-col items-center gap-1" role="status">
			<span class="mt-2 text-lg font-medium text-ink-gray-8">{{ title }}</span>
			<span class="text-p-base text-ink-gray-6">{{ description }}</span>
		</div>
		<Button class="mt-3" label="Retry" iconLeft="refresh-cw" @click="$emit('retry')" />
	</div>
</template>

<script setup>
import { Button, FeatherIcon } from "frappe-ui";

defineProps({
	title: { type: String, required: true },
	description: { type: String, required: true },
});
defineEmits(["retry"]);
</script>
