<template>
	<div class="flex min-w-0 flex-col gap-4">
		<dl
			v-if="hasActivity"
			class="grid divide-y divide-outline-gray-1 rounded-lg border border-outline-gray-1 sm:grid-cols-3 sm:divide-x sm:divide-y-0"
			aria-label="Usage summary"
		>
			<div
				v-for="stat in stats"
				:key="stat.label"
				class="flex min-w-0 items-baseline justify-between gap-3 px-3 py-2 sm:block sm:px-4 sm:py-3"
			>
				<dt class="text-xs text-ink-gray-6">{{ stat.label }}</dt>
				<dd class="min-w-0 break-words text-right sm:mt-1 sm:text-left">
					<div
						class="text-lg font-semibold leading-tight tabular-nums text-ink-gray-9 sm:text-xl"
					>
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
			<div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
				<h3 class="text-base font-semibold text-ink-gray-9">{{ trendTitle }}</h3>
				<slot name="trend-controls" />
			</div>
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
			<p
				v-else-if="isCost && totals.estimatedCostUsd === 0 && !isPartialCost"
				class="mt-3 text-xs text-ink-gray-6"
			>
				Estimated API cost is zero for this period. Select Tokens to see activity.
			</p>
			<div v-else-if="trendOption" class="mt-3 h-[220px] w-full">
				<EChart :option="trendOption" class="!h-[220px]" />
			</div>
			<p v-else class="mt-3 text-xs text-ink-gray-6">
				{{
					isCost
						? "Cost trend unavailable — switch to Tokens to view activity over time."
						: "No token activity recorded in this period."
				}}
			</p>
			<ul
				v-if="hasActivity && providers.length"
				class="mt-3 flex flex-wrap gap-x-5 gap-y-2 text-sm"
				:aria-label="isCost ? 'Cost by provider' : 'Tokens by provider'"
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
						<template v-if="isCost">
							{{ usageCost(p.cost)
							}}<template v-if="p.hasUnpriced && p.cost !== null">
								(partial)
							</template>
						</template>
						<template v-else>{{ usageCompact(p.tokens) }}</template>
					</span>
				</li>
			</ul>
		</section>

		<section
			v-if="hasActivity"
			class="min-w-0 border-y border-outline-gray-1"
			aria-label="Breakdown"
		>
			<h3 class="text-base font-semibold text-ink-gray-9">
				<button
					type="button"
					class="flex min-h-9 w-full items-center justify-between gap-2 rounded px-2 text-left hover:bg-surface-gray-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-outline-gray-4"
					:aria-expanded="!breakdownCollapsed"
					aria-controls="usage-breakdown-body"
					@click="setBreakdownCollapsed(!breakdownCollapsed)"
				>
					Breakdown
					<FeatherIcon
						name="chevron-down"
						class="size-4 shrink-0 text-ink-gray-6"
						:class="{ 'rotate-180': !breakdownCollapsed }"
						aria-hidden="true"
					/>
				</button>
			</h3>

			<div
				id="usage-breakdown-body"
				v-show="!breakdownCollapsed"
				class="min-w-0 px-2 pb-3 pt-2"
			>
				<template v-if="!breakdownCollapsed">
					<TabButtons
						v-model="breakdownTab"
						class="mb-3 max-w-full [&>div]:flex-wrap"
						:buttons="breakdownTabs"
						aria-label="Breakdown view"
					/>
					<div v-if="breakdownTab === 'details'">
						<dl class="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-4">
							<div v-for="d in details" :key="d.label" :title="d.title || undefined">
								<dt class="text-xs text-ink-gray-6">{{ d.label }}</dt>
								<dd
									class="mt-0.5 text-base font-medium tabular-nums text-ink-gray-9"
								>
									{{ d.value }}
								</dd>
								<dd v-if="d.note" class="mt-0.5 text-xs text-ink-gray-6">
									{{ d.note }}
								</dd>
							</div>
						</dl>
						<ul
							v-if="accuracyNotices.length"
							class="mt-4 space-y-1 text-xs text-ink-gray-6"
							data-testid="usage-accuracy-notices"
						>
							<li v-for="notice in accuracyNotices" :key="notice">{{ notice }}</li>
						</ul>
						<p
							v-if="totals.cachedInput !== null && totals.cachedInput !== undefined"
							class="mt-3 max-w-2xl text-xs leading-relaxed text-ink-gray-6"
						>
							Reused input is text the model had already read earlier in the chat.
							Cached rates vary by provider when published cache pricing is
							available.
						</p>
					</div>

					<p
						v-else-if="!tableRows.length"
						class="py-2 text-xs text-ink-gray-6"
						role="status"
					>
						No {{ emptyBreakdownLabel }} recorded for this period.
					</p>
					<div
						v-else
						class="overflow-x-auto rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-outline-gray-4"
						role="region"
						:aria-label="`Usage by ${tableColumns[0].toLowerCase()}`"
						tabindex="0"
					>
						<table class="w-full border-collapse text-sm tabular-nums">
							<thead>
								<tr
									class="border-b border-outline-gray-2 text-xs font-medium text-ink-gray-6"
								>
									<th
										v-for="(col, i) in tableColumns"
										:key="col"
										scope="col"
										class="py-2 font-medium"
										:class="
											i === 0
												? 'pr-3 text-left'
												: 'whitespace-nowrap pl-3 text-right'
										"
									>
										{{ col }}
									</th>
								</tr>
							</thead>
							<tbody>
								<tr
									v-for="row in tableRows"
									:key="row.key"
									class="border-b border-outline-gray-1 text-ink-gray-7"
								>
									<th
										scope="row"
										class="py-2.5 pr-3 text-left font-normal text-ink-gray-9"
									>
										<span
											class="inline-flex min-w-24 max-w-[36ch] items-start gap-2"
										>
											<ProviderLogo
												v-if="row.provider"
												:provider="logoKey(row.provider)"
												:size="15"
												class="mt-0.5 shrink-0"
												aria-hidden="true"
											/>
											<span class="min-w-0 break-words">
												{{ row.name }}
												<span
													v-if="row.providerLabel"
													class="block text-xs text-ink-gray-6"
												>
													{{ row.providerLabel }}
												</span>
											</span>
										</span>
									</th>
									<td
										v-for="(cell, i) in row.cells"
										:key="i"
										class="whitespace-nowrap py-2.5 pl-3 text-right"
									>
										{{ cell }}
									</td>
								</tr>
							</tbody>
						</table>
						<p
							v-if="breakdownTab === 'skill' && skillBreakdownNote"
							class="mt-2 text-xs text-ink-gray-6"
						>
							{{ skillBreakdownNote }}
						</p>
					</div>
				</template>
			</div>
		</section>

		<footer
			v-if="hasActivity"
			class="flex flex-wrap items-start gap-x-4 gap-y-2 text-xs text-ink-gray-6"
		>
			<p>Last usage {{ updatedLabel }}</p>
			<details>
				<summary
					class="w-fit cursor-pointer select-none font-medium text-ink-gray-6 hover:text-ink-gray-8"
				>
					About these numbers
				</summary>
				<div class="mt-2 max-w-2xl space-y-2 leading-relaxed text-ink-gray-6">
					<p>
						Estimated cost uses available API rates. Subscription fees and workspace
						credit balances are separate.
					</p>
					<p v-if="totals.auxiliaryOperations > 0">
						History includes background tasks such as chat titles. These tasks do not
						count toward your personal token limit.
					</p>
					<p v-if="isPartialCost">
						{{ partialCostDescription }}
					</p>
					<p v-if="totals.estimatedOutputTurns > 0">Some output tokens are estimated.</p>
					<p v-if="totals.missingUsageTurns > 0">
						{{ incompleteUsageDescription }}
					</p>
					<p v-if="usesCurrentRateEstimate">Estimated using available current rates.</p>
				</div>
			</details>
		</footer>
	</div>
</template>

<script setup>
import { computed, ref, watch } from "vue";
import { FeatherIcon, TabButtons } from "frappe-ui";
import EChart from "@/charts/EChart.vue";
import ProviderLogo from "@/components/ProviderLogo.vue";
import { usageTrendBarOption } from "@/charts/usageCharts.js";
import { modelDisplayLabel } from "@/utils/usageModel";
import {
	analyticsCacheHitRate,
	analyticsTokens,
	normalizeProviderKey,
	usageBucket,
	usageBucketRows,
	usageCompact,
	usageCost,
	usageExactCost,
	usageNumber,
	usageProviderName,
	usageProviders,
	usageRate,
	usageSeries,
	usageSeriesColors,
} from "@/utils/usageAnalytics";

const props = defineProps({
	result: { type: Object, required: true },
	metric: { type: String, default: "cost" },
	dark: { type: Boolean, default: false },
});

const BREAKDOWN_COLLAPSED_KEY = "jarvis:usage-breakdown-collapsed";

// Collapsed unless the user opened it before.
function readBreakdownCollapsed() {
	try {
		return localStorage.getItem(BREAKDOWN_COLLAPSED_KEY) !== "false";
	} catch {
		return true;
	}
}

const breakdownTab = ref("model");
const breakdownCollapsed = ref(readBreakdownCollapsed());

function setBreakdownCollapsed(val) {
	breakdownCollapsed.value = !!val;
	try {
		localStorage.setItem(BREAKDOWN_COLLAPSED_KEY, String(!!val));
	} catch {
		/* ignore */
	}
}

const totals = computed(() => props.result?.totals || {});
const isCost = computed(() => props.metric === "cost");

const hasActivity = computed(() => {
	const t = totals.value;
	return !!(
		t.turns ||
		t.interactiveTurns ||
		t.auxiliaryOperations ||
		t.userMessages ||
		t.assistantMessages ||
		t.processedTokens ||
		(props.result?.models || []).length
	);
});

const emptyMessage = computed(() => {
	if (props.result?.agentId || props.result?.agentUnavailable) {
		return "No usage for this agent in this period.";
	}
	return "No usage in this period yet. Start a conversation to see it here.";
});

const legacyMonthlyNote = computed(() => {
	const lm = props.result?.legacyMonthly;
	if (!lm || !Number(lm.totalTokens || 0)) return "";
	return `Monthly counter (${lm.month}): ${usageCompact(
		lm.totalTokens,
	)} tokens recorded before per-day turn tracking.`;
});

const pricingMeta = computed(() => props.result?.pricing || {});

const isPartialCost = computed(
	() =>
		totals.value.estimatedCostUsd !== null &&
		totals.value.estimatedCostUsd !== undefined &&
		(totals.value.costStatus === "partial" || Number(totals.value.unpricedRecords || 0) > 0),
);

const usesCurrentRateEstimate = computed(() => {
	const p = pricingMeta.value;
	return Boolean(
		(p.hasCurrentRateEstimates || p.hasFallbackRates) &&
		!p.hasHistoricalRates &&
		totals.value.estimatedCostUsd !== null &&
		totals.value.estimatedCostUsd !== undefined,
	);
});

const partialCostDescription = computed(() => {
	const count = Number(pricingMeta.value?.unpricedModelCount || 0);
	if (count > 0) {
		return `Partial estimate: pricing unavailable for ${count} ${count === 1 ? "model" : "models"}.`;
	}
	return "Some usage could only be priced approximately or has no available rate.";
});

const incompleteUsageDescription = computed(() => {
	const n = Number(totals.value?.missingUsageTurns || 0);
	return `Usage data is incomplete for ${n} ${n === 1 ? "reply" : "replies"}.`;
});

const accuracyNotices = computed(() => {
	const notices = [];
	if (isPartialCost.value) notices.push(partialCostDescription.value);
	if (Number(totals.value?.estimatedOutputTurns || 0) > 0) {
		notices.push("Some output tokens are estimated.");
	}
	if (Number(totals.value?.missingUsageTurns || 0) > 0) {
		notices.push(incompleteUsageDescription.value);
	}
	if (usesCurrentRateEstimate.value) {
		notices.push("Estimated using available current rates.");
	}
	if (pricingMeta.value?.hasApproximateLongContext) {
		notices.push("Long-context threshold is approximate on grouped legacy records.");
	}
	if (pricingMeta.value?.hasUnpricedServiceTiers) {
		notices.push("Standard rates used where service-tier pricing was unavailable.");
	}
	return notices;
});

const stats = computed(() => {
	const t = totals.value;
	const msgsUnavailable =
		t.userMessages === null ||
		t.userMessages === undefined ||
		props.result?.metricScopes?.userMessages === "unavailable_for_agent_filter";
	const costNotes = [];
	if (isPartialCost.value) {
		const count = Number(pricingMeta.value?.unpricedModelCount || 0);
		costNotes.push(
			count > 0
				? `Partial estimate · pricing unavailable for ${count} ${count === 1 ? "model" : "models"}`
				: "Partial estimate",
		);
	}
	if (pricingMeta.value.hasOpenRouterReferenceRates) {
		costNotes.push("Uses OpenRouter reference pricing");
	}
	return [
		{
			label: "Cost (API estimate)",
			value: usageCost(t.estimatedCostUsd),
			note: costNotes.join(" · "),
		},
		{
			label: "Tokens",
			value: usageCompact(analyticsTokens(t)),
			note: [
				Number(t.estimatedOutputTurns || 0) > 0 && "Some output tokens are estimated",
				Number(t.missingUsageTurns || 0) > 0 && incompleteUsageDescription.value,
			]
				.filter(Boolean)
				.join(" "),
		},
		{
			label: "Messages sent",
			value: msgsUnavailable ? "Unavailable" : usageNumber(t.userMessages),
			note: msgsUnavailable ? "Not tracked per agent" : "",
		},
	];
});

const details = computed(() => {
	const t = totals.value;
	const hasCache = t.cachedInput !== null && t.cachedInput !== undefined;
	const hasReasoning = t.reasoningTokens !== null && t.reasoningTokens !== undefined;
	const addReasoning = Number(t.additionalReasoningTokens || 0);
	const effectiveOutput = Number(t.output || 0) + (hasReasoning ? addReasoning : 0);
	const displayed = analyticsTokens(t);
	const repliesUnavailable =
		t.assistantMessages === null ||
		t.assistantMessages === undefined ||
		props.result?.metricScopes?.assistantMessages === "unavailable_for_agent_filter";
	const items = [
		// Input includes text written to the cache and Output includes separately billed
		// reasoning when present, so Input + Output = the Tokens card.
		{
			label: "Input",
			value: usageCompact(Number(t.uncachedInput || 0) + Number(t.cacheCreation || 0)),
			title: "Uncached input tokens sent, plus cache creation tokens when reported.",
		},
		{
			label: "Output",
			value: usageCompact(effectiveOutput),
			note:
				hasReasoning && addReasoning > 0
					? `${usageCompact(t.output)} completion + ${usageCompact(addReasoning)} separate reasoning`
					: "",
			title:
				hasReasoning && addReasoning > 0
					? "Completion output plus separately reported reasoning tokens."
					: "Completion tokens generated by the model.",
		},
	];
	if (hasCache) {
		items.push({
			label: "Reused input",
			value: usageCompact(t.cachedInput),
			title: "Input tokens served from prompt cache.",
		});
		if (Number(t.cacheCreation || 0) > 0) {
			items.push({
				label: "Cache creation",
				value: usageCompact(t.cacheCreation),
				title: "Input tokens written into prompt cache.",
			});
		}
	}
	if (hasReasoning) {
		const inc = t.reasoningIncludedInOutput;
		const rNote =
			inc === false
				? "Billed separately"
				: inc === null
					? addReasoning > 0
						? `Mixed inclusion (${usageCompact(addReasoning)} separate)`
						: "Mixed inclusion"
					: "Included in Output";
		const rTitle =
			inc === false
				? "Reasoning tokens reported separately from completion output."
				: inc === null
					? "Includes both embedded and separately billed reasoning tokens."
					: "Reasoning tokens already included inside completion output.";
		items.push({
			label: "Reasoning",
			value: usageCompact(t.reasoningTokens),
			note: rNote,
			title: rTitle,
		});
	}
	if (
		pricingMeta.value?.hasProviderReportedCost &&
		totals.value.providerReportedCostUsd !== null &&
		totals.value.providerReportedCostUsd !== undefined
	) {
		items.push({
			label: "Provider reported",
			value: usageCost(totals.value.providerReportedCostUsd),
			title: "Direct USD cost reported by gateway/provider for supported requests.",
		});
	}
	if (hasCache || (t.processedTokens !== undefined && Number(t.processedTokens) !== displayed)) {
		items.push({
			label: "Processed tokens",
			value: usageCompact(t.processedTokens),
			title: "Total tokens processed including reused cached input.",
		});
	}
	if (hasCache) {
		items.push({
			label: "Reuse rate",
			value: usageRate(analyticsCacheHitRate(t)),
			title: "Share of total input served from cache.",
		});
	}
	items.push({
		label: "Replies",
		value: repliesUnavailable ? "Unavailable" : usageNumber(t.assistantMessages),
		note: repliesUnavailable ? "Not tracked per agent" : "",
	});
	if (Number(t.auxiliaryOperations || 0) > 0) {
		items.push({
			label: "Background AI operations",
			value: usageNumber(t.auxiliaryOperations),
			title: "Automatic titles, suggested replies, compaction, and other internal AI operations.",
		});
	}
	return items;
});

const providers = computed(() =>
	usageProviders(props.result?.models || []).sort((a, b) =>
		isCost.value ? (b.cost ?? -1) - (a.cost ?? -1) : b.tokens - a.tokens,
	),
);

const seriesColor = computed(() =>
	usageSeriesColors([
		...(props.result?.models || []).map((m) => m.provider),
		...(props.result?.providerDaily || []).map((c) => c.provider),
	]),
);

const bucket = computed(() => usageBucket((props.result?.daily || []).length));

const trendTitle = computed(() => {
	const prefix = bucket.value === "day" ? "Daily" : "Weekly";
	return `${prefix} ${isCost.value ? "cost" : "tokens"}`;
});

const trendOption = computed(() => {
	const dailySeries = usageSeries(
		props.result?.providerDaily || [],
		props.result?.daily || [],
		props.metric,
	);
	const rows = usageBucketRows(dailySeries.rows, dailySeries.series, bucket.value);
	return usageTrendBarOption({
		rows,
		series: dailySeries.series,
		metric: props.metric,
		bucket: bucket.value,
		seriesColor: seriesColor.value,
		dark: props.dark,
	});
});

const breakdownTabs = computed(() => {
	const tabs = [
		{ label: "Model", value: "model" },
		{ label: "Agent", value: "agent" },
		{ label: "Day", value: "day" },
	];
	if ((props.result?.skills || []).length) tabs.push({ label: "Skill", value: "skill" });
	tabs.push({ label: "Details", value: "details" });
	return tabs;
});

watch(breakdownTabs, (tabs) => {
	if (!tabs.some((tab) => tab.value === breakdownTab.value)) breakdownTab.value = "model";
});

function byMetric(list) {
	return [...(list || [])].sort((a, b) => {
		if (isCost.value) {
			const costDiff = (b.estimatedCostUsd ?? -1) - (a.estimatedCostUsd ?? -1);
			if (costDiff !== 0) return costDiff;
		}
		return analyticsTokens(b) - analyticsTokens(a);
	});
}

function costTokensShare(row) {
	const costText =
		row.costStatus === "partial" &&
		row.estimatedCostUsd !== null &&
		row.estimatedCostUsd !== undefined
			? `${usageCost(row.estimatedCostUsd)} (partial)`
			: usageCost(row.estimatedCostUsd);
	return [
		costText,
		usageCompact(analyticsTokens(row)),
		shareLabel(isCost.value ? row.estimatedCostUsd : analyticsTokens(row)),
	];
}

const tableColumns = computed(() => {
	const shareColumn = isCost.value ? "Cost share" : "Token share";
	switch (breakdownTab.value) {
		case "agent":
			return ["Agent", "Cost", "Tokens", shareColumn];
		case "day":
			return ["Date", "Cost", "Tokens"];
		case "skill":
			return ["Skill", "Autorun calls", "Users", "Call share"];
		default:
			return ["Model", "Cost", "Tokens", shareColumn];
	}
});

const skillBreakdownNote = computed(() => {
	const meta = props.result?.skillsMeta;
	if (meta?.truncated) {
		return "Showing top 50 skills by autorun tool calls; share is of all autorun skill calls.";
	}
	return "Counts tool calls executed under approved skill runs.";
});

const emptyBreakdownLabel = computed(
	() =>
		({
			model: "model usage",
			agent: "agent usage",
			day: "daily usage",
			skill: "skill calls",
		})[breakdownTab.value],
);

const tableRows = computed(() => {
	const r = props.result || {};
	switch (breakdownTab.value) {
		case "agent":
			return byMetric(r.agents).map((a) => ({
				key: a.agentId,
				name: a.agentName || a.agentId,
				cells: costTokensShare(a),
			}));
		case "day":
			return [...(r.daily || [])].reverse().map((d) => ({
				key: d.date,
				name: d.date,
				cells: [
					d.costStatus === "partial" && d.estimatedCostUsd != null
						? `${usageExactCost(d.estimatedCostUsd)} (partial)`
						: usageExactCost(d.estimatedCostUsd),
					usageNumber(analyticsTokens(d)),
				],
			}));
		case "skill":
			return (r.skills || []).map((sk, idx) => ({
				key: sk.skillId || `${sk.skill || "skill"}:${idx}`,
				name: sk.skillName || sk.skill,
				cells: [
					usageNumber(sk.toolCalls ?? sk.loads),
					usageNumber(sk.users ?? sk.agents),
					usageRate(sk.share),
				],
			}));
		default:
			return byMetric(r.models).map((m) => ({
				key: `${m.provider}:${m.model}`,
				name: modelDisplayLabel(m.model),
				provider: m.provider,
				providerLabel: usageProviderName(m.provider),
				cells: costTokensShare(m),
			}));
	}
});

function shareLabel(amount) {
	const total = isCost.value ? totals.value.estimatedCostUsd : analyticsTokens(totals.value);
	if (amount === null || amount === undefined || total === null || total === undefined) {
		return "—";
	}
	const ratio = Number(total) > 0 ? Math.min(1, Math.max(0, Number(amount) / Number(total))) : 0;
	return `${Math.round(ratio * 100)}%`;
}

function logoKey(provider) {
	const key = normalizeProviderKey(provider);
	return key === "google" ? "gemini" : key;
}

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
