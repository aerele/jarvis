<template>
	<section
		class="jv-savings-card rounded-xl border transition-colors"
		:class="[
			collapsed
				? 'border-outline-gray-1 bg-surface-gray-1'
				: saved
				? 'jv-savings-card--saved border-outline-green-1 bg-surface-white'
				: 'border-outline-gray-1 bg-surface-gray-1',
		]"
		aria-label="Plan savings"
	>
		<!-- Collapsed bar -->
		<button
			v-if="collapsed"
			type="button"
			class="flex w-full items-center gap-3 px-5 py-3.5 text-left transition-colors hover:bg-surface-gray-2 rounded-xl"
			aria-expanded="false"
			@click="$emit('update:collapsed', false)"
		>
			<span class="text-xs font-semibold uppercase tracking-wider text-ink-gray-6">
				{{
					saved
						? `Saved with your plans · ${savings.days} ${
								savings.days === 1 ? "day" : "days"
						  }`
						: "Compare with subscription plans"
				}}
			</span>
			<strong v-if="saved" class="text-base font-semibold tabular-nums text-ink-green-3">
				{{ usageCost(savings.savedUsd) }}
			</strong>
			<FeatherIcon
				name="chevron-down"
				class="ml-auto size-4 shrink-0 text-ink-gray-5"
				aria-hidden="true"
			/>
		</button>

		<!-- Expanded savings hero -->
		<div v-else class="relative flex flex-col gap-6 p-4 sm:p-6">
			<div class="absolute right-4 top-4">
				<Button
					variant="ghost"
					size="sm"
					icon="chevron-up"
					aria-label="Hide plan savings"
					aria-expanded="true"
					@click="$emit('update:collapsed', true)"
				/>
			</div>

			<template v-if="saved">
				<div class="flex flex-wrap items-end justify-between gap-6 pr-8">
					<div class="min-w-0">
						<div
							class="text-xs font-semibold uppercase tracking-wider text-ink-gray-6"
						>
							Saved with your plans · {{ savings.days }}
							{{ savings.days === 1 ? "day" : "days" }}
						</div>
						<div
							class="mt-2 text-4xl font-bold leading-none tracking-tight tabular-nums text-ink-green-3 sm:text-5xl"
						>
							{{ usageCost(savings.savedUsd) }}
						</div>
						<div class="mt-2.5 text-base font-medium tabular-nums text-ink-gray-8">
							≈ {{ usageWholeCost(savings.yearlyUsd) }} a year at this pace
						</div>

						<!-- Single-provider plan picker -->
						<div v-if="single" class="mt-4 flex flex-wrap items-center gap-2.5">
							<span
								class="inline-flex items-center gap-1.5 text-sm font-medium text-ink-gray-8"
							>
								<ProviderLogo :provider="logoKey(single.provider)" :size="15" />
								{{ usageProviderName(single.provider) }}
							</span>
							<Select
								class="w-auto min-w-[190px] max-w-full [&>.grid]:grid-cols-[minmax(0,1fr)]"
								size="sm"
								variant="outline"
								:options="planOptions(single.provider)"
								:modelValue="single.planId"
								:aria-label="`Subscription plan for ${usageProviderName(
									single.provider
								)}`"
								@update:modelValue="
									(val) => val && $emit('plan', single.provider, val)
								"
							/>
						</div>
					</div>

					<!-- Right KPI cluster -->
					<dl class="grid w-full grid-cols-2 gap-x-8 gap-y-3 pt-2 sm:w-auto">
						<div
							v-if="savings.multiple !== null"
							class="col-span-2 flex flex-col items-start text-left sm:items-end sm:text-right"
						>
							<dt class="text-xs text-ink-gray-6">Value per $1</dt>
							<dd
								class="mt-0.5 text-3xl font-bold leading-none tracking-tight tabular-nums text-ink-green-3"
							>
								{{ formatMultiple(savings.multiple) }}×
							</dd>
						</div>
						<div v-if="savings.planUsd > 0" class="flex flex-col gap-0.5">
							<dt class="text-xs text-ink-gray-6">Paid for itself</dt>
							<dd class="text-sm font-semibold tabular-nums text-ink-gray-9">
								<template v-if="savings.paidOff">
									{{ formatPaidOffDate(savings.paidOff.date) }} · day
									{{ savings.paidOff.day }}
								</template>
								<template v-else>Not yet</template>
							</dd>
						</div>
						<div class="flex flex-col gap-0.5">
							<dt class="text-xs text-ink-gray-6">Saved a day</dt>
							<dd class="text-sm font-semibold tabular-nums text-ink-gray-9">
								{{ usageCost(savings.dailyUsd) }}
							</dd>
						</div>
					</dl>
				</div>

				<!-- Comparison bars: API price vs Your plans -->
				<div class="flex flex-col gap-2.5">
					<div
						class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 sm:grid-cols-[76px_minmax(0,1fr)_82px]"
					>
						<span class="order-1 text-xs text-ink-gray-6 sm:order-none"
							>API price</span
						>
						<div
							class="order-3 col-span-2 flex h-7 gap-0.5 sm:order-none sm:col-span-1"
							aria-hidden="true"
						>
							<span
								v-for="row in savings.covered"
								:key="row.provider"
								class="h-full rounded-sm transition-all duration-300"
								:style="{
									width: sharePct(row.apiUsd),
									backgroundColor: usageSeriesColor(row.provider),
								}"
							/>
						</div>
						<span
							class="order-2 text-right text-sm font-medium tabular-nums text-ink-gray-9 sm:order-none"
						>
							{{ usageCost(savings.coveredApiUsd) }}
						</span>
					</div>

					<div
						class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 sm:grid-cols-[76px_minmax(0,1fr)_82px]"
					>
						<span class="order-1 text-xs text-ink-gray-6 sm:order-none"
							>Your plans</span
						>
						<div
							class="order-3 col-span-2 flex h-7 gap-1 sm:order-none sm:col-span-1"
							aria-hidden="true"
						>
							<span
								v-if="savings.planUsd > 0"
								class="h-full rounded-sm bg-surface-gray-4 transition-all duration-300"
								:style="{ width: sharePct(savings.planUsd) }"
							/>
							<span
								class="jv-savings-hatched flex h-full items-center justify-center overflow-hidden rounded-sm border-2 border-dashed px-2 text-xs font-semibold tabular-nums text-ink-green-3 transition-all duration-300"
								:style="{ width: sharePct(savings.savedUsd) }"
							>
								<span class="truncate"
									>saved {{ usageCost(savings.savedUsd) }}</span
								>
							</span>
						</div>
						<span
							class="order-2 text-right text-sm font-medium tabular-nums text-ink-gray-9 sm:order-none"
						>
							{{ usageCost(savings.planUsd) }}
						</span>
					</div>
				</div>
			</template>

			<div v-else class="pr-8">
				<div class="text-xs font-semibold uppercase tracking-wider text-ink-gray-6">
					Your plans · {{ savings.days }} {{ savings.days === 1 ? "day" : "days" }}
				</div>
				<p class="mt-1 text-sm text-ink-gray-6">
					Select a subscription plan per provider to compare API-equivalent cost against
					plan fees.
				</p>
			</div>

			<!-- Multi-provider (or non-saving) breakdown cards -->
			<ul
				v-if="!single"
				class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3"
				aria-label="Plans by provider"
			>
				<li
					v-for="row in savings.rows"
					:key="row.provider"
					class="flex flex-col gap-2.5 rounded-lg border border-outline-gray-1 bg-surface-white p-3.5"
				>
					<div class="flex items-center justify-between gap-2">
						<span
							class="inline-flex items-center gap-1.5 truncate text-sm font-semibold text-ink-gray-9"
						>
							<ProviderLogo :provider="logoKey(row.provider)" :size="15" />
							{{ usageProviderName(row.provider) }}
						</span>
						<span
							class="shrink-0 whitespace-nowrap text-sm font-semibold tabular-nums"
							:class="
								row.savedUsd !== null && row.savedUsd > 0
									? 'text-ink-green-3'
									: 'text-ink-gray-6'
							"
						>
							<template v-if="row.savedUsd === null">API key</template>
							<template v-else-if="row.savedUsd > 0"
								>+{{ usageCost(row.savedUsd) }}</template
							>
							<template v-else>{{ usageCost(row.savedUsd) }}</template>
						</span>
					</div>
					<Select
						class="w-full [&>.grid]:grid-cols-[minmax(0,1fr)]"
						size="sm"
						variant="subtle"
						:options="planOptions(row.provider)"
						:modelValue="row.planId"
						:aria-label="`Subscription plan for ${usageProviderName(row.provider)}`"
						@update:modelValue="(val) => val && $emit('plan', row.provider, val)"
					/>
					<div
						class="flex items-center justify-between text-xs tabular-nums text-ink-gray-5"
					>
						<span>API {{ usageCost(row.apiUsd) }}</span>
						<span v-if="row.plan">Plan {{ usageCost(row.paidUsd) }}</span>
					</div>
				</li>
			</ul>
		</div>
	</section>
</template>

<script setup>
import { computed } from "vue";
import { Button, FeatherIcon, Select } from "frappe-ui";
import ProviderLogo from "@/components/ProviderLogo.vue";
import {
	API_KEY_PLAN_ID,
	USAGE_SUBSCRIPTION_PLANS,
	normalizeProviderKey,
	usageCost,
	usageProviderName,
	usageSeriesColor,
	usageWholeCost,
} from "@/utils/usageAnalytics";

const props = defineProps({
	savings: { type: Object, required: true },
	collapsed: { type: Boolean, default: false },
});

defineEmits(["update:collapsed", "plan"]);

const saved = computed(() => Number(props.savings?.savedUsd || 0) > 0);
const single = computed(() =>
	saved.value && props.savings.rows.length === 1 ? props.savings.rows[0] : null
);
const scale = computed(() =>
	Math.max(Number(props.savings?.coveredApiUsd || 0), Number(props.savings?.planUsd || 0))
);

function sharePct(value) {
	if (!scale.value) return "0%";
	return `${(Math.max(0, Number(value || 0)) / scale.value) * 100}%`;
}

function logoKey(provider) {
	const key = normalizeProviderKey(provider);
	if (key === "google") return "gemini";
	return key;
}

function planOptions(provider) {
	const key = normalizeProviderKey(provider);
	const plans = USAGE_SUBSCRIPTION_PLANS[key] || [];
	return [
		...plans.map((p) => ({
			label: `${p.name} · US$${
				Number.isInteger(p.monthlyUsd) ? p.monthlyUsd : p.monthlyUsd.toFixed(2)
			}/mo`,
			value: p.id,
		})),
		{ label: "API key (pay-as-you-go)", value: API_KEY_PLAN_ID },
	];
}

function formatMultiple(v) {
	return Number(v).toLocaleString("en-US", { maximumFractionDigits: 1 });
}

function formatPaidOffDate(dateStr) {
	const d = new Date(`${dateStr}T12:00:00Z`);
	if (Number.isNaN(d.getTime())) return dateStr;
	return new Intl.DateTimeFormat("en-US", {
		month: "short",
		day: "numeric",
		timeZone: "UTC",
	}).format(d);
}
</script>

<style scoped>
.jv-savings-card--saved {
	background-image: radial-gradient(70% 120% at 0% 0%, rgba(22, 163, 74, 0.1), transparent 70%),
		radial-gradient(50% 80% at 100% 100%, rgba(22, 163, 74, 0.08), transparent 70%);
}
:root[data-theme="dark"] .jv-savings-card--saved,
.jv-dark .jv-savings-card--saved {
	background-image: radial-gradient(70% 120% at 0% 0%, rgba(52, 211, 153, 0.14), transparent 70%),
		radial-gradient(50% 80% at 100% 100%, rgba(52, 211, 153, 0.1), transparent 70%);
}
.jv-savings-hatched {
	border-color: #16a34a;
	background: repeating-linear-gradient(
		-45deg,
		rgba(22, 163, 74, 0.12) 0 6px,
		transparent 6px 12px
	);
}
:root[data-theme="dark"] .jv-savings-hatched,
.jv-dark .jv-savings-hatched {
	border-color: #34d399;
	background: repeating-linear-gradient(
		-45deg,
		rgba(52, 211, 153, 0.16) 0 6px,
		transparent 6px 12px
	);
}
</style>
