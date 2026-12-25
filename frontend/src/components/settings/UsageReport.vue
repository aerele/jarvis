<template>
	<div class="flex min-w-0 flex-col gap-4">
		<dl
			v-if="hasActivity"
			class="grid divide-y divide-outline-gray-1 rounded-lg border border-outline-gray-1 sm:divide-x sm:divide-y-0"
			:class="summaryGridClass"
			aria-label="Usage summary"
		>
			<div
				v-for="stat in stats"
				:key="stat.label"
				class="flex min-w-0 items-baseline justify-between gap-2 px-3 py-1.5 sm:block sm:py-2"
			>
				<dt class="text-xs text-ink-gray-6">{{ stat.label }}</dt>
				<dd class="min-w-0 break-words text-right sm:mt-0.5 sm:text-left">
					<div class="text-sm font-semibold leading-tight tabular-nums text-ink-gray-9">
						{{ stat.value }}
					</div>
					<div v-if="stat.note" class="mt-0.5 text-xs text-ink-gray-6">
						{{ stat.note }}
					</div>
				</dd>
			</div>
		</dl>

		<section
			class="min-w-0 rounded-lg border border-outline-gray-1 bg-surface-white px-3 py-3 sm:px-4"
			:aria-label="trendTitle"
		>
			<h3 class="text-base font-semibold text-ink-gray-9">{{ trendTitle }}</h3>
			<div v-if="!hasActivity" class="mt-3 text-xs text-ink-gray-6" role="status">
				<p>{{ emptyMessage }}</p>
				<p
					v-if="legacyMonthlyNote"
					class="mt-2 text-xs text-ink-gray-6"
					data-testid="legacy-monthly-note"
				>
					{{ legacyMonthlyNote }}
				</p>
			</div>
			<div v-else-if="trendOption" class="mt-3 h-[220px] w-full">
				<EChart :option="trendOption" class="!h-[220px]" />
			</div>
			<p v-else class="mt-3 text-xs text-ink-gray-6">
				No token activity recorded in this period.
			</p>
			<ul
				v-if="hasActivity && providers.length"
				class="mt-3 flex flex-wrap gap-x-5 gap-y-2 text-sm"
				aria-label="Tokens by provider"
			>
				<li
					v-for="p in providers"
					:key="p.provider"
					class="flex min-w-0 max-w-full items-start gap-2"
				>
					<span
						class="mt-1.5 size-2 shrink-0 rounded-full"
						:style="{ backgroundColor: seriesColor(p.provider) }"
						aria-hidden="true"
					/>
					<span class="min-w-0 break-words text-ink-gray-7">{{
						usageProviderName(p.provider)
					}}</span>
					<span class="shrink-0 font-medium tabular-nums text-ink-gray-9">
						{{ usageCompact(p.tokens) }}
					</span>
				</li>
			</ul>
		</section>

		<footer
			v-if="hasActivity"
			class="flex flex-wrap items-start gap-x-4 gap-y-2 text-xs text-ink-gray-6"
		>
			<p>Last usage {{ updatedLabel }}</p>
			<details
				v-if="
					hasReportedCost ||
					totals.auxiliaryOperations > 0 ||
					totals.estimatedOutputTurns > 0 ||
					totals.missingUsageTurns > 0
				"
			>
				<summary
					class="w-fit cursor-pointer select-none font-medium text-ink-gray-6 hover:text-ink-gray-8"
				>
					About these numbers
				</summary>
				<div class="mt-2 max-w-2xl space-y-2 leading-relaxed text-ink-gray-6">
					<p v-if="hasReportedCost">
						Reported cost covers external provider or gateway records with a verified
						USD charge. Subscription plans and API credit balances are shown
						separately.
					</p>
					<p v-if="totals.auxiliaryOperations > 0">
						History includes background tasks such as chat titles. These tasks do not
						count toward your personal token limit.
					</p>
					<p v-if="totals.estimatedOutputTurns > 0">Some output tokens are estimated.</p>
					<p v-if="totals.missingUsageTurns > 0">
						{{ incompleteUsageDescription }}
					</p>
				</div>
			</details>
		</footer>
	</div>
</template>

<script setup>
import { computed } from "vue";
import EChart from "@/charts/EChart.vue";
import { usageTrendBarOption } from "@/charts/usageCharts.js";
import {
	analyticsTokens,
	usageBucket,
	usageBucketRows,
	usageCompact,
	usageExactCost,
	usageNumber,
	usageProviderName,
	usageProviders,
	usageSeries,
	usageSeriesColors,
} from "@/utils/usageAnalytics";

const props = defineProps({
	result: { type: Object, required: true },
	dark: { type: Boolean, default: false },
});

const totals = computed(() => props.result?.totals || {});
function hasUsdAmount(value) {
	return (
		value !== null &&
		value !== undefined &&
		value !== "" &&
		typeof value !== "boolean" &&
		Number.isFinite(Number(value)) &&
		Number(value) >= 0
	);
}

const hasReportedCost = computed(() => hasUsdAmount(totals.value.providerReportedCostUsd));

const hasActivity = computed(() => {
	const t = totals.value;
	return !!(
		hasReportedCost.value ||
		t.turns ||
		t.interactiveTurns ||
		t.auxiliaryOperations ||
		t.userMessages ||
		t.assistantMessages ||
		t.processedTokens ||
		(props.result?.models || []).length
	);
});

const emptyMessage = "No API-key usage in this period yet.";

const legacyMonthlyNote = computed(() => {
	const lm = props.result?.legacyMonthly;
	if (!lm || !Number(lm.totalTokens || 0)) return "";
	return `Monthly counter (${lm.month}): ${usageCompact(
		lm.totalTokens
	)} tokens recorded before per-day turn tracking.`;
});

const incompleteUsageDescription = computed(() => {
	const n = Number(totals.value?.missingUsageTurns || 0);
	return `Usage data is incomplete for ${n} ${n === 1 ? "reply" : "replies"}.`;
});

const stats = computed(() => {
	const t = totals.value;
	const cached = Number(t.cachedInput || 0);
	const tokenNotes = [
		cached > 0 && `${usageCompact(cached)} reused in cache`,
		Number(t.auxiliaryOperations || 0) > 0 &&
			`${usageNumber(t.auxiliaryOperations)} background AI`,
		Number(t.estimatedOutputTurns || 0) > 0 && "Some output tokens are estimated",
		Number(t.missingUsageTurns || 0) > 0 && incompleteUsageDescription.value,
	].filter(Boolean);

	const items = [
		{
			label: "Tokens",
			value: usageCompact(analyticsTokens(t)),
			note: tokenNotes.join(" · "),
		},
	];
	if (t.userMessages !== null && t.userMessages !== undefined) {
		items.push({
			label: "Messages sent",
			value: usageNumber(t.userMessages),
			note: "",
		});
	}
	if (hasReportedCost.value) {
		const hasCoverage =
			Number.isInteger(t.providerCostRecords) &&
			t.providerCostRecords > 0 &&
			Number.isInteger(t.turns) &&
			t.turns >= t.providerCostRecords;
		items.push({
			label: "Reported cost",
			value: usageExactCost(t.providerReportedCostUsd),
			note: hasCoverage
				? `Reported for ${usageNumber(t.providerCostRecords)} of ${usageNumber(
						t.turns
				  )} API-key records`
				: "Where external providers reported a USD charge",
		});
	}
	return items;
});

const summaryGridClass = computed(() => {
	if (stats.value.length >= 3) return "sm:grid-cols-3";
	if (stats.value.length === 2) return "sm:grid-cols-2";
	return "";
});

const providers = computed(() =>
	usageProviders(props.result?.models || []).sort((a, b) => b.tokens - a.tokens)
);

const seriesColor = computed(() =>
	usageSeriesColors([
		...(props.result?.models || []).map((m) => m.provider),
		...(props.result?.providerDaily || []).map((c) => c.provider),
	])
);

const bucket = computed(() => usageBucket((props.result?.daily || []).length));

const trendTitle = computed(() => {
	const prefix = bucket.value === "day" ? "Daily" : "Weekly";
	return `${prefix} tokens`;
});

const trendOption = computed(() => {
	const dailySeries = usageSeries(
		props.result?.providerDaily || [],
		props.result?.daily || [],
		"tokens"
	);
	const rows = usageBucketRows(dailySeries.rows, dailySeries.series, bucket.value);
	return usageTrendBarOption({
		rows,
		series: dailySeries.series,
		metric: "tokens",
		bucket: bucket.value,
		seriesColor: seriesColor.value,
		dark: props.dark,
	});
});

const updatedLabel = computed(() => {
	const raw = props.result?.updatedAt;
	if (!raw) return "unavailable";
	const str = String(raw);
	const normalized = str.includes("T") ? str : str.replace(" ", "T");
	const d = new Date(normalized);
	if (Number.isNaN(d.getTime())) return "unavailable";
	const hasOffset = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(normalized);
	const opts = {
		month: "short",
		day: "numeric",
		hour: "numeric",
		minute: "2-digit",
	};
	if (hasOffset && props.result?.timeZone) {
		try {
			return new Intl.DateTimeFormat(undefined, {
				...opts,
				timeZone: props.result.timeZone,
			}).format(d);
		} catch {
			/* fall back to browser timezone */
		}
	}
	return new Intl.DateTimeFormat(undefined, opts).format(d);
});
</script>
