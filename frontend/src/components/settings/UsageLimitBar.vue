<template>
	<div
		class="h-1.5 overflow-hidden rounded-full bg-surface-gray-3"
		role="progressbar"
		:aria-label="ariaLabel"
		:aria-valuetext="ariaValuetext || undefined"
		aria-valuemin="0"
		aria-valuemax="100"
		:aria-valuenow="barWidth"
	>
		<div
			class="h-full rounded-full motion-safe:transition-[width] motion-safe:duration-200"
			:class="fillClass"
			:style="{ width: `${barWidth}%` }"
		/>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { capacityStatus } from "@/utils/usageAnalytics";

const props = defineProps({
	usedPct: { type: Number, default: 0 },
	ariaLabel: { type: String, required: true },
	ariaValuetext: { type: String, default: "" },
});

const barWidth = computed(() => {
	const n = Number(props.usedPct);
	if (!Number.isFinite(n)) return 0;
	return Math.max(0, Math.min(100, Math.round(n * 10) / 10));
});

const fillClass = computed(() => {
	const status = capacityStatus(props.usedPct);
	if (status === "exhausted" || status === "critical") return "bg-surface-red-5";
	if (status === "warning") return "bg-surface-amber-3";
	return "bg-surface-gray-7";
});
</script>
