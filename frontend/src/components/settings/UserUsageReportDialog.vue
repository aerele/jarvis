<template>
	<Dialog
		v-model="show"
		:options="{ title: dialogTitle, size: '3xl' }"
		:disable-outside-click-to-close="disableOutsideClickToClose"
	>
		<template #body-content>
			<div class="flex min-w-0 flex-col gap-4" data-testid="user-usage-report-dialog">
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
						:class="hasReportedCost ? 'sm:grid-cols-5' : 'sm:grid-cols-4'"
						aria-label="User report summary"
					>
						<div class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Tokens</dt>
							<dd class="mt-0.5 text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageCompact(summary.displayedTokens) }}
							</dd>
						</div>
						<div class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Input</dt>
							<dd class="mt-0.5 text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageCompact(inputTokens(summary)) }}
							</dd>
						</div>
						<div class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Output</dt>
							<dd class="mt-0.5 text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageCompact(outputTokens(summary)) }}
							</dd>
						</div>
						<div class="px-3 py-2">
							<dt class="text-xs text-ink-gray-6">Turns</dt>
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
								class="inline-flex items-center gap-1.5 rounded-md border border-outline-gray-1 bg-surface-white px-2 py-0.5 tabular-nums text-ink-gray-8"
							>
								<span class="font-medium text-ink-gray-9">{{
									modelDisplayLabel(m.model)
								}}</span>
								<span class="text-ink-gray-6">{{
									usageCompact(m.displayedTokens)
								}}</span>
								<span class="text-ink-gray-5">({{ usageNumber(m.turns) }})</span>
							</div>
						</div>

						<div
							class="max-h-[340px] overflow-auto rounded-lg border border-outline-gray-1"
						>
							<table class="w-full border-collapse text-left text-xs tabular-nums">
								<thead
									class="sticky top-0 border-b border-outline-gray-1 bg-surface-gray-1 text-ink-gray-6"
								>
									<tr>
										<th scope="col" class="px-3 py-2 font-medium">Date</th>
										<th scope="col" class="px-3 py-2 font-medium">Model</th>
										<th scope="col" class="px-3 py-2 text-right font-medium">
											Input
										</th>
										<th scope="col" class="px-3 py-2 text-right font-medium">
											Cached
										</th>
										<th scope="col" class="px-3 py-2 text-right font-medium">
											Output
										</th>
										<th scope="col" class="px-3 py-2 text-right font-medium">
											Total
										</th>
										<th scope="col" class="px-3 py-2 text-right font-medium">
											Turns
										</th>
										<th
											v-if="hasReportedCost"
											scope="col"
											class="px-3 py-2 text-right font-medium"
										>
											Reported cost
										</th>
									</tr>
								</thead>
								<tbody
									class="divide-y divide-outline-gray-1 bg-surface-white text-ink-gray-8"
								>
									<tr
										v-for="row in dailyModels"
										:key="`${row.date}:${row.provider}:${row.model}`"
									>
										<td
											class="whitespace-nowrap px-3 py-2 font-medium text-ink-gray-9"
										>
											{{ row.date }}
										</td>
										<td class="px-3 py-2">
											<div class="font-medium text-ink-gray-9">
												{{ modelDisplayLabel(row.model) }}
											</div>
											<div class="text-[11px] text-ink-gray-5">
												{{ usageProviderName(row.provider) }}
											</div>
										</td>
										<td class="whitespace-nowrap px-3 py-2 text-right">
											{{ usageCompact(inputTokens(row)) }}
										</td>
										<td
											class="whitespace-nowrap px-3 py-2 text-right text-ink-gray-6"
										>
											{{
												row.cachedInput !== null &&
												row.cachedInput !== undefined
													? usageCompact(row.cachedInput)
													: "—"
											}}
										</td>
										<td class="whitespace-nowrap px-3 py-2 text-right">
											{{ usageCompact(outputTokens(row)) }}
										</td>
										<td
											class="whitespace-nowrap px-3 py-2 text-right font-semibold text-ink-gray-9"
										>
											{{ usageCompact(row.displayedTokens) }}
										</td>
										<td
											class="whitespace-nowrap px-3 py-2 text-right text-ink-gray-6"
										>
											{{ usageNumber(row.turns) }}
										</td>
										<td
											v-if="hasReportedCost"
											class="whitespace-nowrap px-3 py-2 text-right"
										>
											{{
												hasUsdAmount(row.providerReportedCostUsd)
													? usageExactCost(row.providerReportedCostUsd)
													: "—"
											}}
										</td>
									</tr>
								</tbody>
							</table>
						</div>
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
								<span class="font-medium text-ink-gray-8">{{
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
										:aria-label="`Edit monthly limit for ${modelDisplayLabel(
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
import { Badge, Button, Dialog, FeatherIcon, Select } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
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

function inputTokens(row) {
	return Number(row?.uncachedInput || 0) + Number(row?.cacheCreation || 0);
}

function outputTokens(row) {
	return Number(row?.output || 0) + Number(row?.additionalReasoningTokens || 0);
}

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
