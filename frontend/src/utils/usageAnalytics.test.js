import test from "node:test";
import assert from "node:assert/strict";
import {
	analyticsCacheHitRate,
	analyticsTokens,
	computeUsageSavings,
	usageBucket,
	usageBucketRows,
	usageCompact,
	usageCost,
	usageNumber,
	usageProviders,
	usageRate,
	usageSeries,
} from "./usageAnalytics.js";

test("analyticsTokens subtracts cachedInput from processedTokens", () => {
	assert.equal(analyticsTokens({ processedTokens: 86150000, cachedInput: 80960000 }), 5190000);
	assert.equal(analyticsTokens({ processedTokens: 1000, cachedInput: null }), 1000);
});

test("analyticsCacheHitRate handles null and zero safely", () => {
	assert.equal(analyticsCacheHitRate({ cachedInput: null, uncachedInput: 100 }), null);
	assert.equal(
		analyticsCacheHitRate({ cachedInput: 0, uncachedInput: 0, cacheCreation: 0 }),
		null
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
		"cost"
	);
	const monthly = usageBucketRows(rows, series, "month");
	assert.equal(monthly.length, 1);
	assert.equal(monthly[0].date, "2026-12-01");
	assert.equal(monthly[0].anthropic, 5);
});

test("computeUsageSavings calculates savings, multiple, and paid-off day", () => {
	const result = {
		collectionStartedAt: "2026-12-15T00:00:00",
		subscriptionProviders: ["anthropic"],
		daily: [
			{ date: "2026-12-15", estimatedCostUsd: 1.5 },
			{ date: "2026-12-16", estimatedCostUsd: 15.21 },
			{ date: "2026-12-17", estimatedCostUsd: 11.0 },
		],
		providerDaily: [
			{ date: "2026-12-15", provider: "anthropic", estimatedCostUsd: 1.5 },
			{ date: "2026-12-16", provider: "anthropic", estimatedCostUsd: 15.21 },
			{ date: "2026-12-17", provider: "anthropic", estimatedCostUsd: 11.0 },
		],
		models: [
			{
				provider: "anthropic",
				model: "claude-sonnet-4-5",
				processedTokens: 5190000,
				cachedInput: 0,
				estimatedCostUsd: 27.71,
			},
		],
	};
	const savings = computeUsageSavings(result, {});
	assert.equal(savings.days, 3);
	assert.ok(Math.abs(savings.planUsd - 2.0) < 1e-6);
	assert.ok(Math.abs(savings.savedUsd - 25.71) < 1e-6);
	assert.ok(savings.multiple > 13.8 && savings.multiple < 13.9);
	assert.deepEqual(savings.paidOff, { date: "2026-12-16", day: 2 });
});
