import test from "node:test";
import assert from "node:assert/strict";
import {
	analyticsTokens,
	capacityStatus,
	formatCapacityPct,
	isValidBalancePayload,
	isValidDashboardPayload,
	normalizeProviderKey,
	normalizeSubscriptionWindows,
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
	usageSeriesColors,
	usageSeries,
	USAGE_TOTAL_SERIES,
	USAGE_PERIODS,
} from "./usageAnalytics.js";

test("analyticsTokens subtracts cachedInput from processedTokens", () => {
	assert.equal(analyticsTokens({ processedTokens: 86150000, cachedInput: 80960000 }), 5190000);
	assert.equal(analyticsTokens({ processedTokens: 1000, cachedInput: null }), 1000);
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

test("usageProviders joins aliases of one provider and leaves out cache reads", () => {
	assert.deepEqual(
		usageProviders([
			{ provider: "claude", processedTokens: 2000, cachedInput: 500 },
			{ provider: "anthropic", processedTokens: 1000, cachedInput: 0 },
			{ provider: "custom_gw", processedTokens: 8 },
		]),
		[
			{ provider: "anthropic", tokens: 2500 },
			{ provider: "custom_gw", tokens: 8 },
		]
	);
	assert.equal(usageProviderName("openai_compat"), "OpenAI-Compatible");
	assert.equal(normalizeProviderKey("vertex"), "google_vertex");
});

test("usageBucket and usageBucketRows aggregate weekly and monthly", () => {
	assert.equal(usageBucket(30), "day");
	assert.equal(usageBucket(90), "week");
	assert.equal(usageBucket(365), "month");

	const daily = [{ date: "2026-12-15" }, { date: "2026-12-16" }, { date: "2026-12-17" }];
	const { series, rows } = usageSeries(
		[
			{ date: "2026-12-15", provider: "claude", processedTokens: 1500, cachedInput: 500 },
			{ date: "2026-12-15", provider: "anthropic", processedTokens: 200 },
			{ date: "2026-12-16", provider: "anthropic", processedTokens: 2000 },
		],
		daily
	);
	assert.deepEqual(series, ["anthropic"]);
	assert.deepEqual(
		rows.map((r) => r.anthropic),
		[1200, 2000, null]
	);
	assert.deepEqual(usageBucketRows(rows, series, "month"), [
		{ date: "2026-12-01", anthropic: 3200 },
	]);
	assert.deepEqual(usageBucketRows(rows, series, "week"), [
		{ date: "2026-12-14", anthropic: 3200 },
	]);

	const totals = usageSeries([], [{ date: "2026-12-15", processedTokens: 7 }]);
	assert.deepEqual(totals.series, [USAGE_TOTAL_SERIES]);
	assert.equal(totals.rows[0][USAGE_TOTAL_SERIES], 7);
});

test("the longest period is 90 days", () => {
	assert.deepEqual(
		USAGE_PERIODS.map((p) => p.value),
		["7d", "30d", "90d"]
	);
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
		assert.equal(usageCost(bad), "Unavailable");
	}
	assert.equal(usageCost(0), "US$0.00");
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

test("normalizeSubscriptionWindows gives the 5-hour limit first and drops windows without a number", () => {
	const both = normalizeSubscriptionWindows({
		windows: { weekly: { used_pct: 99.6, remaining_pct: 0.4 }, five_hour: { used_pct: 42 } },
	});
	assert.deepEqual(
		both.map((w) => [w.label, w.usedRaw, w.remainingPct, w.status]),
		[
			["5-hour limit", 42, 58, "normal"],
			["Weekly limit", 99.6, 0.4, "critical"],
		]
	);
	for (const used_pct of [null, false, "", undefined]) {
		assert.deepEqual(normalizeSubscriptionWindows({ windows: { weekly: { used_pct } } }), []);
	}
	assert.equal(normalizeSubscriptionWindows({ windows: { weekly: { used_pct: 0 } } }).length, 1);
	assert.deepEqual(normalizeSubscriptionWindows(null), []);
});

test("every provider colour is easy to see on a dark background", () => {
	const light = (hex) => {
		const [r, g, b] = [1, 3, 5]
			.map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
			.map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
		return 0.2126 * r + 0.7152 * g + 0.0722 * b;
	};
	const names =
		"anthropic openai google xai deepseek moonshot mistral groq openrouter ollama vllm together openai_compat azure_openai aws_bedrock google_vertex fireworks cohere perplexity pool other".split(
			" "
		);
	const dark = usageSeriesColors(names, true);
	for (const name of names) {
		const contrast = (light(dark(name)) + 0.05) / (light("#0F0F0F") + 0.05);
		assert.ok(contrast >= 4.5, `${name}: ${contrast.toFixed(2)}`);
	}
	assert.equal(usageSeriesColors(["ollama"])("ollama"), "#475569");
});

test("isValidBalancePayload validates shape", () => {
	assert.equal(isValidBalancePayload(null), false);
	assert.equal(isValidBalancePayload({}), false);
	assert.equal(isValidBalancePayload({ providers: [] }), true);
});
