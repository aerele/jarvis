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
];

export const USAGE_PERIOD_DAYS = {
	"7d": 7,
	"30d": 30,
	"90d": 90,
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
	vllm: "vLLM",
	together: "Together AI",
	zai: "Z.ai",
	zai_coding: "Z.ai",
	openai_compat: "OpenAI-Compatible",
	azure_openai: "Azure OpenAI",
	azure: "Azure OpenAI",
	aws_bedrock: "AWS Bedrock",
	bedrock: "AWS Bedrock",
	google_vertex: "Google Vertex AI",
	vertex: "Google Vertex AI",
	vertex_ai: "Google Vertex AI",
	fireworks: "Fireworks AI",
	fireworks_ai: "Fireworks AI",
	cohere: "Cohere",
	perplexity: "Perplexity",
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
	openrouter: "#64748B",
	ollama: "#475569",
	vllm: "#0EA5E9",
	together: "#EC4899",
	openai_compat: "#8B5CF6",
	azure_openai: "#0078D4",
	aws_bedrock: "#F59E0B",
	google_vertex: "#4285F4",
	fireworks: "#7C3AED",
	cohere: "#39594D",
	perplexity: "#20808D",
	pool: "#2490EF",
	other: "#94A3B8",
};

const EXTRA_SERIES_COLORS = ["#2490EF", "#38B2AC", "#F6AD55", "#ED64A6", "#9F7AEA"];

export function normalizeProviderKey(provider) {
	const raw = String(provider || "")
		.trim()
		.toLowerCase();
	if (raw === "claude" || raw === "anthropic_cli") return "anthropic";
	if (raw === "codex" || raw === "chatgpt") return "openai";
	if (
		raw === "gemini" ||
		raw === "google gemini" ||
		raw === "antigravity" ||
		raw === "google_ai"
	)
		return "google";
	if (raw === "grok" || raw === "xai grok") return "xai";
	if (raw === "kimi" || raw === "moonshot (kimi)" || raw === "kimi (moonshot)")
		return "moonshot";
	if (raw === "zai_coding" || raw === "glm / z.ai" || raw === "glm / z.ai (coding plan)")
		return "zai";
	if (raw === "together ai") return "together";
	if (raw === "ollama (local)") return "ollama";
	if (raw === "vllm (local)") return "vllm";
	if (raw === "openai-compatible") return "openai_compat";
	if (raw === "azure") return "azure_openai";
	if (raw === "bedrock") return "aws_bedrock";
	if (raw === "vertex" || raw === "vertex_ai") return "google_vertex";
	if (raw === "fireworks_ai") return "fireworks";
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
	if (
		value === null ||
		value === undefined ||
		value === "" ||
		typeof value === "boolean" ||
		!Number.isFinite(Number(value))
	) {
		return "—";
	}
	return Number(value).toLocaleString("en-US");
}

export function usageCompact(value) {
	if (
		value === null ||
		value === undefined ||
		value === "" ||
		typeof value === "boolean" ||
		!Number.isFinite(Number(value))
	) {
		return "—";
	}
	const n = Number(value);
	if (Math.abs(n) < 1000) return Math.round(n).toLocaleString("en-US");
	const formatted = new Intl.NumberFormat("en-US", {
		notation: "compact",
		maximumFractionDigits: 2,
	}).format(n);
	return formatted.toLowerCase();
}

export function usageRate(value) {
	if (
		value === null ||
		value === undefined ||
		value === "" ||
		typeof value === "boolean" ||
		!Number.isFinite(Number(value))
	) {
		return "—";
	}
	return `${(Number(value) * 100).toFixed(1)}%`;
}

export function usageCost(value) {
	if (
		value === null ||
		value === undefined ||
		value === "" ||
		typeof value === "boolean" ||
		!Number.isFinite(Number(value))
	) {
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

export function usageExactCost(value) {
	if (
		value === null ||
		value === undefined ||
		value === "" ||
		typeof value === "boolean" ||
		!Number.isFinite(Number(value))
	) {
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
		const existing = map.get(prov) || {
			provider: prov,
			tokens: 0,
			cost: null,
			hasUnpriced: false,
		};
		existing.tokens += analyticsTokens(m);
		if (
			m.estimatedCostUsd !== null &&
			m.estimatedCostUsd !== undefined &&
			Number.isFinite(Number(m.estimatedCostUsd))
		) {
			existing.cost = (existing.cost ?? 0) + Number(m.estimatedCostUsd);
			if (Number(m.unpricedRecords || 0) > 0 || m.costStatus === "partial") {
				existing.hasUnpriced = true;
			}
		} else {
			existing.hasUnpriced = true;
		}
		map.set(prov, existing);
	}
	return [...map.values()];
}

export function isValidDashboardPayload(payload) {
	return Boolean(
		payload &&
			typeof payload === "object" &&
			!Array.isArray(payload) &&
			payload.totals &&
			typeof payload.totals === "object" &&
			!Array.isArray(payload.totals)
	);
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

const KNOWN_COST = 1;
const MISSING_COST = 2;

function chartCost(value) {
	if (value === null || value === undefined || value === "" || typeof value === "boolean") {
		return null;
	}
	const amount = Number(value);
	return Number.isFinite(amount) ? amount : null;
}

function costCoverage(row) {
	if (row.costStatus === "none") return 0;
	const known = chartCost(row.estimatedCostUsd) !== null ? KNOWN_COST : 0;
	const missing = !known || row.costStatus === "partial" || Number(row.unpricedRecords) > 0;
	return known | (missing ? MISSING_COST : 0);
}

export function usageCostStatus(coverage) {
	return ["none", "complete", "unavailable", "partial"][coverage] || "none";
}

export function usageSeries(providerDaily, daily, metric) {
	const isCost = metric === "cost";
	const providers = [];
	const byDateProvider = new Map();
	const coverageByDate = new Map();
	for (const cell of providerDaily || []) {
		const prov = normalizeProviderKey(cell.provider);
		if (!providers.includes(prov)) providers.push(prov);
		const val = isCost ? chartCost(cell.estimatedCostUsd) : analyticsTokens(cell);
		if (isCost) {
			const coverage = coverageByDate.get(cell.date) || new Map();
			coverage.set(prov, (coverage.get(prov) || 0) | costCoverage(cell));
			coverageByDate.set(cell.date, coverage);
		}
		if (val === null || val === undefined) continue;
		const map = byDateProvider.get(cell.date) || new Map();
		map.set(prov, (map.get(prov) || 0) + Number(val));
		byDateProvider.set(cell.date, map);
	}

	if (!providers.length) {
		const rows = (daily || []).map((d) => ({
			date: d.date,
			[USAGE_TOTAL_SERIES]: isCost ? chartCost(d.estimatedCostUsd) : analyticsTokens(d),
			...(isCost && { costCoverage: new Map([[USAGE_TOTAL_SERIES, costCoverage(d)]]) }),
		}));
		return { series: [USAGE_TOTAL_SERIES], rows };
	}

	const rows = (daily || []).map((d) => {
		const row = { date: d.date };
		const pMap = byDateProvider.get(d.date);
		if (isCost) {
			const coverage = new Map(coverageByDate.get(d.date));
			const total =
				d.costStatus !== undefined || d.estimatedCostUsd !== undefined
					? costCoverage(d)
					: [...coverage.values()].reduce((sum, value) => sum | value, 0);
			row.costCoverage = coverage.set(USAGE_TOTAL_SERIES, total);
		}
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
		if (row.costCoverage) {
			target.costCoverage ??= new Map();
			for (const [key, coverage] of row.costCoverage) {
				target.costCoverage.set(key, (target.costCoverage.get(key) || 0) | coverage);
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

// Per provider: what the period's usage would cost at API prices, next to the
// chosen plan's fee for the same number of days. Nothing else: no projections.
export function computeUsageSavings(result, choices = {}) {
	if (!result) return null;
	const days = Math.max(1, collectedDates(result).length);
	const months = days / 30;
	const subList = Array.isArray(result.subscriptionProviders)
		? result.subscriptionProviders
		: null;

	const rows = usageProviders(result.models)
		.flatMap((row) => {
			if (!isUsageSavingsProvider(row.provider) || !row.cost) return [];
			const planId = usagePlanId(row.provider, choices, subList);
			const plan = usageSubscriptionPlan(row.provider, planId);
			return [
				{
					provider: row.provider,
					planId,
					plan,
					apiUsd: row.cost,
					paidUsd: plan ? plan.monthlyUsd * months : row.cost,
				},
			];
		})
		.sort((a, b) => b.apiUsd - a.apiUsd);

	return { rows, days };
}

// ---- Subscription plan limits & capacity thresholds -----------------------

export const PLAN_LIMIT_WINDOWS = [
	{ key: "five_hour", label: "5-hour limit" },
	{ key: "daily", label: "Daily limit" },
	{ key: "weekly", label: "Weekly limit" },
	{ key: "monthly", label: "Monthly limit" },
	{ key: "seven_day_sonnet", label: "Sonnet weekly limit" },
	{ key: "seven_day_opus", label: "Opus weekly limit" },
];

const WINDOW_LABELS = Object.fromEntries(PLAN_LIMIT_WINDOWS.map((w) => [w.key, w.label]));

export function planLimitPct(value) {
	if (value === null || value === undefined || value === "" || typeof value === "boolean") {
		return 0;
	}
	const n = Number(value);
	if (!Number.isFinite(n)) return 0;
	return Math.round(Math.min(100, Math.max(0, n)));
}

export function planLimitRawPct(value) {
	if (value === null || value === undefined || value === "" || typeof value === "boolean") {
		return null;
	}
	const n = Number(value);
	if (!Number.isFinite(n)) return null;
	return Math.min(100, Math.max(0, n));
}

export function planLimitRemainingPct(usedValue, explicitRemaining = null) {
	if (
		explicitRemaining !== null &&
		explicitRemaining !== undefined &&
		explicitRemaining !== "" &&
		typeof explicitRemaining !== "boolean"
	) {
		const rem = Number(explicitRemaining);
		if (Number.isFinite(rem)) return Math.max(0, Math.min(100, rem));
	}
	const used = planLimitRawPct(usedValue);
	if (used === null) return null;
	return Math.max(0, Math.min(100, Number((100 - used).toFixed(1))));
}

export function formatCapacityPct(value) {
	if (value === null || value === undefined || value === "" || typeof value === "boolean") {
		return "—";
	}
	const n = Number(value);
	if (!Number.isFinite(n)) return "—";
	const clamped = Math.max(0, Math.min(100, n));
	// Avoid rounding 99.6% up to 100% or 0.4% down to 0%.
	if (clamped > 0 && clamped < 1) return `${Number(clamped.toFixed(1))}%`;
	if (clamped > 99 && clamped < 100) return `${Number(clamped.toFixed(1))}%`;
	const rounded = Math.round(clamped * 10) / 10;
	return Number.isInteger(rounded) ? `${rounded}%` : `${rounded}%`;
}

// Threshold classification using authoritative unrounded used percentage:
// <80%: normal, 80-<95%: warning, 95-<100%: critical, >=100%: exhausted.
export function capacityStatus(usedPct) {
	if (
		usedPct === null ||
		usedPct === undefined ||
		usedPct === "" ||
		typeof usedPct === "boolean"
	) {
		return "normal";
	}
	const n = Number(usedPct);
	if (!Number.isFinite(n) || n < 80) return "normal";
	if (n >= 100) return "exhausted";
	if (n >= 95) return "critical";
	return "warning";
}

export function capacityStatusLabel(status) {
	switch (status) {
		case "exhausted":
			return "Limit reached";
		case "critical":
			return "Nearly used";
		case "warning":
			return "Nearing limit";
		default:
			return "";
	}
}

export function normalizeSubscriptionWindows(providerRow) {
	if (!providerRow || typeof providerRow !== "object") return [];
	if (Array.isArray(providerRow.normalizedWindows) && providerRow.normalizedWindows.length) {
		return providerRow.normalizedWindows
			.filter((w) => w && typeof w === "object" && planLimitRawPct(w.usedPercent) !== null)
			.map((w) => {
				const rawUsed = Math.max(0, Math.min(100, Number(w.usedPercent)));
				const rem = planLimitRemainingPct(rawUsed, w.remainingPercent);
				const status = capacityStatus(rawUsed);
				return {
					key: String(w.id || "window"),
					label:
						w.label ||
						WINDOW_LABELS[w.id] ||
						String(w.id || "Limit").replace(/_/g, " "),
					usedRaw: rawUsed,
					pct: planLimitPct(rawUsed),
					remainingPct: rem,
					resetsAt: w.resetsAt || null,
					reset: planLimitReset(w.resetsAt),
					status,
					statusLabel: capacityStatusLabel(status),
					durationSeconds: w.durationSeconds || null,
					scope: w.scope || "account",
					model: w.model || null,
				};
			});
	}
	const windowsObj =
		providerRow.windows && typeof providerRow.windows === "object" ? providerRow.windows : {};
	const knownKeys = PLAN_LIMIT_WINDOWS.map((w) => w.key).filter((k) => k in windowsObj);
	const extraKeys = Object.keys(windowsObj).filter((k) => !knownKeys.includes(k));
	return [...knownKeys, ...extraKeys]
		.map((key) => {
			const w = windowsObj[key];
			if (!w || typeof w !== "object") return null;
			const rawUsed = planLimitRawPct(w.used_pct);
			if (rawUsed === null) return null;
			const rem = planLimitRemainingPct(rawUsed, w.remaining_pct);
			const status = capacityStatus(rawUsed);
			return {
				key,
				label: w.label || WINDOW_LABELS[key] || key.replace(/_/g, " "),
				usedRaw: rawUsed,
				pct: planLimitPct(rawUsed),
				remainingPct: rem,
				resetsAt: w.resets_at || null,
				reset: planLimitReset(w.resets_at),
				status,
				statusLabel: capacityStatusLabel(status),
				durationSeconds: w.duration_seconds || null,
				scope: w.scope || "account",
				model: w.model || null,
			};
		})
		.filter(Boolean);
}

export function usageCurrencyAmount(value, currency = "USD") {
	if (
		value === null ||
		value === undefined ||
		value === "" ||
		typeof value === "boolean" ||
		!Number.isFinite(Number(value))
	) {
		return "Unavailable";
	}
	const code = String(currency || "USD")
		.trim()
		.toUpperCase();
	if (code === "USD") return usageCost(value);
	const n = Number(value);
	if (n > 0 && n < 1e-6) return `<${code} 0.000001`;
	const abs = Math.abs(n);
	const decimals =
		abs > 0 && abs < 0.01 ? Math.min(6, Math.max(2, -Math.floor(Math.log10(abs)) + 1)) : 2;
	try {
		return new Intl.NumberFormat("en-US", {
			style: "currency",
			currency: code,
			minimumFractionDigits: decimals,
			maximumFractionDigits: decimals,
		}).format(n);
	} catch {
		const sign = n < 0 ? "-" : "";
		return `${sign}${code} ${abs.toLocaleString("en-US", {
			minimumFractionDigits: decimals,
			maximumFractionDigits: decimals,
		})}`;
	}
}

export function isValidBalancePayload(payload) {
	return Boolean(
		payload &&
			typeof payload === "object" &&
			!Array.isArray(payload) &&
			Array.isArray(payload.providers)
	);
}

function isSameCalendarDay(a, b) {
	return (
		a.getFullYear() === b.getFullYear() &&
		a.getMonth() === b.getMonth() &&
		a.getDate() === b.getDate()
	);
}

// "3:10 PM" today, "tomorrow at 9:30 AM" when crossing midnight, "Mon" within a week, else "Dec 28".
export function planLimitReset(resetsAt, now = new Date(), locale = undefined) {
	if (!resetsAt) return "";
	const d = new Date(resetsAt);
	if (Number.isNaN(d.getTime())) return "";
	const hoursAway = (d.getTime() - now.getTime()) / 36e5;
	if (hoursAway < 24) {
		const timeText = new Intl.DateTimeFormat(locale, {
			hour: "numeric",
			minute: "2-digit",
		}).format(d);
		if (isSameCalendarDay(d, now)) return timeText;
		const tomorrow = new Date(now);
		tomorrow.setDate(tomorrow.getDate() + 1);
		if (isSameCalendarDay(d, tomorrow)) return `tomorrow at ${timeText}`;
		return timeText;
	}
	if (hoursAway < 24 * 6) {
		return new Intl.DateTimeFormat(locale, { weekday: "short" }).format(d);
	}
	return new Intl.DateTimeFormat(locale, { month: "short", day: "numeric" }).format(d);
}

export function planLimitResetTitle(resetsAt, locale = undefined) {
	if (!resetsAt) return "";
	const d = new Date(resetsAt);
	if (Number.isNaN(d.getTime())) return "";
	return new Intl.DateTimeFormat(locale, {
		dateStyle: "medium",
		timeStyle: "short",
	}).format(d);
}
