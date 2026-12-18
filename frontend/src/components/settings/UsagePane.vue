<template>
	<SettingsPane title="Usage" :description="paneDescription" :error="paneError">
		<template #actions>
			<div class="pr-4">
				<Button
					variant="outline"
					size="sm"
					icon="refresh-cw"
					aria-label="Refresh usage"
					:loading="dashboardLoading"
					@click="refreshAll"
				/>
			</div>
		</template>

		<!-- Filters: a toolbar in the body (not the pane header) so the title keeps the
		     full header width and the controls wrap on a phone instead of running off it. -->
		<div
			class="mb-6 grid grid-cols-2 gap-2 sm:flex sm:flex-wrap sm:items-center"
			role="toolbar"
			aria-label="Usage filters"
		>
			<Select
				v-if="canSeeMetering"
				class="w-full sm:w-auto sm:min-w-[110px] [&>.grid]:grid-cols-[minmax(0,1fr)]"
				size="sm"
				variant="subtle"
				:options="scopeOptions"
				v-model="scope"
				aria-label="Usage scope"
			/>
			<Select
				v-if="agentOptions.length > 1"
				class="w-full sm:w-auto sm:min-w-[130px] [&>.grid]:grid-cols-[minmax(0,1fr)]"
				size="sm"
				variant="subtle"
				:options="agentOptions"
				v-model="agentId"
				aria-label="Filter by agent"
			/>
			<TabButtons v-model="metric" class="sm:ml-auto" :buttons="USAGE_METRICS" />
			<Select
				class="w-full sm:w-auto sm:min-w-[125px] [&>.grid]:grid-cols-[minmax(0,1fr)]"
				size="sm"
				variant="subtle"
				:options="USAGE_PERIODS"
				v-model="period"
				aria-label="Usage period"
			/>
		</div>

		<!-- Compact Context & Token Cap Strip (this chat + user/tenant limits) -->
		<div
			v-if="showStatusStrip"
			class="mb-6 flex flex-col gap-3 rounded-lg border border-outline-gray-1 bg-surface-gray-1 px-4 py-3"
		>
			<div v-if="usage" class="flex flex-wrap items-center justify-between gap-2 text-xs">
				<span class="text-ink-gray-6">
					This chat:
					<strong class="font-medium text-ink-gray-9">{{ context.text }}</strong>
				</span>
				<span v-if="s" class="text-ink-gray-5 tabular-nums">
					{{ s.msgCount }} messages · {{ usage.chat_tool_calls ?? 0 }} tool calls ·
					{{ s.convCount }} conversations
				</span>
			</div>

			<div
				v-if="hasMeasured && measured.monthly_token_limit > 0"
				class="flex flex-col gap-1.5"
			>
				<div class="h-1.5 overflow-hidden rounded-full bg-surface-gray-3">
					<div
						class="h-full rounded-full bg-surface-gray-7 transition-all"
						:style="{ width: measuredPct + '%' }"
					/>
				</div>
				<div
					class="flex items-center justify-between text-xs text-ink-gray-5 tabular-nums"
				>
					<span>
						{{ fmtTokens(limitUsage.used) }} of
						{{ fmtTokens(measured.monthly_token_limit) }} {{ limitUsage.label }},
						{{ measuredPct }}%
					</span>
					<span v-if="measured.last_usage_at">
						Last activity {{ timeAgo(measured.last_usage_at) }}
					</span>
				</div>
			</div>

			<div v-else-if="usage && usage.budget_monthly" class="flex flex-col gap-1.5">
				<div class="h-1.5 overflow-hidden rounded-full bg-surface-gray-3">
					<div
						class="h-full rounded-full bg-surface-gray-7 transition-all"
						:style="{ width: usagePct + '%' }"
					/>
				</div>
				<div class="text-xs text-ink-gray-5 tabular-nums">
					{{ fmtTokens(usage.month_tokens) }} of
					{{ fmtTokens(usage.budget_monthly) }} this month, {{ usagePct }}%
				</div>
			</div>
		</div>

		<!-- Loading placeholder before first dashboard response -->
		<div
			v-if="dashboardLoading && !effectiveDashboard"
			class="flex flex-col gap-4 py-4"
			role="status"
		>
			<div class="h-32 animate-pulse rounded-xl bg-surface-gray-2" />
			<div class="h-48 animate-pulse rounded-xl bg-surface-gray-2" />
		</div>

		<!-- Dashboard load error -->
		<div
			v-else-if="dashboardError && !effectiveDashboard"
			class="flex flex-col items-start gap-3 rounded-lg border border-outline-gray-1 bg-surface-gray-1 p-5"
		>
			<p class="text-sm text-ink-gray-7">Could not load usage analytics right now.</p>
			<Button
				variant="subtle"
				size="sm"
				label="Retry"
				iconLeft="refresh-cw"
				:loading="dashboardLoading"
				@click="loadDashboard"
			/>
		</div>

		<!-- Savings Band + Usage Report -->
		<div
			v-else-if="effectiveDashboard"
			class="flex flex-col gap-8 transition-opacity duration-150"
			:class="{ 'opacity-60 pointer-events-none': dashboardLoading }"
		>
			<UsageSavingsBand
				v-if="savings && savings.rows.length"
				:savings="savings"
				:collapsed="savingsCollapsed"
				@update:collapsed="setSavingsCollapsed"
				@plan="choosePlan"
			/>

			<UsageReport
				:result="effectiveDashboard"
				:metric="metric"
				:dark="dark"
				:per-model-limits="perModel"
			/>
		</div>

		<!-- Tenant-wide pool status and metered cost (Admin / System Manager only) -->
		<template v-if="canSeeMetering">
			<hr class="my-8 border-outline-gray-1" />

			<h3 class="text-base font-semibold text-ink-gray-9">Workspace pool</h3>
			<p class="mt-1 text-p-sm text-ink-gray-6">
				Status and metered cost for the model pool this workspace shares.
			</p>

			<div class="mt-4 flex flex-col gap-4">
				<div class="rounded-lg border border-outline-gray-1 bg-surface-white p-4">
					<h4 class="text-sm font-semibold text-ink-gray-9">Status</h4>
					<div class="mt-2">
						<KvRow label="Mode" :value="modeLabel" />
						<KvRow label="Sync" :value="syncLabel" />
						<KvRow
							v-if="meteringSync.last_sync_at"
							label="Last sync"
							:value="meteringSync.last_sync_at"
						/>
					</div>
				</div>

				<div class="rounded-lg border border-outline-gray-1 bg-surface-white p-4">
					<h4 class="text-sm font-semibold text-ink-gray-9">Active pool</h4>
					<div class="mt-2">
						<KvRow label="Preset" :value="meteringConfig.preset || 'Custom'" />
						<KvRow
							label="Routing"
							:value="meteringConfig.routing_mode || 'failover'"
						/>
					</div>
					<div class="mt-2 flex flex-col gap-2">
						<div
							v-for="(m, i) in meteringConfig.models || []"
							:key="i"
							class="flex items-center justify-between gap-4 text-sm text-ink-gray-8"
						>
							<span>{{ m.provider }} · {{ m.model }}</span>
							<Badge
								:label="i === 0 ? 'runs every turn' : 'backup'"
								:theme="i === 0 ? 'blue' : 'gray'"
								variant="subtle"
							/>
						</div>
					</div>
				</div>

				<div class="rounded-lg border border-outline-gray-1 bg-surface-white p-4">
					<h4 class="flex items-center gap-2 text-sm font-semibold text-ink-gray-9">
						Metered cost
						<span class="text-p-sm font-normal text-ink-gray-5">
							· {{ meteringUsage.period || "current period" }}
						</span>
					</h4>
					<Button
						v-if="meteringUsageError"
						class="mt-2"
						variant="subtle"
						label="Retry"
						iconLeft="refresh-cw"
						:loading="meteringLoading"
						@click="loadMetering"
					/>
					<p
						v-else-if="!meteringUsage.applicable"
						class="mt-2 text-p-sm text-ink-gray-5"
					>
						Metering comes from the managed proxy. This tenant's models are called
						straight from its container, so there is no proxy to meter.
					</p>
					<template v-else>
						<div class="mt-2 grid grid-cols-3 gap-4">
							<div class="rounded-md border border-outline-gray-1 p-3.5">
								<div class="text-xl font-medium tabular-nums text-ink-gray-9">
									{{ meteringUsage.tokens_in }}
								</div>
								<div class="mt-1 text-xs text-ink-gray-6">Tokens in</div>
							</div>
							<div class="rounded-md border border-outline-gray-1 p-3.5">
								<div class="text-xl font-medium tabular-nums text-ink-gray-9">
									{{ meteringUsage.tokens_out }}
								</div>
								<div class="mt-1 text-xs text-ink-gray-6">Tokens out</div>
							</div>
							<div class="rounded-md border border-outline-gray-1 p-3.5">
								<div class="text-xl font-medium tabular-nums text-ink-gray-9">
									{{ formatUsd(meteringUsage.cost_usd) }}
								</div>
								<div class="mt-1 text-xs text-ink-gray-6">Cost</div>
							</div>
						</div>
						<div class="mt-4 flex flex-col gap-4">
							<div v-if="perModelSpec">
								<h4 class="mb-1 text-sm font-medium text-ink-gray-7">
									Tokens by model
								</h4>
								<JvChart :spec="perModelSpec" :dark="dark" />
							</div>
							<div v-if="perModelCostSpec">
								<h4 class="mb-1 text-sm font-medium text-ink-gray-7">
									Cost by model
								</h4>
								<JvChart :spec="perModelCostSpec" :dark="dark" />
							</div>
							<EChart v-if="gaugeOption" :option="gaugeOption" />
						</div>
					</template>
				</div>
			</div>
		</template>
	</SettingsPane>
</template>

<script setup>
import { ref, computed, watch } from "vue";
import { Badge, Button, Select, TabButtons } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import { timeAgo } from "@/utils/datetime";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import KvRow from "@/components/settings/KvRow.vue";
import UsageSavingsBand from "@/components/settings/UsageSavingsBand.vue";
import UsageReport from "@/components/settings/UsageReport.vue";
import JvChart from "@/charts/JvChart.vue";
import EChart from "@/charts/EChart.vue";
import { budgetGaugeOption, perModelBarSpec, formatUsd } from "@/charts/usageCharts.js";
import { humaniseSyncStatus } from "@/lib/syncStatus";
import { fmtTokens, contextReading, limitWindow } from "@/lib/tokens.js";
import { connectionModeLabel } from "@/llm/pool";
import { useJarvisTheme } from "@/theme";
import { useKeptAlive } from "@/composables/useKeptAlive";
import {
	USAGE_METRICS,
	USAGE_PERIODS,
	computeUsageSavings,
	normalizeProviderKey,
} from "@/utils/usageAnalytics";
import * as api from "@/api";

const PLANS_STORAGE_KEY = "jarvis:usage-plans";
const COLLAPSED_STORAGE_KEY = "jarvis:usage-savings-collapsed";

function readStoredPlans() {
	try {
		const raw = localStorage.getItem(PLANS_STORAGE_KEY);
		const parsed = raw ? JSON.parse(raw) : {};
		return parsed && typeof parsed === "object" ? parsed : {};
	} catch {
		return {};
	}
}

function readStoredCollapsed() {
	try {
		const raw = localStorage.getItem(COLLAPSED_STORAGE_KEY);
		if (raw === "true") return true;
		if (raw === "false") return false;
		return null;
	} catch {
		return null;
	}
}

const shell = useShellStore();
const s = computed(() => shell.chatContext?.sessionStats || null);
const { effectiveDark: dark } = useJarvisTheme();

const isSM = !!window.is_system_manager;
const isAdmin = !!window.is_jarvis_admin;
const canSeeMetering = isSM || isAdmin;

const paneDescription = computed(() =>
	canSeeMetering
		? "Usage, API cost estimates, and workspace pool."
		: "API cost estimates, token usage, and plan savings."
);

// ---- Filter controls -------------------------------------------------------
const metric = ref("cost");
const period = ref("30d");
const scope = ref("me");
const agentId = ref("all");

const scopeOptions = [
	{ label: "My usage", value: "me" },
	{ label: "Workspace", value: "workspace" },
];

// ---- Legacy per-chat context + token limit counters ------------------------
const usage = ref(null);
const measured = computed(() => (usage.value && usage.value.measured) || null);
const hasMeasured = computed(() => !!(measured.value && Number(measured.value.total_tokens || 0)));
const context = computed(() => contextReading(usage.value));
const limitUsage = computed(() => limitWindow(measured.value));
const measuredPct = computed(() => {
	const m = measured.value;
	if (!m || !m.monthly_token_limit) return 0;
	return Math.min(
		100,
		Math.round((limitUsage.value.used / Number(m.monthly_token_limit)) * 100)
	);
});
const perModel = computed(() => (measured.value && measured.value.per_model) || []);
const usagePct = computed(() => {
	const u = usage.value;
	if (!u || !u.budget_monthly) return 0;
	return Math.min(100, Math.round((u.month_tokens / u.budget_monthly) * 100));
});
const showStatusStrip = computed(
	() => !!(usage.value || (hasMeasured.value && measured.value?.monthly_token_limit > 0))
);

async function loadUsage() {
	try {
		usage.value = await api.getUsage(shell.chatContext?.conversationId);
		return true;
	} catch {
		usage.value = null;
		return false;
	}
}

// ---- Usage analytics dashboard -------------------------------------------
const dashboard = ref(null);
const dashboardLoading = ref(false);
const dashboardError = ref(false);
const planChoices = ref(readStoredPlans());
const storedCollapsedPref = ref(readStoredCollapsed());

async function loadDashboard() {
	if (typeof api.getUsageDashboard !== "function") return true;
	dashboardLoading.value = true;
	dashboardError.value = false;
	try {
		const res = await api.getUsageDashboard({
			period: period.value,
			agentId: agentId.value === "all" ? "" : agentId.value,
			scope: canSeeMetering ? scope.value : "me",
		});
		if (res) {
			dashboard.value = res;
		}
		return true;
	} catch {
		dashboardError.value = true;
		return false;
	} finally {
		dashboardLoading.value = false;
	}
}

// Fallback synthesis if backend returned nothing yet (or partial mock) while getUsage has measured rows
const effectiveDashboard = computed(() => {
	if (dashboard.value) return dashboard.value;
	const m = measured.value;
	if (!m || !Number(m.total_tokens || 0)) return null;
	const models = (m.per_model || []).map((row) => ({
		provider: "other",
		model: row.model,
		uncachedInput: Number(row.month_input_tokens || 0),
		cachedInput: null,
		cacheCreation: null,
		output: Number(row.month_output_tokens || 0),
		processedTokens: Number(row.month_tokens || 0),
		estimatedCostUsd: null,
		share: m.month_tokens > 0 ? Number(row.month_tokens || 0) / Number(m.month_tokens) : 0,
	}));
	return {
		period: period.value,
		scope: "me",
		availableAgents: [],
		subscriptionProviders: [],
		collectionStartedAt: new Date().toISOString(),
		updatedAt: m.last_usage_at || null,
		totals: {
			uncachedInput: Number(m.month_input_tokens || 0),
			cachedInput: null,
			cacheCreation: null,
			output: Number(m.month_output_tokens || 0),
			processedTokens: Number(m.month_tokens || 0),
			estimatedCostUsd: null,
			sessions: s.value ? s.value.convCount || 0 : 0,
			userMessages: s.value ? s.value.userMsgCount || 0 : 0,
			assistantMessages: s.value ? s.value.assistantMsgCount || 0 : 0,
			turns: s.value ? s.value.assistantMsgCount || 0 : 0,
			missingUsageTurns: 0,
			estimatedOutputTurns: 0,
			unpricedRecords: models.length,
		},
		daily: [],
		providerDaily: [],
		models,
		agents: [],
	};
});

const agentOptions = computed(() => {
	const list = effectiveDashboard.value?.availableAgents || [];
	return [
		{ label: "All agents", value: "all" },
		...list.map((a) => ({ label: a.label, value: a.id })),
	];
});

const savings = computed(() => computeUsageSavings(effectiveDashboard.value, planChoices.value));

const savingsCollapsed = computed(() => {
	if (storedCollapsedPref.value !== null) return storedCollapsedPref.value;
	// Default expanded when user has subscription savings, collapsed when comparing pure API-key usage
	const subs = effectiveDashboard.value?.subscriptionProviders || [];
	return !(subs.length > 0 && (savings.value?.savedUsd || 0) > 0);
});

function setSavingsCollapsed(val) {
	storedCollapsedPref.value = !!val;
	try {
		localStorage.setItem(COLLAPSED_STORAGE_KEY, String(!!val));
	} catch {
		/* ignore */
	}
}

function choosePlan(provider, planId) {
	const key = normalizeProviderKey(provider);
	planChoices.value = { ...planChoices.value, [key]: planId };
	try {
		localStorage.setItem(PLANS_STORAGE_KEY, JSON.stringify(planChoices.value));
	} catch {
		/* ignore */
	}
}

// ---- Workspace pool status/cost (admin/SM only) ----------------------------
const meteringConfig = ref({ models: [], proxy_active: 0 });
const meteringUsage = ref({ applicable: false, per_model: [], used_vs_limit: {} });
const meteringSync = ref({});
const meteringUsageError = ref(false);
const meteringLoading = ref(false);

const paneError = computed(() =>
	meteringUsageError.value ? "Usage is unavailable right now." : ""
);

const modeLabel = computed(() =>
	connectionModeLabel(
		meteringConfig.value.proxy_active,
		(meteringConfig.value.models || []).filter((m) => m.enabled !== false).length
	)
);
const syncLabel = computed(() => humaniseSyncStatus(meteringSync.value.last_sync_status).text);

const perModelSpec = computed(() =>
	(meteringUsage.value.per_model || []).length
		? perModelBarSpec(meteringUsage.value.per_model, "tokens")
		: null
);
const perModelCostSpec = computed(() =>
	(meteringUsage.value.per_model || []).length
		? perModelBarSpec(meteringUsage.value.per_model, "cost")
		: null
);
const gaugeOption = computed(() => {
	const uv = meteringUsage.value.used_vs_limit || {};
	return budgetGaugeOption(uv.used_usd, uv.limit_usd, dark.value);
});

async function loadMeteringField(fetchFn, target) {
	try {
		target.value = (await fetchFn()) || target.value;
		return true;
	} catch {
		return false;
	}
}

async function loadMetering() {
	meteringLoading.value = true;
	meteringUsageError.value = false;
	const results = await Promise.all([
		loadMeteringField(api.getLlmConfig, meteringConfig),
		loadMeteringField(api.getLlmUsage, meteringUsage),
		loadMeteringField(api.getLlmSyncStatus, meteringSync),
	]);
	if (results.includes(false)) meteringUsageError.value = true;
	meteringLoading.value = false;
	return !results.includes(false);
}

async function refreshAll() {
	await Promise.all([loadUsage(), loadDashboard(), canSeeMetering ? loadMetering() : true]);
}

const { isActive, markStale } = useKeptAlive(async () => {
	const results = await Promise.all([
		loadUsage(),
		loadDashboard(),
		canSeeMetering ? loadMetering() : true,
	]);
	return !results.includes(false);
});

watch(
	() => shell.chatContext?.conversationId,
	() => (isActive() ? loadUsage() : markStale())
);

watch([period, agentId, scope], () => {
	if (isActive()) loadDashboard();
	else markStale();
});
</script>
