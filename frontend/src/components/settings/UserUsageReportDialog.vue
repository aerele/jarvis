<template>
	<Dialog
		v-model="show"
		:options="{ title: dialogTitle, size: '3xl' }"
		:disable-outside-click-to-close="disableOutsideClickToClose"
	>
		<template #body-content>
			<div
				class="flex min-w-0 flex-col gap-4"
				data-dialog-level="2"
				data-testid="user-usage-report-dialog"
			>
				<div
					class="flex flex-wrap items-center justify-between gap-2 border-b border-outline-gray-1 pb-3"
				>
					<div class="min-w-0">
						<div class="truncate text-xs text-ink-gray-6">{{ user?.user }}</div>
						<div class="mt-1 flex flex-wrap items-center gap-1.5 text-xs">
							<span class="text-ink-gray-6">Cap:</span>
							<Badge theme="gray" variant="subtle" size="sm" :label="capLabel" />
							<Badge
								v-if="limitStatus"
								theme="red"
								variant="subtle"
								size="sm"
								:label="limitStatus"
							/>
						</div>
					</div>
					<div class="flex flex-wrap items-center gap-2">
						<Select
							variant="subtle"
							size="sm"
							:options="USAGE_PERIODS"
							v-model="period"
							aria-label="User report period"
						/>
						<Button
							variant="outline"
							size="sm"
							iconLeft="edit-2"
							label="Edit limit"
							@click="$emit('edit-limit', user, null)"
						/>
						<Button
							variant="outline"
							size="sm"
							iconLeft="rotate-ccw"
							label="Reset tokens"
							:loading="resetting"
							:disabled="resetting"
							@click="$emit('reset-tokens', user)"
						/>
					</div>
				</div>

				<div v-if="loading" class="grid place-items-center py-10">
					<JvSpinner />
				</div>

				<div
					v-else-if="loadError"
					class="flex flex-col items-center gap-2.5 rounded-lg border border-outline-gray-1 bg-surface-gray-1 py-8 text-center"
				>
					<FeatherIcon name="alert-triangle" class="size-6 text-ink-gray-4" />
					<span class="text-sm text-ink-gray-7">{{
						loadErrorMessage || "Could not load user usage report."
					}}</span>
					<Button
						variant="subtle"
						size="sm"
						iconLeft="refresh-cw"
						label="Retry"
						@click="loadReport"
					/>
				</div>

				<template v-else-if="report">
					<dl
						class="grid grid-cols-2 divide-y divide-outline-gray-1 rounded-lg border border-outline-gray-1 sm:divide-x sm:divide-y-0"
						:class="hasReportedCost ? 'sm:grid-cols-3' : ''"
						aria-label="User report summary"
					>
						<div class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Tokens</dt>
							<dd class="mt-0.5 text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageCompact(summary.displayedTokens) }}
							</dd>
						</div>
						<div class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Replies</dt>
							<dd class="mt-0.5 text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageNumber(summary.turns) }}
							</dd>
						</div>
						<div v-if="hasReportedCost" class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Reported cost</dt>
							<dd class="mt-0.5 text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageExactCost(summary.providerReportedCostUsd) }}
							</dd>
						</div>
					</dl>

					<div
						v-if="!dailyModels.length"
						class="flex flex-col items-center gap-2 rounded-lg border border-outline-gray-1 bg-surface-gray-1 py-8 text-center text-xs text-ink-gray-6"
					>
						<FeatherIcon name="bar-chart-2" class="size-6 text-ink-gray-4" />
						<span>No usage recorded in this period.</span>
					</div>

					<template v-else>
						<div
							v-if="modelTotals.length"
							class="flex flex-wrap items-center gap-2 rounded-lg border border-outline-gray-1 bg-surface-gray-1 px-3 py-2 text-xs"
						>
							<span class="font-medium text-ink-gray-7">By model:</span>
							<div
								v-for="m in modelTotals"
								:key="`${m.provider}:${m.model}`"
								class="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-md border border-outline-gray-1 bg-surface-white px-2 py-0.5 tabular-nums text-ink-gray-8"
							>
								<span class="truncate font-medium text-ink-gray-9">{{
									modelDisplayLabel(m.model)
								}}</span>
								<span class="text-ink-gray-6">{{
									usageCompact(m.displayedTokens)
								}}</span>
								<span class="text-ink-gray-5">({{ usageNumber(m.turns) }})</span>
							</div>
						</div>

						<ListView
							class="!w-full tabular-nums md:!min-w-[36rem]"
							:columns="narrow ? NARROW_COLUMNS : columns"
							:rows="rows"
							row-key="key"
							:options="LIST_OPTIONS"
						>
							<ListHeader />
							<div class="max-h-[340px] overflow-y-auto">
								<PlainRows />
							</div>
							<template #cell="{ column, row }">
								<div v-if="column.key === 'model'" class="min-w-0">
									<div class="truncate text-sm text-ink-gray-9">
										{{ row.model }}
									</div>
									<div class="truncate text-xs text-ink-gray-5">
										<template v-if="narrow">{{ row.date }} · </template
										>{{ row.provider }}
									</div>
								</div>
								<div v-else-if="narrow" class="min-w-0 text-right">
									<div class="truncate text-sm">{{ row.tokens }}</div>
									<div class="truncate text-xs text-ink-gray-5">
										{{ row.narrowNote }}
									</div>
								</div>
								<div
									v-else
									class="truncate text-sm"
									:class="{ 'text-right': column.align === 'right' }"
								>
									{{ row[column.key] }}
								</div>
							</template>
						</ListView>
					</template>

					<div
						v-if="perModelCaps.length"
						class="rounded-lg border border-outline-gray-1 bg-surface-gray-1 px-3 py-2.5"
					>
						<div class="mb-1.5 text-xs font-medium text-ink-gray-7">
							Monthly model limits (this month)
						</div>
						<div class="divide-y divide-outline-gray-1">
							<div
								v-for="m in perModelCaps"
								:key="m.model"
								class="flex flex-wrap items-center justify-between gap-2 py-1.5 text-xs"
							>
								<span class="min-w-0 break-words font-medium text-ink-gray-8">{{
									modelDisplayLabel(m.model)
								}}</span>
								<div class="flex items-center gap-2 tabular-nums text-ink-gray-6">
									<span>
										{{ fmtTokens(m.month_tokens) }}
										<template v-if="m.monthly_token_limit > 0">
											of {{ fmtTokens(m.monthly_token_limit) }}
										</template>
										<template v-else>· unlimited</template>
									</span>
									<Button
										variant="ghost"
										size="sm"
										icon="edit-2"
										:label="`Edit monthly limit for ${modelDisplayLabel(
											m.model
										)}`"
										@click="$emit('edit-limit', user, m)"
									/>
								</div>
							</div>
						</div>
					</div>
				</template>
			</div>
		</template>
		<template #actions>
			<div class="flex w-full justify-end">
				<Button variant="subtle" label="Close" @click="show = false" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
import { computed, ref, watch } from "vue";
import { Badge, Button, Dialog, FeatherIcon, ListHeader, ListView, Select } from "frappe-ui";
import PlainRows from "@/components/list/PlainRows.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import { useNarrow } from "@/composables/useNarrow";
import { fmtTokens, limitWindow } from "@/lib/tokens.js";
import { errMessage } from "@/lib/errors";
import { modelDisplayLabel } from "@/utils/usageModel";
import {
	USAGE_PERIODS,
	usageCompact,
	usageExactCost,
	usageNumber,
	usageProviderName,
} from "@/utils/usageAnalytics";
import * as api from "@/api";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	user: { type: Object, default: null },
	disableOutsideClickToClose: { type: Boolean, default: false },
	resetting: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue", "edit-limit", "reset-tokens"]);

const show = computed({
	get: () => props.modelValue,
	set: (v) => emit("update:modelValue", v),
});

const period = ref("30d");
const loading = ref(false);
const loadError = ref(false);
const loadErrorMessage = ref("");
const report = ref(null);
let reqCounter = 0;

const dialogTitle = computed(() => {
	const name = props.user?.full_name || props.user?.user || "User";
	return `Usage report · ${name}`;
});

const summary = computed(() => report.value?.summary || {});
const modelTotals = computed(() => report.value?.models || []);
const dailyModels = computed(() => report.value?.dailyModels || []);
const perModelCaps = computed(() => {
	const list = props.user?.per_model;
	if (Array.isArray(list) && list.length) return list;
	return report.value?.user?.per_model || [];
});

const effectiveUser = computed(() => props.user || report.value?.user);

const capLabel = computed(() => {
	const u = effectiveUser.value;
	if (!u || !u.monthly_token_limit) return "Unlimited";
	return `${fmtTokens(u.monthly_token_limit)} · ${(u.limit_period || "All time").toLowerCase()}`;
});

const limitStatus = computed(() => {
	const u = effectiveUser.value;
	if (!u || !u.monthly_token_limit) return "";
	const used = limitWindow(u).used;
	const cap = Number(u.monthly_token_limit);
	if (used > cap) return "Over limit";
	if (used === cap) return "Limit reached";
	return "";
});

function hasUsdAmount(v) {
	return (
		v !== null &&
		v !== undefined &&
		v !== "" &&
		typeof v !== "boolean" &&
		Number.isFinite(Number(v)) &&
		Number(v) >= 0
	);
}

const hasReportedCost = computed(() => hasUsdAmount(summary.value.providerReportedCostUsd));

const LIST_OPTIONS = { selectable: false, showTooltip: false, rowHeight: 48 };
const columns = computed(() => [
	{ label: "Date", key: "date", width: "minmax(6rem, 1fr)" },
	{ label: "Model", key: "model", width: "minmax(9rem, 2fr)" },
	{ label: "Tokens", key: "tokens", width: "minmax(5rem, 1fr)", align: "right" },
	{ label: "Replies", key: "turns", width: "minmax(4rem, 1fr)", align: "right" },
	...(hasReportedCost.value
		? [{ label: "Reported cost", key: "cost", width: "minmax(7rem, 1fr)", align: "right" }]
		: []),
]);
// On a phone the columns become two: the day goes under the model, the replies and the
// cost under the tokens. 767px is where the popup gets too narrow for all of them.
const narrow = useNarrow(767);
const NARROW_COLUMNS = [
	{ label: "Model", key: "model", width: "minmax(0, 1fr)" },
	{ label: "Tokens", key: "tokens", width: "minmax(0, 1fr)", align: "right" },
];
const rows = computed(() =>
	dailyModels.value.map((r) => ({
		key: `${r.date}:${r.provider}:${r.model}`,
		date: r.date,
		model: modelDisplayLabel(r.model),
		provider: usageProviderName(r.provider),
		tokens: usageCompact(r.displayedTokens),
		turns: usageNumber(r.turns),
		cost: hasUsdAmount(r.providerReportedCostUsd)
			? usageExactCost(r.providerReportedCostUsd)
			: "—",
		narrowNote: [
			`${usageNumber(r.turns)} ${Number(r.turns) === 1 ? "reply" : "replies"}`,
			hasUsdAmount(r.providerReportedCostUsd) && usageExactCost(r.providerReportedCostUsd),
		]
			.filter(Boolean)
			.join(" · "),
	}))
);

async function loadReport() {
	if (!props.user?.user || typeof api.adminGetUserUsageReport !== "function") return;
	const reqId = ++reqCounter;
	loading.value = true;
	loadError.value = false;
	loadErrorMessage.value = "";
	try {
		const res = await api.adminGetUserUsageReport(props.user.user, period.value);
		if (reqId !== reqCounter) return;
		if (res && res.ok === false) {
			loadError.value = true;
			loadErrorMessage.value = res.reason || "";
			return;
		}
		report.value = (res && res.data) || null;
	} catch (e) {
		if (reqId !== reqCounter) return;
		loadError.value = true;
		loadErrorMessage.value = errMessage(e);
	} finally {
		if (reqId === reqCounter) loading.value = false;
	}
}

watch(
	() => props.user?.user,
	() => {
		report.value = null;
		loadError.value = false;
		loadErrorMessage.value = "";
	}
);

watch(
	() => [props.modelValue, props.user?.user, period.value],
	([open, userId]) => {
		if (open && userId) loadReport();
	},
	{ immediate: true }
);

defineExpose({ loadReport });
</script>
