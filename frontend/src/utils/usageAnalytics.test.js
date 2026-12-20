import test from "node:test";
import assert from "node:assert/strict";
import {
	analyticsCacheHitRate,
	analyticsTokens,
	capacityStatus,
	computeUsageSavings,
	formatCapacityPct,
	isValidBalancePayload,
	isValidDashboardPayload,
	normalizeProviderKey,
	normalizeSubscriptionWindows,
	planLimitPct,
	planLimitRemainingPct,
	planLimitReset,
	usageBucket,
	usageBucketRows,
	usageCompact,
	usageCost,
	usageCurrencyAmount,
	usageNumber,
	usageProviderName,
	usageProviders,
	usageRate,
	usageSeries,
	usageCostStatus,
	USAGE_TOTAL_SERIES,
	USAGE_PERIODS,
} from "./usageAnalytics.js";

test("analyticsTokens subtracts cachedInput from processedTokens", () => {
	assert.equal(analyticsTokens({ processedTokens: 86150000, cachedInput: 80960000 }), 5190000);
	assert.equal(analyticsTokens({ processedTokens: 1000, cachedInput: null }), 1000);
});

test("analyticsCacheHitRate handles null and zero safely", () => {
	assert.equal(analyticsCacheHitRate({ cachedInput: null, uncachedInput: 100 }), null);
	assert.equal(
		analyticsCacheHitRate({ cachedInput: 0, uncachedInput: 0, cacheCreation: 0 }),
		null,
	);
	const rate = analyticsCacheHitRate({
		cachedInput: 80960000,
		uncachedInput: 76070,
		cacheCreation: 4440000,
	});
	assert.equal(usageRate(rate), "94.7%");
});

test("compact, number, and USD cost formatters match the dashboard style", () => {
	assert.equal(usageCompact(5190000), "5.19m");
	assert.equal(usageCompact(76070), "76.07k");
	assert.equal(usageCompact(180), "180");
	assert.equal(usageCompact(null), "—");
	assert.equal(usageNumber(12345), "12,345");
	assert.equal(usageCost(27.71), "US$27.71");
	assert.equal(usageCost(0.0025), "US$0.0025");
	assert.equal(usageCost(null), "Unavailable");
});

test("usageProviders normalizes aliases and sums cost/tokens", () => {
	const providers = usageProviders([
		{ provider: "claude", processedTokens: 2000, cachedInput: 500, estimatedCostUsd: 1.2 },
		{ provider: "anthropic", processedTokens: 1000, cachedInput: 0, estimatedCostUsd: 0.8 },
	]);
	assert.equal(providers.length, 1);
	assert.equal(providers[0].provider, "anthropic");
	assert.equal(providers[0].tokens, 2500);
	assert.ok(Math.abs(providers[0].cost - 2.0) < 1e-9);
});

test("usageBucket and usageBucketRows aggregate weekly and monthly", () => {
	assert.equal(usageBucket(30), "day");
	assert.equal(usageBucket(90), "week");
	assert.equal(usageBucket(365), "month");

	const { series, rows } = usageSeries(
		[
			{
				date: "2026-12-15",
				provider: "anthropic",
				processedTokens: 1000,
				cachedInput: 0,
				estimatedCostUsd: 2,
			},
			{
				date: "2026-12-16",
				provider: "anthropic",
				processedTokens: 2000,
				cachedInput: 0,
				estimatedCostUsd: 3,
			},
		],
		[{ date: "2026-12-15" }, { date: "2026-12-16" }],
		"cost",
	);
	const monthly = usageBucketRows(rows, series, "month");
	assert.equal(monthly.length, 1);
	assert.equal(monthly[0].date, "2026-12-01");
	assert.equal(monthly[0].anthropic, 5);
});

test("computeUsageSavings sets API price next to the plan fee for the same days", () => {
	const result = {
		collectionStartedAt: "2026-12-15T00:00:00",
		subscriptionProviders: ["anthropic"],
		daily: [{ date: "2026-12-15" }, { date: "2026-12-16" }, { date: "2026-12-17" }],
		providerDaily: [{ date: "2026-12-15", provider: "anthropic", estimatedCostUsd: 1.5 }],
		models: [
			{
				provider: "anthropic",
				model: "claude-sonnet-4-5",
				processedTokens: 5190000,
				cachedInput: 0,
				estimatedCostUsd: 27.71,
			},
			{ provider: "deepseek", model: "deepseek-chat", estimatedCostUsd: 3 },
		],
	};
	const { rows, days } = computeUsageSavings(result, {});
	assert.equal(days, 3);
	// Only providers that sell a subscription are compared.
	assert.deepEqual(
		rows.map((r) => r.provider),
		["anthropic"],
	);
	assert.equal(rows[0].planId, "claude-pro");
	assert.equal(rows[0].apiUsd, 27.71);
	assert.ok(Math.abs(rows[0].paidUsd - 2.0) < 1e-6);
	assert.equal(Object.keys(rows[0]).includes("savedUsd"), false);

	const apiKey = computeUsageSavings(result, { anthropic: "api-key" }).rows[0];
	assert.equal(apiKey.plan, null);
	assert.equal(apiKey.paidUsd, 27.71);
});

test("the longest period is 90 days", () => {
	assert.deepEqual(
		USAGE_PERIODS.map((p) => p.value),
		["7d", "30d", "90d"],
	);
});

test("planLimitPct rounds and clamps to 0..100", () => {
	assert.equal(planLimitPct(42.4), 42);
	assert.equal(planLimitPct(140), 100);
	assert.equal(planLimitPct(-2), 0);
	assert.equal(planLimitPct("x"), 0);
	assert.equal(planLimitPct(null), 0);
});

test("planLimitReset shows a time today, a weekday this week, else a date", () => {
	const now = new Date("2026-12-18T09:00:00Z");
	assert.equal(planLimitReset("2026-12-18T15:10:00Z", now, "en-US").includes(":10"), true);
	assert.equal(planLimitReset("2026-12-21T09:00:00Z", now, "en-US"), "Mon");
	assert.equal(planLimitReset("2027-01-10T09:00:00Z", now, "en-US"), "Jan 10");
	assert.equal(planLimitReset(null, now), "");
	assert.equal(planLimitReset("not a date", now), "");
});

test("formatters never emit NaN, Infinity, undefined, or null for bad inputs", () => {
	for (const bad of [null, undefined, "", NaN, Infinity, -Infinity, true, "abc"]) {
		assert.equal(usageNumber(bad), "—");
		assert.equal(usageCompact(bad), "—");
		assert.equal(usageRate(bad), "—");
		assert.equal(usageCost(bad), "Unavailable");
		assert.equal(planLimitPct(bad), 0);
	}
	assert.equal(usageCost(0), "US$0.00");
});

test("multi-provider normalization and partial unpriced tracking", () => {
	const providers = usageProviders([
		{
			provider: "claude",
			processedTokens: 1000,
			cachedInput: 0,
			estimatedCostUsd: 1.0,
			unpricedRecords: 0,
		},
		{
			provider: "openai",
			processedTokens: 2000,
			cachedInput: 0,
			estimatedCostUsd: 2.0,
			unpricedRecords: 0,
		},
		{
			provider: "gemini",
			processedTokens: 3000,
			cachedInput: 0,
			estimatedCostUsd: 0.5,
			unpricedRecords: 0,
		},
		{
			provider: "grok",
			processedTokens: 4000,
			cachedInput: 0,
			estimatedCostUsd: 0.8,
			unpricedRecords: 0,
		},
		{
			provider: "openrouter",
			processedTokens: 5000,
			cachedInput: 0,
			estimatedCostUsd: null,
			unpricedRecords: 2,
		},
		{
			provider: "ollama",
			processedTokens: 6000,
			cachedInput: 0,
			estimatedCostUsd: 0,
			unpricedRecords: 0,
		},
		{
			provider: "openai_compat",
			processedTokens: 7000,
			cachedInput: 0,
			estimatedCostUsd: null,
			unpricedRecords: 1,
		},
		{
			provider: "custom_gw",
			processedTokens: 8000,
			cachedInput: 0,
			estimatedCostUsd: null,
			unpricedRecords: 1,
		},
	]);
	const byProv = Object.fromEntries(providers.map((p) => [p.provider, p]));
	assert.equal(byProv.anthropic.cost, 1.0);
	assert.equal(byProv.anthropic.hasUnpriced, false);
	assert.equal(byProv.google.cost, 0.5);
	assert.equal(byProv.xai.cost, 0.8);
	assert.equal(byProv.openrouter.cost, null);
	assert.equal(byProv.openrouter.hasUnpriced, true);
	assert.equal(byProv.ollama.cost, 0);
	assert.equal(byProv.ollama.hasUnpriced, false);
	assert.equal(byProv.openai_compat.cost, null);
	assert.equal(byProv.custom_gw.cost, null);
	assert.equal(usageProviderName("openai_compat"), "OpenAI-Compatible");
	assert.equal(normalizeProviderKey("vertex"), "google_vertex");
});

test("isValidDashboardPayload rejects null, arrays, and missing totals", () => {
	assert.equal(isValidDashboardPayload(null), false);
	assert.equal(isValidDashboardPayload([]), false);
	assert.equal(isValidDashboardPayload({}), false);
	assert.equal(isValidDashboardPayload({ totals: null }), false);
	assert.equal(isValidDashboardPayload({ totals: {} }), true);
});

test("capacityStatus and remaining capacity preserve fractional boundaries", () => {
	assert.equal(capacityStatus(79.9), "normal");
	assert.equal(capacityStatus(80), "warning");
	assert.equal(capacityStatus(94.9), "warning");
	assert.equal(capacityStatus(95), "critical");
	assert.equal(capacityStatus(99.6), "critical");
	assert.equal(capacityStatus(100), "exhausted");
	assert.equal(capacityStatus(115), "exhausted");

	assert.equal(planLimitRemainingPct(42), 58);
	assert.equal(planLimitRemainingPct(99.6), 0.4);
	assert.equal(planLimitRemainingPct(100), 0);
	assert.equal(formatCapacityPct(99.6), "99.6%");
	assert.equal(formatCapacityPct(0.4), "0.4%");
	assert.equal(formatCapacityPct(42), "42%");
	assert.equal(formatCapacityPct(null), "—");
});

test("planLimitReset avoids ambiguous time-only text across midnight", () => {
	const now = new Date(2026, 11, 18, 22, 0, 0);
	const tomorrowMorning = new Date(2026, 11, 19, 9, 30, 0);
	const txt = planLimitReset(tomorrowMorning.toISOString(), now, "en-US");
	assert.ok(txt.startsWith("tomorrow at "));
});

test("usageCurrencyAmount handles USD, non-USD currencies, negative, zero, and bad values", () => {
	assert.equal(usageCurrencyAmount(12.45, "USD"), "US$12.45");
	assert.equal(usageCurrencyAmount(0, "USD"), "US$0.00");
	assert.equal(usageCurrencyAmount(-1.25, "USD"), "-US$1.25");
	assert.ok(usageCurrencyAmount(110, "CNY").includes("110.00"));
	assert.equal(usageCurrencyAmount(NaN, "USD"), "Unavailable");
	assert.equal(usageCurrencyAmount(true, "USD"), "Unavailable");
});

test("normalizeSubscriptionWindows handles legacy dicts and extended normalizedWindows", () => {
	const legacy = normalizeSubscriptionWindows({
		provider: "anthropic",
		windows: { five_hour: { used_pct: 42 }, weekly: { used_pct: 18 } },
	});
	assert.equal(legacy.length, 2);
	assert.equal(legacy[0].remainingPct, 58);
	assert.equal(legacy[1].remainingPct, 82);

	const extended = normalizeSubscriptionWindows({
		provider: "anthropic",
		normalizedWindows: [
			{
				id: "seven_day_sonnet",
				label: "Sonnet weekly limit",
				usedPercent: 99.6,
				remainingPercent: 0.4,
				resetsAt: "2099-12-25T00:00:00Z",
				durationSeconds: 604800,
				scope: "model",
				model: "sonnet",
			},
		],
	});
	assert.equal(extended[0].status, "critical");
	assert.equal(extended[0].remainingPct, 0.4);
	assert.equal(extended[0].label, "Sonnet weekly limit");
});

test("isValidBalancePayload validates shape", () => {
	assert.equal(isValidBalancePayload(null), false);
	assert.equal(isValidBalancePayload({}), false);
	assert.equal(isValidBalancePayload({ providers: [] }), true);
});

test("weekly cost retains known zeroes and only marks missing pricing for recorded usage", () => {
	const daily = [
		{ date: "2026-12-14", costStatus: "complete", estimatedCostUsd: 0 },
		{ date: "2026-12-15", costStatus: "unavailable", estimatedCostUsd: null },
		{ date: "2026-12-16", costStatus: "none", estimatedCostUsd: null },
	];
	const named = usageSeries(
		[
			{ ...daily[0], provider: "anthropic" },
			{ ...daily[1], provider: "claude" },
		],
		daily,
		"cost",
	);
	assert.equal(usageCostStatus(named.rows[1].costCoverage.get("anthropic")), "unavailable");
	assert.equal(usageCostStatus(named.rows[2].costCoverage.get("anthropic")), "none");
	const [week] = usageBucketRows(named.rows, named.series, "week");
	assert.equal(week.anthropic, 0);
	assert.equal(usageCostStatus(week.costCoverage.get("anthropic")), "partial");
	assert.equal(usageCostStatus(week.costCoverage.get(USAGE_TOTAL_SERIES)), "partial");

	const total = usageSeries([], daily, "cost");
	const [weekTotal] = usageBucketRows(total.rows, total.series, "week");
	assert.equal(weekTotal[USAGE_TOTAL_SERIES], 0);
	assert.equal(usageCostStatus(weekTotal.costCoverage.get(USAGE_TOTAL_SERIES)), "partial");
});

test("normalized subscription windows reject missing and boolean utilization while preserving zero", () => {
	const windows = normalizeSubscriptionWindows({
		normalizedWindows: [null, false, "", 0].map((usedPercent, i) => ({
			id: String(i),
			usedPercent,
		})),
	});
	assert.deepEqual(
		windows.map((w) => w.usedRaw),
		[0],
	);
});
