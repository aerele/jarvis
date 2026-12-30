<template>
	<div
		role="progressbar"
		:aria-label="ariaLabel"
		:aria-valuetext="ariaValuetext || undefined"
		aria-valuemin="0"
		aria-valuemax="100"
		:aria-valuenow="value"
	>
		<Progress aria-hidden="true" size="md" :value="value" :class="fillClass" />
	</div>
</template>

<script setup>
import { computed } from "vue";
import { Progress } from "frappe-ui";
import { capacityStatus } from "@/utils/usageAnalytics";

// frappe-ui's Progress has no accessible name and no colour option, so the element around it
// carries the name and value, and the fill turns amber or red near the limit.
const props = defineProps({
	usedPct: { type: Number, default: 0 },
	ariaLabel: { type: String, required: true },
	ariaValuetext: { type: String, default: "" },
});

const value = computed(() => {
	const n = Number(props.usedPct);
	if (!Number.isFinite(n)) return 0;
	return Math.max(0, Math.min(100, Math.round(n * 10) / 10));
});

const fillClass = computed(() => {
	const status = capacityStatus(props.usedPct);
	if (status === "exhausted" || status === "critical")
		return "[&_[role=progressbar]>div]:bg-surface-red-5";
	if (status === "warning") return "[&_[role=progressbar]>div]:bg-surface-amber-3";
	return "";
});
</script>
