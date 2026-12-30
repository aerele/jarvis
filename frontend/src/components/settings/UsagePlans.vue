<template>
	<section
		v-if="limits.length"
		class="rounded-lg border border-outline-gray-1 bg-surface-white p-3 sm:p-4"
		aria-labelledby="usage-plans-title"
	>
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h3 id="usage-plans-title" class="text-sm font-semibold text-ink-gray-9">
				Subscription limits
			</h3>
			<time
				v-if="sharedUpdatedLabel"
				:datetime="sharedUpdatedAt"
				class="text-xs text-ink-gray-6"
			>
				Updated {{ sharedUpdatedLabel }}
			</time>
		</div>

		<ul class="mt-2 border-t border-outline-gray-1 divide-y divide-outline-gray-1">
			<!-- Each connected account and its limits -->
			<li
				v-for="p in limits"
				:key="p.accountKey"
				class="min-w-0 py-3 last:pb-0"
				data-testid="subscription-provider"
			>
				<div
					class="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-sm font-medium text-ink-gray-9"
				>
					<ProviderLogo :provider="logoKey(p.provider)" :size="15" />
					<span>{{ usageProviderName(p.provider) }}</span>
					<span v-if="p.plan" class="break-words font-normal text-ink-gray-6"
						>· {{ p.plan }}</span
					>
					<span
						v-if="p.accountName"
						class="min-w-0 break-words [overflow-wrap:anywhere] text-xs font-normal text-ink-gray-6"
					>
						· {{ p.accountName }}
					</span>
				</div>
				<time
					v-if="p.updatedAt && !sharedUpdatedLabel"
					:datetime="p.updatedAt"
					class="mt-1 block text-xs text-ink-gray-6"
					>Updated {{ timeAgoUtc(p.updatedAt) }}</time
				>
				<div
					v-if="!hasLimits(p) && p.signInExpired"
					class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-gray-6"
				>
					<span>This sign-in has expired.</span>
					<Button
						label="Sign in again"
						:aria-label="`Sign in again to ${accountTitle(p)}`"
						@click="$emit('sign-in')"
					/>
				</div>
				<p v-else-if="!hasLimits(p)" class="mt-1 text-xs text-ink-gray-6">
					Limits are not available for this account.
				</p>
				<div
					v-for="w in normalizeSubscriptionWindows(p)"
					:key="w.key"
					class="mt-3"
					data-testid="plan-limit"
				>
					<div
						class="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-xs"
					>
						<span class="min-w-0 break-words text-ink-gray-7">{{ w.label }}</span>
						<span
							class="shrink-0 font-medium tabular-nums"
							:class="remainingClass(w.status)"
						>
							<template v-if="w.status === 'exhausted'">Limit reached</template>
							<template v-else
								>{{ formatCapacityPct(w.remainingPct) }} remaining</template
							>
						</span>
					</div>
					<UsageLimitBar
						class="mt-1.5"
						:used-pct="w.usedRaw"
						:aria-label="`${accountTitle(p)} ${w.label}`"
						:aria-valuetext="`${formatCapacityPct(
							w.usedRaw
						)} used, ${formatCapacityPct(w.remainingPct)} remaining`"
					/>
					<div
						class="mt-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-xs text-ink-gray-6 tabular-nums"
					>
						<span>
							{{ formatCapacityPct(w.usedRaw) }} used<template
								v-if="w.status === 'critical' || w.status === 'warning'"
							>
								· {{ w.statusLabel }}</template
							><template v-if="w.reset">
								·
								<time :datetime="w.resetsAt" :title="resetTooltip(w.resetsAt)">
									Resets {{ w.reset }}
								</time>
							</template>
						</span>
					</div>
				</div>
			</li>
		</ul>
	</section>
</template>

<script setup>
import { computed } from "vue";
import { Button } from "frappe-ui";
import ProviderLogo from "@/components/ProviderLogo.vue";
import UsageLimitBar from "@/components/settings/UsageLimitBar.vue";
import { timeAgoUtc } from "@/utils/datetime";
import {
	formatCapacityPct,
	normalizeProviderKey,
	normalizeSubscriptionWindows,
	planLimitResetTitle,
	usageProviderName,
} from "@/utils/usageAnalytics";

const props = defineProps({
	limits: { type: Array, default: () => [] },
});
defineEmits(["sign-in"]);

const sharedUpdatedAt = computed(() => {
	const stamps = new Set(props.limits.filter(hasLimits).map((p) => p.updatedAt));
	return stamps.size === 1 ? [...stamps][0] : undefined;
});

const sharedUpdatedLabel = computed(() =>
	sharedUpdatedAt.value ? timeAgoUtc(sharedUpdatedAt.value) : ""
);

function hasLimits(p) {
	return normalizeSubscriptionWindows(p).length > 0;
}

function accountTitle(p) {
	return [usageProviderName(p.provider), p.accountName].filter(Boolean).join(" ");
}

function remainingClass(status) {
	if (status === "exhausted" || status === "critical") return "text-ink-red-6";
	if (status === "warning") return "text-ink-amber-6";
	return "text-ink-gray-7";
}

function resetTooltip(resetsAt) {
	return planLimitResetTitle(resetsAt) || undefined;
}

function logoKey(provider) {
	const key = normalizeProviderKey(provider);
	return key === "google" ? "gemini" : key;
}
</script>
