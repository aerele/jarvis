<template>
	<div class="flex flex-col gap-4" data-loading>
		<div class="flex items-center gap-2 text-p-base text-ink-gray-7">
			<LoadingIndicator class="size-4" />
			<span>{{ text }}</span>
		</div>
		<div
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
			aria-hidden="true"
		>
			<div v-for="n in 3" :key="n" class="flex items-center gap-3 px-4 py-3">
				<span class="size-8 shrink-0 animate-pulse rounded-full bg-surface-gray-3" />
				<span class="flex flex-1 flex-col gap-1.5">
					<span class="h-3 w-1/3 animate-pulse rounded bg-surface-gray-3" />
					<span class="h-3 w-1/2 animate-pulse rounded bg-surface-gray-3" />
				</span>
			</div>
		</div>
	</div>
</template>

<script setup>
// The About you layout while it loads: one plain line and grey rows that pulse, then the real rows.
import { LoadingIndicator } from "frappe-ui";

defineProps({ text: { type: String, default: "Reading your work from the last 90 days..." } });
</script>
