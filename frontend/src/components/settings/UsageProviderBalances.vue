<template>
	<section
		v-if="visibleRows.length"
		class="rounded-lg border border-outline-gray-1 bg-surface-white p-3 sm:p-4"
		aria-labelledby="usage-api-credits-title"
		data-testid="api-credits-section"
	>
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h3 id="usage-api-credits-title" class="text-sm font-semibold text-ink-gray-9">
				Workspace API credits
			</h3>
			<time v-if="updatedLabel" :datetime="updatedStamp" class="text-xs text-ink-gray-6">
				Updated {{ updatedLabel }}
			</time>
		</div>

		<ul class="mt-2 border-t border-outline-gray-1 divide-y divide-outline-gray-1">
			<li
				v-for="(row, rowIndex) in visibleRows"
				:key="row.accountId || `${row.provider}:${row.accountLabel}`"
				class="py-3 last:pb-0"
				data-testid="api-credit-row"
			>
				<div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
					<div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
						<ProviderLogo :provider="logoKey(row.provider)" :size="15" />
						<span
							class="min-w-0 break-words [overflow-wrap:anywhere] text-sm font-medium text-ink-gray-9"
						>
							{{ row.displayName || usageProviderName(row.provider) }}
						</span>
						<span
							v-if="showAccountLabel(row)"
							class="min-w-0 break-words [overflow-wrap:anywhere] text-xs text-ink-gray-6"
						>
							· {{ row.accountLabel }}
						</span>
					</div>

					<div
						class="min-w-0 break-words [overflow-wrap:anywhere] tabular-nums sm:ml-auto sm:text-right"
					>
						<template v-if="row.balances && row.balances.length">
							<div
								v-for="(bal, idx) in row.balances"
								:key="`${bal.currency}-${idx}`"
								class="text-sm font-medium"
								:class="balanceClass(bal.remaining)"
							>
								{{ balanceText(bal) }}
							</div>
						</template>
						<span
							v-else-if="hasPrimaryBalance(row)"
							class="text-sm font-medium"
							:class="balanceClass(row.balance.remaining)"
						>
							{{ balanceText(row.balance) }}
						</span>
						<span
							v-else-if="row.spendingLimit && row.spendingLimit.unlimited === true"
							class="text-sm text-ink-gray-7"
						>
							Unlimited key
						</span>
						<span
							v-else-if="row.spendingLimit"
							:class="limitRemainingClass(row.spendingLimit)"
						>
							{{ limitRemainingText(row.spendingLimit) }}
						</span>
						<span v-else class="text-xs text-ink-gray-5">
							{{ unavailableReason(row) }}
						</span>
					</div>
				</div>

				<time
					v-if="row.updatedAt && !updatedLabel"
					:datetime="row.updatedAt"
					class="mt-1 block text-xs text-ink-gray-6"
					>Updated {{ timeAgo(row.updatedAt) }}</time
				>

				<!-- Separate key spending limit detail when both account balance and key limit exist,
				     or when key usage/limit metadata is present -->
				<div
					v-if="row.spendingLimit"
					class="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-gray-5 tabular-nums"
				>
					<span v-if="!row.spendingLimit.unlimited && hasKeyLimitCap(row.spendingLimit)">
						{{ keyLimitDetailText(row.spendingLimit)
						}}<template v-if="periodSuffix(row.spendingLimit.period)">
							· {{ periodSuffix(row.spendingLimit.period) }}</template
						>
					</span>
					<span
						v-else-if="
							row.spendingLimit.used !== null && row.spendingLimit.used !== undefined
						"
					>
						Key spend:
						{{
							usageCurrencyAmount(row.spendingLimit.used, row.spendingLimit.currency)
						}}
					</span>
					<span
						v-if="row.balances?.length || hasPrimaryBalance(row)"
						:class="
							row.spendingLimit.unlimited
								? 'text-ink-gray-7'
								: limitRemainingClass(row.spendingLimit)
						"
					>
						{{ limitRemainingText(row.spendingLimit) }}
					</span>
					<span v-if="row.balanceDeduplicated">Shared account credits</span>
					<span v-else-if="row.balanceStatus === 'not_authorized' && !row.balance">
						Account credits require a management key
					</span>
				</div>

				<!-- Optional granted vs topped-up detail (never summed onto remaining) -->
				<div
					v-if="creditBreakdown(primaryBalance(row))"
					class="mt-1 text-xs text-ink-gray-5 tabular-nums"
				>
					{{ creditBreakdown(primaryBalance(row)) }}
				</div>

				<div v-if="hasKeyLimitBar(row.spendingLimit)" class="mt-2">
					<UsageLimitBar
						:used-pct="keyLimitUsedPct(row.spendingLimit)"
						:aria-valuetext="keyLimitDetailText(row.spendingLimit)"
						:aria-label="`${row.displayName || usageProviderName(row.provider)} ${
							row.accountLabel || `account ${rowIndex + 1}`
						} key spending limit`"
					/>
				</div>
			</li>
		</ul>
	</section>
</template>

<script setup>
import { computed } from "vue";
import ProviderLogo from "@/components/ProviderLogo.vue";
import UsageLimitBar from "@/components/settings/UsageLimitBar.vue";
import { timeAgo } from "@/utils/datetime";
import {
	normalizeProviderKey,
	usageCurrencyAmount,
	usageProviderName,
} from "@/utils/usageAnalytics";

const props = defineProps({
	providers: { type: Array, default: () => [] },
	updatedAt: { type: String, default: null },
});

const visibleRows = computed(() =>
	(props.providers || []).filter(
		(r) =>
			r &&
			typeof r === "object" &&
			(r.balance ||
				(Array.isArray(r.balances) && r.balances.length > 0) ||
				r.spendingLimit ||
				r.status === "not_authorized" ||
				r.status === "rate_limited")
	)
);

const providerCounts = computed(() => {
	const counts = {};
	for (const r of visibleRows.value) {
		const k = normalizeProviderKey(r.provider);
		counts[k] = (counts[k] || 0) + 1;
	}
	return counts;
});

const updatedStamp = computed(() => {
	const stamps = visibleRows.value.map((r) => r.updatedAt);
	if (stamps.some(Boolean))
		return stamps.every(Boolean) && new Set(stamps).size === 1 ? stamps[0] : undefined;
	return props.updatedAt;
});
const updatedLabel = computed(() => (updatedStamp.value ? timeAgo(updatedStamp.value) : ""));

function hasPrimaryBalance(row) {
	return row.balance?.remaining != null;
}

function showAccountLabel(row) {
	if (!row.accountLabel) return false;
	const k = normalizeProviderKey(row.provider);
	if (providerCounts.value[k] > 1) return true;
	return row.accountLabel !== "Workspace account";
}

function logoKey(provider) {
	const key = normalizeProviderKey(provider);
	return key === "google" ? "gemini" : key;
}

function balanceText(bal) {
	if (!bal || bal.remaining === null || bal.remaining === undefined) return "Unavailable";
	const n = Number(bal.remaining);
	if (!Number.isFinite(n)) return "Unavailable";
	if (n === 0) return "No credits remaining";
	return `${usageCurrencyAmount(n, bal.currency)} left`;
}

function balanceClass(remaining) {
	const n = Number(remaining);
	if (!Number.isFinite(n)) return "text-ink-gray-6";
	if (n <= 0) return "text-ink-red-6";
	return "text-ink-gray-9";
}

function limitRemainingText(sl) {
	if (!sl) return "Unavailable";
	if (sl.unlimited === true) return "Unlimited key";
	if (sl.remaining === null || sl.remaining === undefined) {
		return hasKeyLimitCap(sl) ? "Allowance unavailable" : "Unavailable";
	}
	const n = Number(sl.remaining);
	if (!Number.isFinite(n)) return "Unavailable";
	if (n <= 0) return "Key limit reached";
	return `${usageCurrencyAmount(n, sl.currency)} key allowance left`;
}

function limitRemainingClass(sl) {
	if (!sl || sl.remaining === null || sl.remaining === undefined) {
		return "text-xs text-ink-gray-5";
	}
	const n = Number(sl.remaining);
	if (!Number.isFinite(n)) return "text-xs text-ink-gray-5";
	if (n <= 0) return "text-sm font-medium text-ink-red-6";
	return "text-sm font-medium text-ink-gray-9";
}

function hasKeyLimitCap(sl) {
	return Boolean(
		sl && sl.limit !== null && sl.limit !== undefined && Number.isFinite(Number(sl.limit))
	);
}

function keyLimitDetailText(sl) {
	const cur = sl.currency || "USD";
	if (sl.used !== null && sl.used !== undefined && Number.isFinite(Number(sl.used))) {
		return `Key limit: ${usageCurrencyAmount(sl.used, cur)} of ${usageCurrencyAmount(
			sl.limit,
			cur
		)} used`;
	}
	return `Key limit: ${usageCurrencyAmount(sl.limit, cur)}`;
}

function unavailableReason(row) {
	if (row.status === "not_authorized") return "Not authorized";
	if (row.status === "rate_limited") return "Rate limited";
	return "Unavailable";
}

function periodSuffix(period) {
	if (!period || period === "all_time") return "";
	return period;
}

function primaryBalance(row) {
	if (!row) return null;
	if (Array.isArray(row.balances) && row.balances.length) {
		const cur = row.balance?.currency;
		return (cur && row.balances.find((b) => b.currency === cur)) || row.balances[0];
	}
	return row.balance || null;
}

function creditBreakdown(bal) {
	if (!bal) return "";
	const parts = [];
	if (bal.toppedUp !== null && bal.toppedUp !== undefined && Number(bal.toppedUp) !== 0) {
		parts.push(`Topped up ${usageCurrencyAmount(bal.toppedUp, bal.currency)}`);
	}
	if (bal.granted !== null && bal.granted !== undefined && Number(bal.granted) > 0) {
		parts.push(`Granted ${usageCurrencyAmount(bal.granted, bal.currency)}`);
	}
	return parts.join(" · ");
}

function hasKeyLimitBar(sl) {
	return Boolean(
		sl && !sl.unlimited && Number(sl.limit) > 0 && sl.used !== null && sl.used !== undefined
	);
}

function keyLimitUsedPct(sl) {
	const limit = Number(sl?.limit);
	const used = Number(sl?.used);
	if (!Number.isFinite(limit) || limit <= 0 || !Number.isFinite(used)) return 0;
	return Math.max(0, (used / limit) * 100);
}
</script>
