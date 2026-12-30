<template>
	<SettingsPane title="Usage" description="Current limits and usage history.">
		<template #actions>
			<Button
				variant="outline"
				size="sm"
				icon="refresh-cw"
				label="Refresh usage"
				class="mr-8 focus-visible:ring-2 focus-visible:ring-outline-gray-4 sm:mr-2"
				:class="{ 'cursor-wait [&_svg]:motion-safe:animate-spin': dashboardLoading }"
				:aria-disabled="dashboardLoading"
				@click="!dashboardLoading && refreshAll({ retry: true })"
			/>
		</template>

		<div
			v-if="showSectionToggle || isAdmin"
			class="mb-4 flex flex-wrap items-center justify-between gap-2"
			data-testid="usage-top-bar"
		>
			<div v-if="showSectionToggle" data-testid="usage-section-toggle">
				<TabButtons
					:model-value="showingUsers ? '' : selectedSection"
					:buttons="usageSectionOptions"
					aria-label="Usage section"
					@update:model-value="selectSection"
				/>
			</div>
			<div v-else-if="showingUsers">
				<Button
					variant="ghost"
					size="sm"
					iconLeft="arrow-left"
					label="Back to usage"
					@click="showingUsers = false"
				/>
			</div>
			<Button
				v-if="isAdmin"
				class="ml-auto"
				:variant="showingUsers ? 'subtle' : 'outline'"
				size="sm"
				iconLeft="users"
				label="Users & limits"
				:aria-pressed="showingUsers"
				data-testid="users-limits-button"
				@click="showingUsers = !showingUsers"
			/>
		</div>

		<UsageUsersSection
			v-if="showingUsers && isAdmin"
			ref="usersSectionRef"
			:show-sync-action="true"
		/>

		<template v-else>
			<section
				v-if="
					showStatusStrip ||
					(activeSection === 'subscription' && (planLimits.length || planLimitsState)) ||
					(activeSection === 'api_key' &&
						canSeeWorkspaceUsage &&
						(hasCredit || creditState))
				"
				class="mb-6 flex flex-col gap-3 border-b border-outline-gray-1 pb-4"
				aria-label="Current limits"
			>
				<h3 class="text-base font-semibold text-ink-gray-9">Current limits</h3>

				<!-- The token limits set in Jarvis -->
				<div
					v-if="showStatusStrip"
					class="flex flex-col gap-3 rounded-lg border border-outline-gray-1 bg-surface-gray-1 px-4 py-3"
				>
					<div
						v-if="hasConfiguredLimit"
						class="flex flex-col gap-1.5"
						data-testid="configured-limit"
					>
						<div
							class="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-xs tabular-nums"
						>
							<span class="text-ink-gray-7">{{ limitTitle }}</span>
							<span class="font-medium text-ink-gray-8">
								{{
									remainingLimitText(
										limitUsage.used,
										measured.monthly_token_limit
									)
								}}
							</span>
						</div>
						<UsageLimitBar :used-pct="rawMeasuredPct" :aria-label="limitTitle" />
						<div
							class="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-xs text-ink-gray-6 tabular-nums"
						>
							<span>
								{{ fmtTokens(limitUsage.used) }} of
								{{ fmtTokens(measured.monthly_token_limit) }}
								{{ limitUsage.label }}, {{ measuredPct }}%
								<template v-if="allTimeText(measured)">
									· {{ allTimeText(measured) }}
								</template>
							</span>
							<span v-if="measured.last_usage_at">
								Last usage {{ timeAgo(measured.last_usage_at) }}
							</span>
						</div>
					</div>

					<div v-else-if="hasMonthlyBudget" class="flex flex-col gap-1.5">
						<UsageLimitBar :used-pct="rawUsagePct" aria-label="Monthly token budget" />
						<div
							class="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-xs text-ink-gray-6 tabular-nums"
						>
							<span>
								{{ fmtTokens(usage.month_tokens) }} of
								{{ fmtTokens(usage.budget_monthly) }} this month, {{ usagePct }}%
							</span>
							<span>{{
								remainingLimitText(usage.month_tokens, usage.budget_monthly)
							}}</span>
						</div>
					</div>

					<!-- Per-model monthly limits: only the models that have one -->
					<div
						v-for="m in cappedModels"
						:key="m.model"
						class="flex flex-col gap-1.5"
						data-testid="model-limit"
					>
						<div
							class="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-xs"
						>
							<span class="min-w-0 break-words text-ink-gray-7">{{
								modelDisplayLabel(m.model)
							}}</span>
							<span class="shrink-0 font-medium tabular-nums text-ink-gray-8">
								{{ remainingLimitText(m.month_tokens, m.monthly_token_limit) }}
							</span>
						</div>
						<UsageLimitBar
							:used-pct="m.rawPct"
							:aria-label="`${modelDisplayLabel(m.model)} monthly token limit`"
						/>
						<div class="text-xs text-ink-gray-6 tabular-nums">
							{{ fmtTokens(m.month_tokens) }} of
							{{ fmtTokens(m.monthly_token_limit) }} this month, {{ m.pct }}%
						</div>
					</div>
				</div>

				<UsagePlans
					v-if="activeSection === 'subscription' && planLimits.length"
					:limits="planLimits"
					@sign-in="shell.openSettings('aimodels')"
				/>
				<UsageUnavailable
					v-else-if="activeSection === 'subscription' && planLimitsState === 'failed'"
					title="Plan limits are not available"
					description="We could not read them from your provider. Some plans do not share them."
					data-testid="plan-limits-error"
					@retry="loadPlanLimits({ retry: true })"
				/>
				<p
					v-else-if="activeSection === 'subscription' && planLimitsState"
					class="flex items-center gap-2 text-sm text-ink-gray-6"
					role="status"
					data-testid="plan-limits-note"
				>
					<JvSpinner aria-hidden="true" />
					Checking plan limits…
				</p>

				<!-- Authorized workspace API credit balances & key spending limits -->
				<UsageProviderBalances
					v-if="activeSection === 'api_key' && canSeeWorkspaceUsage && hasCredit"
					:providers="providerBalances"
					:updated-at="providerBalancesUpdatedAt"
				/>
				<UsageUnavailable
					v-else-if="activeSection === 'api_key' && creditState === 'failed'"
					title="API credit is not available"
					description="We could not read it from your provider just now."
					data-testid="api-credit-error"
					@retry="loadProviderBalances({ retry: true })"
				/>
				<p
					v-else-if="activeSection === 'api_key' && creditState"
					class="flex items-center gap-2 text-sm text-ink-gray-6"
					role="status"
					data-testid="api-credit-note"
				>
					<JvSpinner aria-hidden="true" />
					Checking API credit…
				</p>
			</section>

			<div
				class="mb-4 grid grid-cols-[repeat(auto-fit,minmax(min(100%,7.5rem),1fr))] gap-2 sm:flex sm:flex-wrap sm:items-center"
				role="group"
				aria-label="Usage history filters"
			>
				<Select
					v-if="canSeeWorkspaceUsage"
					class="w-full min-w-0 sm:w-auto sm:min-w-[110px] [&>.grid]:grid-cols-[minmax(0,1fr)]"
					size="sm"
					variant="subtle"
					:options="scopeOptions"
					v-model="scope"
					aria-label="Usage scope"
				/>
				<Select
					class="w-full min-w-0 sm:w-auto sm:min-w-[125px] [&>.grid]:grid-cols-[minmax(0,1fr)]"
					size="sm"
					variant="subtle"
					:options="USAGE_PERIODS"
					v-model="period"
					aria-label="Usage period"
				/>
			</div>

			<p class="sr-only" role="status">
				{{ dashboardLoading && dashboard ? "Refreshing usage history" : "" }}
			</p>
			<!-- The spinner announces itself, so the line above stays empty here. -->
			<div
				v-if="dashboardLoading && !dashboard"
				class="grid place-items-center py-10"
				data-testid="usage-loading"
			>
				<JvSpinner label="Loading your usage…" />
			</div>

			<!-- Dashboard load error -->
			<div
				v-else-if="dashboardError && !dashboard"
				class="flex flex-col items-start gap-3 rounded-lg border border-outline-gray-1 bg-surface-gray-1 p-5"
				data-testid="dashboard-error"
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

			<!-- Usage history of the section on screen -->
			<div
				v-else-if="historyResult"
				class="flex min-w-0 flex-col gap-4"
				:aria-busy="dashboardLoading"
			>
				<div
					v-if="dashboardRefreshError"
					class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-outline-gray-1 bg-surface-gray-1 px-4 py-2.5 text-xs text-ink-gray-6"
					role="status"
					data-testid="dashboard-stale-notice"
				>
					<span>Could not refresh usage analytics. Showing previously loaded data.</span>
					<Button
						variant="subtle"
						size="sm"
						label="Retry"
						iconLeft="refresh-cw"
						:loading="dashboardLoading"
						@click="loadDashboard"
					/>
				</div>

				<UsageReport
					:result="historyResult"
					:dark="dark"
					:empty-message="historyEmptyMessage"
				/>
				<p
					v-if="unknownAuthNote"
					class="text-xs text-ink-gray-6"
					data-testid="unknown-auth-note"
				>
					{{ unknownAuthNote }}
				</p>
			</div>
		</template>
	</SettingsPane>
</template>

<script setup>
import { ref, computed, watch, onDeactivated, onUnmounted } from "vue";
import { Button, Select, TabButtons } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import { timeAgo } from "@/utils/datetime";
import JvSpinner from "@/components/JvSpinner.vue";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import UsageLimitBar from "@/components/settings/UsageLimitBar.vue";
import UsagePlans from "@/components/settings/UsagePlans.vue";
import UsageProviderBalances from "@/components/settings/UsageProviderBalances.vue";
import UsageReport from "@/components/settings/UsageReport.vue";
import UsageUnavailable from "@/components/settings/UsageUnavailable.vue";
import UsageUsersSection from "@/components/settings/UsageUsersSection.vue";
import { allTimeText, fmtTokens, limitWindow, LIMIT_PERIOD_OPTIONS } from "@/lib/tokens.js";
import { modelDisplayLabel } from "@/utils/usageModel";
import { useJarvisTheme } from "@/theme";
import { useKeptAlive } from "@/composables/useKeptAlive";
import { useProviderRefresh } from "@/composables/useProviderRefresh";
import { useReread } from "@/composables/useReread";
import {
	hasCreditToShow,
	USAGE_PERIODS,
	isValidBalancePayload,
	isValidDashboardPayload,
	normalizeProviderKey,
} from "@/utils/usageAnalytics";
import * as api from "@/api";

const shell = useShellStore();
const { effectiveDark: dark } = useJarvisTheme();

const isSM = !!window.is_system_manager;
const isAdmin = !!window.is_jarvis_admin;
const canSeeWorkspaceUsage = isSM || isAdmin;

// ---- Filter controls & section selection ---------------------------------
const period = ref("30d");
const scope = ref("me");
const selectedSection = ref("subscription");
const showingUsers = ref(isAdmin && shell.settingsSection === "usageadmin");
const usersSectionRef = ref(null);

function selectSection(section) {
	selectedSection.value = section;
	showingUsers.value = false;
}

const scopeOptions = [
	{ label: "My usage", value: "me" },
	{ label: "Workspace", value: "workspace" },
];

// ---- Request sequencing & lifecycle ----------------------------------------
let unmounted = false;
let usageReqId = 0;
let dashboardReqId = 0;
let planLimitsReqId = 0;
let providerBalancesReqId = 0;
let usagePending = 0;
let dashboardPending = 0;
let planLimitsPending = 0;
let providerBalancesPending = 0;

function rawPct(num, den) {
	const d = Number(den);
	if (!Number.isFinite(d) || d <= 0) return 0;
	const n = Math.max(0, Number(num) || 0);
	return (n / d) * 100;
}

function clampPct(num, den) {
	return Math.min(100, Math.round(rawPct(num, den)));
}

function remainingLimitText(usedVal, limitVal) {
	const limit = Number(limitVal);
	const used = Math.max(0, Number(usedVal) || 0);
	if (!Number.isFinite(limit) || limit <= 0) return "";
	if (used > limit) return `${fmtTokens(used - limit)} over limit`;
	if (used === limit) return "Limit reached";
	return `${fmtTokens(limit - used)} remaining`;
}

// ---- Token limits set in Jarvis --------------------------------------------
const usage = ref(null);
const measured = computed(() => (usage.value && usage.value.measured) || null);
const hasConfiguredLimit = computed(
	() => !!(measured.value && Number(measured.value.monthly_token_limit) > 0)
);
const limitUsage = computed(() => limitWindow(measured.value));
const limitTitle = computed(() => {
	const period = LIMIT_PERIOD_OPTIONS.find(
		({ value }) => value === measured.value?.limit_period
	);
	return `${period?.label || "All time"} token limit`;
});
const rawMeasuredPct = computed(() =>
	rawPct(limitUsage.value.used, measured.value?.monthly_token_limit)
);
const measuredPct = computed(() =>
	clampPct(limitUsage.value.used, measured.value?.monthly_token_limit)
);
const rawUsagePct = computed(() => rawPct(usage.value?.month_tokens, usage.value?.budget_monthly));
const usagePct = computed(() => clampPct(usage.value?.month_tokens, usage.value?.budget_monthly));
// Models with their own monthly cap, and how much of it this month used.
const cappedModels = computed(() =>
	((measured.value && measured.value.per_model) || [])
		.filter((m) => Number(m.monthly_token_limit) > 0)
		.map((m) => ({
			...m,
			rawPct: rawPct(m.month_tokens, m.monthly_token_limit),
			pct: clampPct(m.month_tokens, m.monthly_token_limit),
		}))
);
const hasMonthlyBudget = computed(() => Number(usage.value?.budget_monthly) > 0);
const showStatusStrip = computed(
	() => hasConfiguredLimit.value || hasMonthlyBudget.value || cappedModels.value.length > 0
);

async function loadUsage() {
	const reqId = ++usageReqId;
	usagePending++;
	try {
		const res = await api.getUsage();
		if (unmounted || reqId !== usageReqId) return false;
		usage.value = res;
		return true;
	} catch {
		if (unmounted || reqId !== usageReqId) return false;
		usage.value = null;
		return false;
	} finally {
		usagePending = Math.max(0, usagePending - 1);
	}
}

// ---- Usage analytics dashboard -------------------------------------------
const dashboard = ref(null);
const dashboardLoadedKey = ref("");
const dashboardLoading = ref(false);
const dashboardError = ref(false);
const dashboardRefreshError = ref(false);

const hasSubscriptionSection = computed(
	() =>
		planLimits.value.length > 0 ||
		(dashboard.value?.subscriptionProviders || []).length > 0 ||
		Number(dashboard.value?.subscription?.totals?.turns || 0) > 0
);

const hasApiKeySection = computed(
	() =>
		(canSeeWorkspaceUsage && providerBalances.value.length > 0) ||
		(canSeeWorkspaceUsage && (dashboard.value?.apiBalanceProviders || []).length > 0) ||
		(dashboard.value?.apiKeyProviders || []).length > 0 ||
		Number(dashboard.value?.apiKey?.totals?.turns || 0) > 0
);

// Members see their own usage as a whole: how the workspace pays for it is for admins.
const usageSectionOptions = computed(() => {
	const opts = [];
	if (!canSeeWorkspaceUsage) return opts;
	if (hasSubscriptionSection.value) {
		opts.push({ label: "Chat subscription", value: "subscription" });
	}
	if (hasApiKeySection.value) {
		opts.push({ label: "API keys", value: "api_key" });
	}
	return opts;
});

const showSectionToggle = computed(() => usageSectionOptions.value.length > 1);

const activeSection = computed(() => {
	const opts = usageSectionOptions.value;
	if (opts.some((o) => o.value === selectedSection.value)) return selectedSection.value;
	return opts.length ? opts[0].value : null;
});

// With both sections on the page each shows its own turns. With one, it shows everything.
const historyResult = computed(() => {
	const r = dashboard.value;
	if (!r || !showSectionToggle.value) return r;
	return { ...r, ...(activeSection.value === "subscription" ? r.subscription : r.apiKey) };
});

const historyEmptyMessage = computed(() => {
	if (!showSectionToggle.value) return "No usage in this period yet.";
	return activeSection.value === "subscription"
		? "No subscription usage in this period yet."
		: "No API-key usage in this period yet.";
});

const unknownAuthNote = computed(() => {
	const tokens = Number(dashboard.value?.unknownAuthTokens || 0);
	if (!showSectionToggle.value || tokens <= 0) return "";
	return `${fmtTokens(
		tokens
	)} more tokens in this period have no recorded sign-in type, so neither section includes them.`;
});

async function loadDashboard() {
	if (typeof api.getUsageDashboard !== "function") return true;
	const requestedPeriod = period.value;
	const requestedScope = canSeeWorkspaceUsage ? scope.value : "me";
	const filterKey = `${requestedPeriod}|${requestedScope}`;
	const isSameFilter = dashboard.value !== null && dashboardLoadedKey.value === filterKey;

	// Never expose a previous scope/filter's data while loading or after failure of a new filter.
	if (!isSameFilter) {
		dashboard.value = null;
		dashboardLoadedKey.value = "";
	}

	const reqId = ++dashboardReqId;
	dashboardPending++;
	dashboardLoading.value = true;
	dashboardError.value = false;
	dashboardRefreshError.value = false;

	try {
		const res = await api.getUsageDashboard({
			period: requestedPeriod,
			scope: requestedScope,
		});
		if (unmounted || reqId !== dashboardReqId) return false;

		if (!isValidDashboardPayload(res)) {
			if (isSameFilter && dashboard.value) {
				dashboardRefreshError.value = true;
			} else {
				dashboard.value = null;
				dashboardLoadedKey.value = "";
				dashboardError.value = true;
			}
			return false;
		}

		dashboard.value = res;
		dashboardLoadedKey.value = filterKey;
		dashboardError.value = false;
		dashboardRefreshError.value = false;
		return true;
	} catch {
		if (unmounted || reqId !== dashboardReqId) return false;
		if (isSameFilter && dashboard.value) {
			dashboardRefreshError.value = true;
		} else {
			dashboard.value = null;
			dashboardLoadedKey.value = "";
			dashboardError.value = true;
		}
		return false;
	} finally {
		dashboardPending = Math.max(0, dashboardPending - 1);
		if (!unmounted && reqId === dashboardReqId) {
			dashboardLoading.value = false;
		}
	}
}

// ---- Plan limits & API credit balances -------------------------------------
// Read independently of historical analytics so provider failures never hide usage.
const MAX_BALANCE_RETRIES = 6;
const BASE_BALANCE_RETRY_MS = 15000;
const MAX_BALANCE_RETRY_MS = 300000;

// A background read on the server can take about 20 seconds.
const REREAD_MS = [2000, 4000, 8000, 15000];
const planLimitsReread = useReread(REREAD_MS, () => loadPlanLimits({ isReread: true }));
const balancesReread = useReread(REREAD_MS, () =>
	loadProviderBalances({ isReread: true, isAuto: true })
);

const planLimits = ref([]);
const planLimitsSettled = ref(false);
const subscriptionReceivedAt = ref(0);
const subscriptionMaxAgeMs = ref(300000);
const providerBalances = ref([]);
const providerBalancesUpdatedAt = ref(null);
const providerBalancesSettled = ref(false);
const providerBalancesMaxAgeMs = ref(180000);
const balanceRetryAttempts = ref(0);
const balanceRetryDeadlineMs = ref(null);
const balanceHasKnownCapableProvider = ref(null);
let planLimitsConfigVersion = shell.llmConfigVersion;
let providerBalancesConfigVersion = shell.llmConfigVersion;

function isUnauthorizedError(err) {
	const status = Number(err?.status ?? err?.httpStatus ?? err?.response?.status);
	return status === 401 || status === 403;
}

function scheduleBalanceRetry(retryAfterSecs = null) {
	if (balanceHasKnownCapableProvider.value === false) {
		balanceRetryDeadlineMs.value = null;
		return;
	}
	if (balanceRetryAttempts.value >= MAX_BALANCE_RETRIES) {
		balanceRetryDeadlineMs.value = null;
		return;
	}
	const attempt = balanceRetryAttempts.value;
	const expDelay = Math.min(MAX_BALANCE_RETRY_MS, BASE_BALANCE_RETRY_MS * 2 ** attempt);
	const parsedRetry = Number(retryAfterSecs);
	const delayMs =
		Number.isFinite(parsedRetry) && parsedRetry > 0
			? Math.min(3600000, Math.max(5000, parsedRetry * 1000))
			: expDelay;
	balanceRetryAttempts.value = attempt + 1;
	balanceRetryDeadlineMs.value = Date.now() + delayMs;
}

function stripExpiredPlanWindows(providers, nowMs = Date.now()) {
	const out = [];
	for (const p of providers || []) {
		if (!p || typeof p !== "object") continue;
		const validWindows = {};
		if (p.windows && typeof p.windows === "object") {
			for (const [k, w] of Object.entries(p.windows)) {
				if (!w || typeof w !== "object") continue;
				if (w.resets_at) {
					const ts = Date.parse(w.resets_at);
					if (Number.isFinite(ts) && ts <= nowMs) continue;
				}
				validWindows[k] = w;
			}
		}
		out.push({ ...p, windows: validWindows });
	}
	// With nothing to say about any account, the pane shows one message with Retry instead.
	return out.some(hasNews) ? out : [];
}

// Its limits, or why it has none.
const hasNews = (p) => Object.keys(p.windows).length > 0 || !!p.signInExpired;

// Shown in place of the list when a plan is connected but there is nothing to list.
const planLimitsState = computed(() => {
	const connected = (dashboard.value?.subscriptionProviders || []).some((p) =>
		["anthropic", "openai", "moonshot", "xai"].includes(normalizeProviderKey(p))
	);
	if (planLimits.value.length || !connected) return "";
	return planLimitsSettled.value ? "failed" : "checking";
});

const hasCredit = computed(() => providerBalances.value.some(hasCreditToShow));

// The history names the providers whose credit can be read before the credit itself arrives.
const creditState = computed(() => {
	if (!canSeeWorkspaceUsage || hasCredit.value) return "";
	const readable =
		balanceHasKnownCapableProvider.value ??
		(dashboard.value?.apiBalanceProviders || []).length > 0;
	if (!readable) return "";
	return providerBalancesSettled.value ? "failed" : "checking";
});

// What is on screen stays there until its newer reading arrives.
function withRowsOnScreen(rows, onScreen, keyOf) {
	const answered = new Set(rows.map(keyOf));
	return [...rows, ...onScreen.filter((r) => !answered.has(keyOf(r)))];
}

function resetAccountScopedCapacity() {
	planLimitsReread.clear();
	balancesReread.clear();
	planLimitsSettled.value = false;
	++planLimitsReqId;
	++providerBalancesReqId;
	planLimits.value = [];
	subscriptionReceivedAt.value = 0;
	subscriptionMaxAgeMs.value = 300000;
	providerBalancesSettled.value = false;
	providerBalances.value = [];
	providerBalancesUpdatedAt.value = null;
	providerBalancesMaxAgeMs.value = 180000;
	balanceRetryAttempts.value = 0;
	balanceRetryDeadlineMs.value = null;
	balanceHasKnownCapableProvider.value = null;
	planLimitsConfigVersion = shell.llmConfigVersion;
	providerBalancesConfigVersion = shell.llmConfigVersion;
	if (dashboard.value && Array.isArray(dashboard.value.subscriptionProviders)) {
		dashboard.value = { ...dashboard.value, subscriptionProviders: [] };
	}
}

// `retry` is a click on Retry or Refresh: the server then asks again right after a failure too.
async function loadPlanLimits({ clearExisting = false, isReread = false, retry = false } = {}) {
	if (!canSeeWorkspaceUsage) return true;
	planLimitsReread.begin(isReread);
	if (retry && !planLimits.value.length) planLimitsSettled.value = false;
	const reqConfigVersion = shell.llmConfigVersion;
	if (clearExisting || reqConfigVersion !== planLimitsConfigVersion) {
		planLimits.value = [];
		subscriptionReceivedAt.value = 0;
		planLimitsConfigVersion = reqConfigVersion;
	} else if (planLimits.value.length) {
		// Ordinary same-account refresh: keep verified still-valid windows visible, strip expired ones.
		planLimits.value = stripExpiredPlanWindows(planLimits.value);
	}
	const reqId = ++planLimitsReqId;
	planLimitsPending++;
	try {
		const res = await api.getSubscriptionUsage({ retry });
		if (
			unmounted ||
			reqId !== planLimitsReqId ||
			reqConfigVersion !== shell.llmConfigVersion
		) {
			return false;
		}
		const ttlSec = Number(res?.cacheTtlSeconds);
		if (Number.isFinite(ttlSec) && ttlSec > 0) {
			subscriptionMaxAgeMs.value = ttlSec * 1000;
		}
		subscriptionReceivedAt.value = Date.now();
		const rows = stripExpiredPlanWindows(Array.isArray(res?.providers) ? res.providers : []);
		const askAgain = !!res?.refreshing && planLimitsReread.again();
		planLimits.value = askAgain
			? withRowsOnScreen(rows.filter(hasNews), planLimits.value, (p) => p.accountKey)
			: rows;
		planLimitsSettled.value = !askAgain;
		planLimitsConfigVersion = reqConfigVersion;
		return true;
	} catch {
		if (
			unmounted ||
			reqId !== planLimitsReqId ||
			reqConfigVersion !== shell.llmConfigVersion
		) {
			return false;
		}
		planLimitsSettled.value = true;
		// A failed re-read says nothing about the bars the first answer left on screen.
		if (!isReread) {
			planLimits.value = [];
			subscriptionReceivedAt.value = 0;
		}
		return true;
	} finally {
		planLimitsPending = Math.max(0, planLimitsPending - 1);
	}
}

async function loadProviderBalances({
	clearExisting = false,
	isAuto = false,
	isReread = false,
	retry = false,
} = {}) {
	balancesReread.begin(isReread);
	if (retry && !hasCredit.value) providerBalancesSettled.value = false;
	if (!canSeeWorkspaceUsage || typeof api.getProviderBalances !== "function") {
		providerBalances.value = [];
		providerBalancesUpdatedAt.value = null;
		balanceRetryAttempts.value = 0;
		balanceRetryDeadlineMs.value = null;
		balanceHasKnownCapableProvider.value = false;
		return true;
	}
	const reqConfigVersion = shell.llmConfigVersion;
	if (clearExisting || reqConfigVersion !== providerBalancesConfigVersion) {
		providerBalances.value = [];
		providerBalancesUpdatedAt.value = null;
		balanceRetryAttempts.value = 0;
		balanceRetryDeadlineMs.value = null;
		balanceHasKnownCapableProvider.value = null;
		providerBalancesConfigVersion = reqConfigVersion;
	}
	if (!isAuto) {
		balanceRetryAttempts.value = 0;
		balanceRetryDeadlineMs.value = null;
	}
	const reqId = ++providerBalancesReqId;
	providerBalancesPending++;
	try {
		const res = await api.getProviderBalances({ retry });
		if (
			unmounted ||
			reqId !== providerBalancesReqId ||
			reqConfigVersion !== shell.llmConfigVersion
		) {
			return false;
		}
		if (isValidBalancePayload(res) && res.authorized !== false) {
			const askAgain = !!res.refreshing && balancesReread.again();
			providerBalances.value = askAgain
				? withRowsOnScreen(res.providers, providerBalances.value, (r) => r?.accountId)
				: res.providers;
			providerBalancesUpdatedAt.value = res.updatedAt || null;
			const ttlSec = Number(res.cacheTtlSeconds);
			providerBalancesMaxAgeMs.value =
				Number.isFinite(ttlSec) && ttlSec > 0 ? ttlSec * 1000 : 180000;
			if (typeof res.hasBalanceProviders === "boolean") {
				balanceHasKnownCapableProvider.value = res.hasBalanceProviders;
			} else if (res.providers.length > 0) {
				balanceHasKnownCapableProvider.value = true;
			}

			const retryableRows = res.providers.filter(
				(r) =>
					r &&
					typeof r === "object" &&
					(r.retryable === true ||
						r.status === "temporarily_unavailable" ||
						r.status === "rate_limited" ||
						r.status === "partial")
			);
			if (askAgain) {
				balanceRetryDeadlineMs.value = null; // The next read says whether to retry.
			} else if (retryableRows.length > 0) {
				const retrySecs = retryableRows
					.map((r) => Number(r.retryAfterSeconds))
					.filter((n) => Number.isFinite(n) && n > 0);
				scheduleBalanceRetry(retrySecs.length ? Math.min(...retrySecs) : null);
			} else {
				balanceRetryAttempts.value = 0;
				balanceRetryDeadlineMs.value = null;
			}
		} else {
			// Permission revoked or invalid payload -> remove previously authorized data immediately.
			providerBalances.value = [];
			providerBalancesUpdatedAt.value = null;
			balanceRetryAttempts.value = 0;
			balanceRetryDeadlineMs.value = null;
			if (res && res.authorized === false) {
				balanceHasKnownCapableProvider.value = false;
			} else {
				scheduleBalanceRetry();
			}
		}
		providerBalancesConfigVersion = reqConfigVersion;
		return true;
	} catch (err) {
		if (
			unmounted ||
			reqId !== providerBalancesReqId ||
			reqConfigVersion !== shell.llmConfigVersion
		) {
			return false;
		}
		if (isUnauthorizedError(err)) {
			providerBalances.value = [];
			providerBalancesUpdatedAt.value = null;
			balanceRetryAttempts.value = 0;
			balanceRetryDeadlineMs.value = null;
			balanceHasKnownCapableProvider.value = false;
		} else {
			// Preserve unrelated valid rows already loaded for this exact config version
			// while scheduling a bounded exponential backoff retry.
			scheduleBalanceRetry();
		}
		providerBalancesConfigVersion = reqConfigVersion;
		return true;
	} finally {
		providerBalancesPending = Math.max(0, providerBalancesPending - 1);
		if (!unmounted && reqId === providerBalancesReqId) {
			providerBalancesSettled.value = !balancesReread.isWaiting();
		}
	}
}

async function refreshAll({ retry = false } = {}) {
	const results = await Promise.all([
		loadUsage(),
		loadDashboard(),
		loadPlanLimits({ retry }),
		canSeeWorkspaceUsage ? loadProviderBalances({ retry }) : true,
		usersSectionRef.value ? usersSectionRef.value.loadUsers() : true,
	]);
	return !results.includes(false);
}

const { isActive, markStale } = useKeptAlive(refreshAll);

const { resetAutoTracking } = useProviderRefresh({
	getProviders: () => planLimits.value,
	getSubscriptionMaxAgeMs: () => subscriptionMaxAgeMs.value,
	getSubscriptionReceivedAt: () => subscriptionReceivedAt.value,
	getBalances: () => providerBalances.value,
	getBalanceUpdatedAt: () => providerBalancesUpdatedAt.value,
	getBalanceMaxAgeMs: () => providerBalancesMaxAgeMs.value,
	getBalanceRetryDeadlineMs: () => balanceRetryDeadlineMs.value,
	getBalanceRetriesUsedUp: () =>
		balanceRetryAttempts.value >= MAX_BALANCE_RETRIES && balanceRetryDeadlineMs.value === null,
	isActive,
	isSubscriptionBusy: () => planLimitsPending > 0 || planLimitsReread.isWaiting(),
	isBalanceBusy: () => providerBalancesPending > 0 || balancesReread.isWaiting(),
	onSubscriptionRefresh: () => loadPlanLimits(),
	onBalanceRefresh: () => (canSeeWorkspaceUsage ? loadProviderBalances({ isAuto: true }) : true),
	onVisibleRefresh: () => loadPlanLimits(),
	onExpire: (nowMs) => {
		if (planLimits.value.length) {
			planLimits.value = stripExpiredPlanWindows(planLimits.value, nowMs);
		}
	},
});

watch(
	() => shell.settingsSection,
	(sec) => {
		if (sec === "usageadmin" && isAdmin) {
			showingUsers.value = true;
		}
	}
);

watch([period, scope], () => {
	if (isActive()) loadDashboard();
	else markStale();
});

watch(
	() => shell.llmConfigVersion,
	() => {
		// Immediately clear previous account data and invalidate in-flight requests from the
		// previous connection/credential configuration (even while deactivated).
		resetAccountScopedCapacity();
		resetAutoTracking();
		++dashboardReqId;
		dashboardLoadedKey.value = "";
		if (isActive()) {
			loadDashboard();
			loadPlanLimits({ clearExisting: true });
			if (canSeeWorkspaceUsage) {
				loadProviderBalances({ clearExisting: true });
			}
		} else {
			markStale();
		}
	}
);

onDeactivated(() => {
	const anyPending =
		usagePending > 0 ||
		dashboardPending > 0 ||
		planLimitsPending > 0 ||
		planLimitsReread.isWaiting() ||
		balancesReread.isWaiting() ||
		providerBalancesPending > 0 ||
		dashboardLoading.value;
	planLimitsReread.clear();
	balancesReread.clear();
	++usageReqId;
	++dashboardReqId;
	++planLimitsReqId;
	++providerBalancesReqId;
	dashboardLoading.value = false;
	if (anyPending) {
		markStale();
	}
});

onUnmounted(() => {
	unmounted = true;
	planLimitsReread.clear();
	balancesReread.clear();
	++usageReqId;
	++dashboardReqId;
	++planLimitsReqId;
	++providerBalancesReqId;
});
</script>
