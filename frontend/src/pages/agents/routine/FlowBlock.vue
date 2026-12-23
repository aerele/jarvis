<template>
	<button
		type="button"
		class="flex h-16 w-[328px] items-center gap-3 rounded-lg border bg-surface-white px-3 text-left"
		:class="
			bad
				? 'border-outline-red-3 ring-1 ring-outline-red-3'
				: active
				? 'border-outline-gray-5 ring-1 ring-outline-gray-5'
				: 'border-outline-gray-2 hover:border-outline-gray-3'
		"
		:aria-pressed="active"
	>
		<span
			class="flex size-10 shrink-0 items-center justify-center rounded-lg bg-surface-gray-2"
		>
			<FeatherIcon :name="icon" class="size-5 text-ink-gray-7" />
		</span>
		<span class="min-w-0 flex-1">
			<span class="block truncate text-base font-medium text-ink-gray-9">{{ title }}</span>
			<span
				class="mt-1 block truncate text-sm"
				:class="bad ? 'text-ink-red-4' : 'text-ink-gray-6'"
				>{{ line }}</span
			>
		</span>
		<FeatherIcon v-if="bad" name="alert-circle" class="size-4 shrink-0 text-ink-red-4" />
	</button>
</template>

<script setup>
// One block of the flow. Sizes (1.618, 8 px grid): 864 / 2.618 = 330, so 328 wide; the 40 px icon
// tile x 1.618 = 65, so 64 high.
import { FeatherIcon } from "frappe-ui";

defineProps({
	icon: { type: String, required: true },
	title: { type: String, required: true },
	line: { type: String, default: "" },
	active: { type: Boolean, default: false },
	bad: { type: Boolean, default: false },
});
</script>
