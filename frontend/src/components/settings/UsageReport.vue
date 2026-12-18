<template>
	<div class="flex flex-col gap-8">
		<div
			v-if="!hasActivity"
			class="rounded-lg border border-outline-gray-1 bg-surface-gray-1 px-4 py-6 text-center text-sm text-ink-gray-6"
			role="status"
		>
			No recorded usage in this period yet. Start a conversation to see cost, tokens, and
			provider breakdowns.
		</div>

		<template v-else>
			<!-- Overview: Hero summary + Stacked daily/weekly/monthly chart -->
			<div class="grid grid-cols-1 gap-8 lg:grid-cols-[0.82fr_1.45fr]">
				<section class="flex flex-col gap-6" aria-label="Usage summary">
					<div>
						<div
							class="text-4xl font-semibold leading-none tracking-tight tabular-nums text-ink-gray-9"
						>
							{{
								isCost
									? usageCost(totals.estimatedCostUsd)
									: usageCompact(analyticsTokens(totals))
							}}
						</div>
						<p class="mt-2.5 text-sm text-ink-gray-6">
							{{ usageNumber(totals.sessions) }}
							{{ totals.sessions === 1 ? "session" : "sessions" }} ·
							{{ isCost ? "API estimate · USD" : "known tokens" }}
						</p>
						<p v-if="cacheHitRate !== null" class="mt-1 text-sm text-ink-gray-6">
							{{ usageRate(cacheHitRate) }} cache hit rate
						</p>
						<p
							v-if="totals.estimatedOutputTurns > 0"
							class="mt-1 text-xs text-ink-gray-5"
						>
							Some turns use estimated output tokens when the runtime omits final
							counts.
						</p>
						<p
							v-if="totals.missingUsageTurns > 0"
							class="mt-1 text-xs text-ink-gray-5"
						>
							{{ totals.missingUsageTurns }}
							{{ totals.missingUsageTurns === 1 ? "turn has" : "turns have" }} no
							token data.
						</p>
					</div>

					<!-- Provider summary rows -->
					<div
						v-if="providers.length"
						class="flex flex-col gap-4 border-t border-outline-gray-1 pt-5"
					>
						<div v-for="p in providers" :key="p.provider">
							<div class="flex items-center justify-between gap-3 text-sm">
								<span class="flex items-center gap-2 font-medium text-ink-gray-9">
									<span
										class="size-2 shrink-0 rounded-full"
										:style="{ backgroundColor: seriesColor(p.provider) }"
										aria-hidden="true"
									/>
									<ProviderLogo :provider="logoKey(p.provider)" :size="15" />
									<span>{{ usageProviderName(p.provider) }}</span>
								</span>
								<strong class="font-semibold tabular-nums text-ink-gray-9">
									{{ isCost ? usageCost(p.cost) : usageCompact(p.tokens) }}
								</strong>
							</div>
							<p class="mt-1 text-xs text-ink-gray-5">
								<template v-if="!isCost || p.cost !== null">
									{{ shareLabel(isCost ? p.cost : p.tokens) }} of
									{{ isCost ? "known cost" : "tokens" }} ·
								</template>
								{{
									isCost ? `${usageCompact(p.tokens)} tokens` : usageCost(p.cost)
								}}
							</p>
						</div>
					</div>
				</section>

				<!-- Trend Bar Chart -->
				<section class="min-w-0" :aria-label="trendTitle">
					<div class="mb-3 flex items-center justify-between gap-3">
						<h3 class="text-sm font-semibold text-ink-gray-9">{{ trendTitle }}</h3>
						<Button
							variant="ghost"
							size="sm"
							label="View daily data"
							@click="showDailyData"
						/>
					</div>
					<div v-if="trendOption" class="h-[230px] w-full">
						<EChart :option="trendOption" class="!h-[230px]" />
					</div>
					<div
						v-else
						class="flex h-[200px] items-center justify-center rounded-lg border border-dashed border-outline-gray-2 text-sm text-ink-gray-5"
						role="status"
					>
						{{
							isCost
								? usageCost(totals.estimatedCostUsd)
								: `${usageCompact(analyticsTokens(totals))} tokens`
						}}
					</div>
				</section>
			</div>

			<!-- Totals Definition Grid -->
			<section aria-label="Totals">
				<h3 class="text-sm font-semibold text-ink-gray-9">Totals</h3>
				<dl class="mt-4 grid grid-cols-2 gap-x-6 gap-y-5 sm:grid-cols-3">
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Tokens without cache reads</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageCompact(analyticsTokens(totals)) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Cache hit rate</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageRate(cacheHitRate) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Processed tokens with cache reads</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageCompact(totals.processedTokens) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Cached input</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageCompact(totals.cachedInput) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Uncached input</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageCompact(totals.uncachedInput) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Cache creation</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageCompact(totals.cacheCreation) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Output</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageCompact(totals.output) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">User messages</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageNumber(totals.userMessages) }}
						</dd>
					</div>
					<div class="flex flex-col justify-between gap-1">
						<dt class="text-xs text-ink-gray-5">Completed assistant messages</dt>
						<dd class="text-lg font-medium tabular-nums text-ink-gray-9">
							{{ usageNumber(totals.assistantMessages) }}
						</dd>
					</div>
				</dl>
			</section>

			<!-- Breakdown Tabs & Table -->
			<section aria-label="Breakdown">
				<div
					class="flex flex-wrap items-center justify-between gap-3"
					:class="{ 'mb-3': !breakdownCollapsed }"
				>
					<h3 class="text-sm font-semibold text-ink-gray-9">
						<button
							type="button"
							class="-ml-1 flex items-center gap-1.5 rounded px-1 py-0.5 hover:bg-surface-gray-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
							:aria-expanded="!breakdownCollapsed"
							aria-controls="usage-breakdown-body"
							:aria-label="breakdownCollapsed ? 'Show breakdown' : 'Hide breakdown'"
							@click="setBreakdownCollapsed(!breakdownCollapsed)"
						>
							<FeatherIcon
								name="chevron-down"
								class="h-4 w-4 text-ink-gray-6 transition-transform duration-150"
								:class="{ '-rotate-90': breakdownCollapsed }"
								aria-hidden="true"
							/>
							Breakdown
						</button>
					</h3>
					<TabButtons
						v-show="!breakdownCollapsed"
						v-model="breakdownTab"
						:buttons="breakdownTabs"
					/>
				</div>

				<div v-show="!breakdownCollapsed" id="usage-breakdown-body">
					<!-- Model Breakdown -->
					<div v-if="breakdownTab === 'model'" class="overflow-x-auto">
						<table class="w-full border-collapse text-sm tabular-nums">
							<thead>
								<tr
									class="border-b border-outline-gray-2 text-xs font-medium text-ink-gray-5"
								>
									<th scope="col" class="py-2 pr-3 text-left font-medium">
										Model
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Cost
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Share
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Tokens
									</th>
									<th scope="col" class="py-2 pl-3 text-right font-medium">
										Cache hit rate
									</th>
								</tr>
							</thead>
							<tbody>
								<tr
									v-for="m in sortedModels"
									:key="`${m.provider}:${m.model}`"
									class="border-b border-outline-gray-1 text-ink-gray-8"
								>
									<th scope="row" class="py-2.5 pr-3 text-left font-normal">
										<span
											class="inline-flex items-center gap-2 whitespace-nowrap"
										>
											<ProviderLogo
												:provider="logoKey(m.provider)"
												:size="15"
											/>
											<span class="text-ink-gray-9">{{
												modelDisplayLabel(m.model)
											}}</span>
											<Badge
												v-if="modelLimitMap[m.model]"
												:label="`Cap ${fmtTokens(modelLimitMap[m.model])}`"
												theme="gray"
												variant="subtle"
												size="sm"
											/>
										</span>
									</th>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageCost(m.estimatedCostUsd) }}
									</td>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{
											shareLabel(
												isCost ? m.estimatedCostUsd : analyticsTokens(m)
											)
										}}
									</td>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageCompact(analyticsTokens(m)) }}
									</td>
									<td class="py-2.5 pl-3 text-right text-ink-gray-7">
										{{ usageRate(analyticsCacheHitRate(m)) }}
									</td>
								</tr>
							</tbody>
						</table>
					</div>

					<!-- Agent Breakdown -->
					<div v-else-if="breakdownTab === 'agent'" class="overflow-x-auto">
						<table class="w-full border-collapse text-sm tabular-nums">
							<thead>
								<tr
									class="border-b border-outline-gray-2 text-xs font-medium text-ink-gray-5"
								>
									<th scope="col" class="py-2 pr-3 text-left font-medium">
										Agent
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Cost
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Share
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Tokens
									</th>
									<th scope="col" class="py-2 pl-3 text-right font-medium">
										Cache hit rate
									</th>
								</tr>
							</thead>
							<tbody>
								<tr
									v-for="a in sortedAgents"
									:key="a.agentId"
									class="border-b border-outline-gray-1 text-ink-gray-8"
								>
									<th scope="row" class="py-2.5 pr-3 text-left font-normal">
										<span
											class="inline-flex items-center gap-2 text-ink-gray-9"
										>
											<FeatherIcon
												name="cpu"
												class="size-3.5 text-ink-gray-5"
											/>
											<span>{{ a.agentName || a.agentId }}</span>
										</span>
									</th>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageCost(a.estimatedCostUsd) }}
									</td>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{
											shareLabel(
												isCost ? a.estimatedCostUsd : analyticsTokens(a)
											)
										}}
									</td>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageCompact(analyticsTokens(a)) }}
									</td>
									<td class="py-2.5 pl-3 text-right text-ink-gray-7">
										{{ usageRate(analyticsCacheHitRate(a)) }}
									</td>
								</tr>
							</tbody>
						</table>
					</div>

					<!-- Day Breakdown -->
					<div
						v-else-if="breakdownTab === 'day'"
						ref="dailyTableWrap"
						tabindex="-1"
						class="overflow-x-auto outline-none"
					>
						<table class="w-full border-collapse text-sm tabular-nums">
							<thead>
								<tr
									class="border-b border-outline-gray-2 text-xs font-medium text-ink-gray-5"
								>
									<th scope="col" class="py-2 pr-3 text-left font-medium">
										Date
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Cost (USD)
									</th>
									<th scope="col" class="py-2 pl-3 text-right font-medium">
										Tokens
									</th>
								</tr>
							</thead>
							<tbody>
								<tr
									v-for="d in reversedDaily"
									:key="d.date"
									class="border-b border-outline-gray-1 text-ink-gray-8"
								>
									<th
										scope="row"
										class="py-2.5 pr-3 text-left font-normal text-ink-gray-9"
									>
										{{ d.date }}
									</th>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageExactCost(d.estimatedCostUsd) }}
									</td>
									<td class="py-2.5 pl-3 text-right text-ink-gray-7">
										{{ usageNumber(analyticsTokens(d)) }}
									</td>
								</tr>
							</tbody>
						</table>
					</div>

					<!-- Skill Breakdown (when available) -->
					<div v-else-if="breakdownTab === 'skill'" class="overflow-x-auto">
						<table class="w-full border-collapse text-sm tabular-nums">
							<thead>
								<tr
									class="border-b border-outline-gray-2 text-xs font-medium text-ink-gray-5"
								>
									<th scope="col" class="py-2 pr-3 text-left font-medium">
										Skill
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Loads
									</th>
									<th scope="col" class="px-3 py-2 text-right font-medium">
										Share
									</th>
									<th scope="col" class="py-2 pl-3 text-right font-medium">
										Users
									</th>
								</tr>
							</thead>
							<tbody>
								<tr
									v-for="sk in result.skills || []"
									:key="sk.skill"
									class="border-b border-outline-gray-1 text-ink-gray-8"
								>
									<th
										scope="row"
										class="py-2.5 pr-3 text-left font-normal text-ink-gray-9"
									>
										{{ sk.skill }}
									</th>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageNumber(sk.loads) }}
									</td>
									<td class="px-3 py-2.5 text-right text-ink-gray-7">
										{{ usageRate(sk.share) }}
									</td>
									<td class="py-2.5 pl-3 text-right text-ink-gray-7">
										{{ usageNumber(sk.agents) }}
									</td>
								</tr>
							</tbody>
						</table>
					</div>
				</div>
			</section>

			<!-- Footer + About these estimates -->
			<footer class="flex flex-col gap-2.5 pt-2 text-xs text-ink-gray-5">
				<p>Collection started {{ startedLabel }} · Updated {{ updatedLabel }}</p>
				<details class="group">
					<summary
						class="w-fit cursor-pointer select-none font-medium text-ink-gray-6 hover:text-ink-gray-8"
					>
						About these estimates
					</summary>
					<div class="mt-2.5 max-w-2xl space-y-2 leading-relaxed text-ink-gray-6">
						<p>
							API costs are estimated from recorded per-turn token counts and your
							workspace model catalog's published per-million token rates.
							Subscription plans are compared against these API-equivalent estimates.
						</p>
						<p>
							<strong>Tokens without cache reads</strong> sums uncached input, cache
							creation, and output tokens.
							<strong>Processed tokens with cache reads</strong> adds cached input
							tokens read from prompt caches.
						</p>
						<p>
							<strong>Cache hit rate</strong> is cached input divided by total input
							tokens (cached input + uncached input + cache creation) for turns where
							prompt-cache telemetry was reported.
						</p>
					</div>
				</details>
			</footer>
		</template>
	</div>
</template>

<script setup>
import { computed, nextTick, ref } from "vue";
import { Badge, Button, FeatherIcon, TabButtons } from "frappe-ui";
import EChart from "@/charts/EChart.vue";
import ProviderLogo from "@/components/ProviderLogo.vue";
import { usageTrendBarOption } from "@/charts/usageCharts.js";
import { fmtTokens } from "@/lib/tokens.js";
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
	perModelLimits: { type: Array, default: () => [] },
});

const BREAKDOWN_COLLAPSED_KEY = "jarvis:usage-breakdown-collapsed";

function readBreakdownCollapsed() {
	try {
		return localStorage.getItem(BREAKDOWN_COLLAPSED_KEY) === "true";
	} catch {
		return false;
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
const dailyTableWrap = ref(null);

const totals = computed(() => props.result?.totals || {});
const isCost = computed(() => props.metric === "cost");

const hasActivity = computed(() => {
	const t = totals.value;
	return !!(
		t.turns ||
		t.userMessages ||
		t.processedTokens ||
		(props.result?.models || []).length
	);
});

const cacheHitRate = computed(() => analyticsCacheHitRate(totals.value));

const providers = computed(() =>
	usageProviders(props.result?.models || []).sort((a, b) =>
		isCost.value ? (b.cost ?? -1) - (a.cost ?? -1) : b.tokens - a.tokens
	)
);

const seriesColor = computed(() =>
	usageSeriesColors([
		...(props.result?.models || []).map((m) => m.provider),
		...(props.result?.providerDaily || []).map((c) => c.provider),
	])
);

const bucket = computed(() => usageBucket((props.result?.daily || []).length));

const trendTitle = computed(() => {
	const prefix =
		bucket.value === "day" ? "Daily" : bucket.value === "week" ? "Weekly" : "Monthly";
	return `${prefix} ${isCost.value ? "cost" : "tokens"}`;
});

const trendOption = computed(() => {
	const dailySeries = usageSeries(
		props.result?.providerDaily || [],
		props.result?.daily || [],
		props.metric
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

const sortedModels = computed(() =>
	[...(props.result?.models || [])].sort((a, b) =>
		isCost.value
			? (b.estimatedCostUsd ?? -1) - (a.estimatedCostUsd ?? -1)
			: analyticsTokens(b) - analyticsTokens(a)
	)
);

const sortedAgents = computed(() =>
	[...(props.result?.agents || [])].sort((a, b) =>
		isCost.value
			? (b.estimatedCostUsd ?? -1) - (a.estimatedCostUsd ?? -1)
			: analyticsTokens(b) - analyticsTokens(a)
	)
);

const reversedDaily = computed(() => [...(props.result?.daily || [])].reverse());

const modelLimitMap = computed(() => {
	const map = {};
	for (const row of props.perModelLimits || []) {
		if (row && row.model && Number(row.monthly_token_limit) > 0) {
			map[row.model] = Number(row.monthly_token_limit);
		}
	}
	return map;
});

const breakdownTabs = computed(() => {
	const tabs = [
		{ label: "Model", value: "model" },
		{ label: "Agent", value: "agent" },
		{ label: "Day", value: "day" },
	];
	if ((props.result?.skills || []).length) {
		tabs.push({ label: "Skill", value: "skill" });
	}
	return tabs;
});

function shareLabel(amount) {
	const total = isCost.value ? totals.value.estimatedCostUsd : analyticsTokens(totals.value);
	if (amount === null || amount === undefined || total === null || total === undefined) {
		return "—";
	}
	const ratio = total > 0 ? Number(amount) / Number(total) : 0;
	return `${(ratio * 100).toFixed(1)}%`;
}

function logoKey(provider) {
	const key = normalizeProviderKey(provider);
	return key === "google" ? "gemini" : key;
}

function showDailyData() {
	breakdownTab.value = "day";
	// The daily table lives inside the breakdown, so open it if it was minimised.
	breakdownCollapsed.value = false;
	nextTick(() => {
		if (dailyTableWrap.value) {
			dailyTableWrap.value.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
			dailyTableWrap.value.focus();
		}
	});
}

const startedLabel = computed(() => {
	const raw = props.result?.collectionStartedAt;
	if (!raw) return "—";
	const d = new Date(raw);
	if (Number.isNaN(d.getTime())) return String(raw).slice(0, 10);
	return new Intl.DateTimeFormat("en-GB", {
		day: "2-digit",
		month: "2-digit",
		year: "numeric",
	}).format(d);
});

const updatedLabel = computed(() => {
	const raw = props.result?.updatedAt;
	if (!raw) return "Never";
	const d = new Date(raw);
	if (Number.isNaN(d.getTime())) return String(raw);
	return new Intl.DateTimeFormat("en-GB", {
		day: "2-digit",
		month: "2-digit",
		year: "numeric",
		hour: "2-digit",
		minute: "2-digit",
		second: "2-digit",
	}).format(d);
});
</script>
