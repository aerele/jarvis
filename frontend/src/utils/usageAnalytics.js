// Pure helpers for the Usage Dashboard (formatting, series
// bucketing, provider attribution, and subscription plan savings).
// No DOM/framework imports so it is directly testable under `node --test`.

export const USAGE_METRICS = [
	{ label: "Cost", value: "cost" },
	{ label: "Tokens", value: "tokens" },
];

export const USAGE_PERIODS = [
	{ label: "Last 7 days", value: "7d" },
	{ label: "Last 30 days", value: "30d" },
	{ label: "Last 90 days", value: "90d" },
	{ label: "Last year", value: "1y" },
];

export const USAGE_PERIOD_DAYS = {
	"7d": 7,
	"30d": 30,
	"90d": 90,
	"1y": 365,
};

export const USAGE_TOTAL_SERIES = "__total__";

const PROVIDER_NAMES = {
	anthropic: "Claude",
	claude: "Claude",
	openai: "OpenAI",
	codex: "OpenAI",
	google: "Gemini",
	gemini: "Gemini",
	antigravity: "Gemini",
	xai: "Grok",
	grok: "Grok",
	deepseek: "DeepSeek",
	moonshot: "Kimi",
	kimi: "Kimi",
	mistral: "Mistral",
	groq: "Groq",
	openrouter: "OpenRouter",
	ollama: "Ollama",
	zai: "Z.ai",
	zai_coding: "Z.ai",
	pool: "Pool (auto)",
	other: "Other",
};

const PROVIDER_COLORS = {
	anthropic: "#D97757",
	claude: "#D97757",
	openai: "#10A37F",
	codex: "#10A37F",
	google: "#8E75B2",
	gemini: "#8E75B2",
	antigravity: "#8E75B2",
	xai: "#6366F1",
	grok: "#6366F1",
	deepseek: "#5786FE",
	moonshot: "#38BDF8",
	kimi: "#38BDF8",
	mistral: "#FA520F",
	groq: "#F55036",
	pool: "#2490EF",
	other: "#94A3B8",
};

const EXTRA_SERIES_COLORS = ["#2490EF", "#38B2AC", "#F6AD55", "#ED64A6", "#9F7AEA"];

export function normalizeProviderKey(provider) {
	const raw = String(provider || "")
		.trim()
		.toLowerCase();
	if (raw === "claude") return "anthropic";
	if (raw === "codex") return "openai";
	if (raw === "gemini" || raw === "antigravity") return "google";
	if (raw === "grok") return "xai";
	if (raw === "kimi") return "moonshot";
	if (raw === "zai_coding") return "zai";
	return raw || "other";
}

export function usageProviderName(provider) {
	const raw = String(provider || "")
		.trim()
		.toLowerCase();
	return PROVIDER_NAMES[raw] || PROVIDER_NAMES[normalizeProviderKey(raw)] || provider || "Other";
}

export function usageSeriesColor(provider) {
	const raw = String(provider || "")
		.trim()
		.toLowerCase();
	return (
		PROVIDER_COLORS[raw] || PROVIDER_COLORS[normalizeProviderKey(raw)] || PROVIDER_COLORS.other
	);
}

export function usageSeriesColors(providers) {
	const seen = [];
	for (const p of providers || []) {
		const norm = normalizeProviderKey(p);
		if (!seen.includes(norm)) seen.push(norm);
	}
	const extras = seen.filter((p) => !(p in PROVIDER_COLORS)).sort();
	const map = new Map(
		extras.map((p, i) => [p, EXTRA_SERIES_COLORS[i] || PROVIDER_COLORS.other])
	);
	return (provider) => {
		const norm = normalizeProviderKey(provider);
		return PROVIDER_COLORS[norm] || map.get(norm) || PROVIDER_COLORS.other;
	};
}

export function analyticsTokens(row) {
	if (!row) return 0;
	return Math.max(0, Number(row.processedTokens || 0) - Number(row.cachedInput || 0));
}

export function analyticsCacheHitRate(row) {
	if (!row || row.cachedInput === null || row.cachedInput === undefined) return null;
	if (row.uncachedInput === null || row.uncachedInput === undefined) return null;
	const cached = Number(row.cachedInput) || 0;
	const uncached = Number(row.uncachedInput) || 0;
	const creation = Number(row.cacheCreation) || 0;
	const input = cached + uncached + creation;
	return input > 0 ? cached / input : null;
}

export function usageNumber(value) {
	if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
	return Number(value).toLocaleString("en-US");
}

export function usageCompact(value) {
	if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
	const n = Number(value);
	if (Math.abs(n) < 1000) return Math.round(n).toLocaleString("en-US");
	const formatted = new Intl.NumberFormat("en-US", {
		notation: "compact",
		maximumFractionDigits: 2,
	}).format(n);
	return formatted.toLowerCase();
}

export function usageRate(value) {
	if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
	return `${(Number(value) * 100).toFixed(1)}%`;
}

export function usageCost(value) {
	if (value === null || value === undefined || !Number.isFinite(Number(value))) {
		return "Unavailable";
	}
	const n = Number(value);
	if (n > 0 && n < 1e-6) return "<US$0.000001";
	const abs = Math.abs(n);
	const decimals =
		abs > 0 && abs < 0.01 ? Math.min(6, Math.max(2, -Math.floor(Math.log10(abs)) + 1)) : 2;
	const sign = n < 0 ? "-" : "";
	return `${sign}US$${abs.toLocaleString("en-US", {
		minimumFractionDigits: decimals,
		maximumFractionDigits: decimals,
	})}`;
}

export function usageWholeCost(value) {
	if (value === null || value === undefined || !Number.isFinite(Number(value))) return "US$0";
	const n = Math.round(Number(value));
	const sign = n < 0 ? "-" : "";
	return `${sign}US$${Math.abs(n).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

export function usageExactCost(value) {
	if (value === null || value === undefined || !Number.isFinite(Number(value))) {
		return "Unavailable";
	}
	const n = Number(value);
	const abs = Math.abs(n);
	const decimals = abs > 0 && abs < 0.01 ? 6 : 2;
	const sign = n < 0 ? "-" : "";
	return `${sign}US$${abs.toLocaleString("en-US", {
		minimumFractionDigits: decimals,
		maximumFractionDigits: 6,
	})}`;
}

export function usageAxisCost(value) {
	const n = Number(value);
	if (!Number.isFinite(n)) return "US$0";
	if (Math.abs(n) >= 1000) {
		const compact = new Intl.NumberFormat("en-US", {
			notation: "compact",
			maximumFractionDigits: 1,
		}).format(Math.abs(n));
		return `${n < 0 ? "-" : ""}US$${compact}`;
	}
	return usageCost(n);
}

export function usageProviders(models) {
	const map = new Map();
	for (const m of models || []) {
		const prov = normalizeProviderKey(m.provider);
		const existing = map.get(prov) || { provider: prov, tokens: 0, cost: null };
		existing.tokens += analyticsTokens(m);
		if (m.estimatedCostUsd !== null && m.estimatedCostUsd !== undefined) {
			existing.cost = (existing.cost ?? 0) + Number(m.estimatedCostUsd);
		}
		map.set(prov, existing);
	}
	return [...map.values()];
}

export function usageBucket(days) {
	if (days <= 45) return "day";
	return days <= 120 ? "week" : "month";
}

function bucketStart(dateStr, bucket) {
	if (bucket === "day") return dateStr;
	if (bucket === "month") return `${dateStr.slice(0, 7)}-01`;
	const d = new Date(`${dateStr}T12:00:00Z`);
	d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
	return d.toISOString().slice(0, 10);
}

export function usageSeries(providerDaily, daily, metric) {
	const isCost = metric === "cost";
	const providers = [];
	const byDateProvider = new Map();
	for (const cell of providerDaily || []) {
		const prov = normalizeProviderKey(cell.provider);
		if (!providers.includes(prov)) providers.push(prov);
		const val = isCost ? cell.estimatedCostUsd : analyticsTokens(cell);
		if (val === null || val === undefined) continue;
		const map = byDateProvider.get(cell.date) || new Map();
		map.set(prov, (map.get(prov) || 0) + Number(val));
		byDateProvider.set(cell.date, map);
	}

	if (!providers.length) {
		const rows = (daily || []).map((d) => ({
			date: d.date,
			[USAGE_TOTAL_SERIES]: isCost ? d.estimatedCostUsd : analyticsTokens(d),
		}));
		return { series: [USAGE_TOTAL_SERIES], rows };
	}

	const rows = (daily || []).map((d) => {
		const row = { date: d.date };
		const pMap = byDateProvider.get(d.date);
		for (const p of providers) {
			row[p] = pMap && pMap.has(p) ? pMap.get(p) : null;
		}
		return row;
	});
	return { series: providers, rows };
}

export function usageBucketRows(rows, series, bucket) {
	if (bucket === "day") return rows;
	const buckets = new Map();
	for (const row of rows || []) {
		const date = bucketStart(row.date, bucket);
		let target = buckets.get(date);
		if (!target) {
			target = { date };
			for (const key of series) target[key] = null;
			buckets.set(date, target);
		}
		for (const key of series) {
			const val = row[key];
			if (typeof val === "number" && Number.isFinite(val)) {
				target[key] = (typeof target[key] === "number" ? target[key] : 0) + val;
			}
		}
	}
	return [...buckets.values()];
}

// ---- Subscription plan savings (adapted from OpenBot usage-savings.ts) ----

export const API_KEY_PLAN_ID = "api-key";

export const USAGE_SUBSCRIPTION_PLANS = {
	anthropic: [
		{ id: "claude-pro", name: "Claude Pro", monthlyUsd: 20 },
		{ id: "claude-max-5x", name: "Claude Max", monthlyUsd: 100 },
		{ id: "claude-max-20x", name: "Claude Ultra", monthlyUsd: 200 },
	],
	openai: [
		{ id: "chatgpt-free", name: "ChatGPT Free", monthlyUsd: 0 },
		{ id: "chatgpt-go", name: "ChatGPT Go", monthlyUsd: 8 },
		{ id: "chatgpt-plus", name: "ChatGPT Plus", monthlyUsd: 20 },
		{ id: "chatgpt-pro-100", name: "ChatGPT Pro", monthlyUsd: 100 },
		{ id: "chatgpt-pro", name: "ChatGPT Pro", monthlyUsd: 200 },
		{ id: "chatgpt-pro-500", name: "ChatGPT Pro", monthlyUsd: 500 },
	],
	google: [
		{ id: "google-ai-pro", name: "Google AI Pro", monthlyUsd: 19.99 },
		{ id: "google-ai-ultra", name: "Google AI Ultra", monthlyUsd: 99.99 },
		{ id: "google-ai-ultra-20x", name: "Google AI Ultra", monthlyUsd: 199.99 },
	],
	xai: [
		{ id: "supergrok", name: "SuperGrok", monthlyUsd: 30 },
		{ id: "x-super", name: "X Super", monthlyUsd: 100 },
		{ id: "x-ultra", name: "X Ultra", monthlyUsd: 200 },
		{ id: "supergrok-heavy", name: "SuperGrok Heavy", monthlyUsd: 300 },
	],
};

const DEFAULT_PLAN_IDS = {
	anthropic: "claude-pro",
	openai: "chatgpt-plus",
	google: "google-ai-pro",
	xai: "supergrok",
};

export function isUsageSavingsProvider(provider) {
	return Object.prototype.hasOwnProperty.call(
		USAGE_SUBSCRIPTION_PLANS,
		normalizeProviderKey(provider)
	);
}

export function usagePlanIds(provider) {
	const key = normalizeProviderKey(provider);
	const plans = USAGE_SUBSCRIPTION_PLANS[key] || [];
	return [...plans.map((p) => p.id), API_KEY_PLAN_ID];
}

export function usagePlanId(provider, choices = {}, subscriptionProviders = null) {
	const key = normalizeProviderKey(provider);
	const valid = usagePlanIds(key);
	const chosen = choices && choices[key];
	if (chosen && valid.includes(chosen)) return chosen;
	if (Array.isArray(subscriptionProviders)) {
		return subscriptionProviders.map(normalizeProviderKey).includes(key)
			? DEFAULT_PLAN_IDS[key]
			: API_KEY_PLAN_ID;
	}
	return DEFAULT_PLAN_IDS[key] || API_KEY_PLAN_ID;
}

export function usageSubscriptionPlan(provider, planId) {
	const key = normalizeProviderKey(provider);
	const plans = USAGE_SUBSCRIPTION_PLANS[key] || [];
	return plans.find((p) => p.id === planId) || null;
}

function collectedDates(result) {
	const all = (result?.daily || []).map((d) => d.date);
	const startedRaw = result?.collectionStartedAt;
	if (!startedRaw) return all;
	const started = String(startedRaw).slice(0, 10);
	if (!/^\d{4}-\d{2}-\d{2}$/.test(started)) return all;
	let firstCost = null;
	for (const cell of result?.providerDaily || []) {
		if ((cell.estimatedCostUsd || 0) > 0) {
			if (firstCost === null || cell.date < firstCost) firstCost = cell.date;
		}
	}
	const from = firstCost !== null && firstCost < started ? firstCost : started;
	const collected = all.filter((d) => d >= from);
	return collected.length > 0 ? collected : all;
}

function paidOffDay(result, dates, coveredSet, planUsd) {
	if (planUsd <= 0) return null;
	const dailyMap = new Map();
	for (const d of dates) dailyMap.set(d, 0);
	for (const cell of result?.providerDaily || []) {
		const prov = normalizeProviderKey(cell.provider);
		if (coveredSet.has(prov) && dailyMap.has(cell.date)) {
			dailyMap.set(
				cell.date,
				(dailyMap.get(cell.date) || 0) + (Number(cell.estimatedCostUsd) || 0)
			);
		}
	}
	let total = 0;
	let day = 0;
	for (const [date, cost] of dailyMap) {
		total += cost;
		day += 1;
		if (total >= planUsd) return { date, day };
	}
	return null;
}

export function computeUsageSavings(result, choices = {}) {
	if (!result) return null;
	const dates = collectedDates(result);
	const days = Math.max(1, dates.length);
	const months = days >= 365 ? 12 : days / 30;
	const subList = Array.isArray(result.subscriptionProviders)
		? result.subscriptionProviders
		: null;

	const rows = usageProviders(result.models)
		.flatMap((row) => {
			if (!isUsageSavingsProvider(row.provider) || !row.cost) return [];
			const planId = usagePlanId(row.provider, choices, subList);
			const plan = usageSubscriptionPlan(row.provider, planId);
			const apiUsd = row.cost;
			const paidUsd = plan ? plan.monthlyUsd * months : apiUsd;
			return [
				{
					provider: row.provider,
					planId,
					plan,
					apiUsd,
					paidUsd,
					savedUsd: plan ? apiUsd - paidUsd : null,
				},
			];
		})
		.sort((a, b) => b.apiUsd - a.apiUsd);

	const covered = rows.filter((r) => r.plan !== null);
	const coveredApiUsd = covered.reduce((s, r) => s + r.apiUsd, 0);
	const planUsd = covered.reduce((s, r) => s + r.paidUsd, 0);
	const savedUsd = coveredApiUsd - planUsd;

	return {
		rows,
		covered,
		days,
		coveredApiUsd,
		planUsd,
		savedUsd,
		dailyUsd: savedUsd / days,
		yearlyUsd: days >= 365 ? savedUsd : (savedUsd / days) * 365,
		multiple: planUsd > 0 ? coveredApiUsd / planUsd : null,
		paidOff: covered.length
			? paidOffDay(result, dates, new Set(covered.map((r) => r.provider)), planUsd)
			: null,
	};
}
