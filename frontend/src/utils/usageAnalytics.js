// Pure helpers for the Usage Dashboard (formatting, series
// bucketing, provider names and colours, plan limits and API credits).
// No DOM/framework imports so it is directly testable under `node --test`.

export const USAGE_PERIODS = [
	{ label: "Last 7 days", value: "7d" },
	{ label: "Last 30 days", value: "30d" },
	{ label: "Last 90 days", value: "90d" },
];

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

export function usageProviders(models) {
	const map = new Map();
	for (const m of models || []) {
		const provider = normalizeProviderKey(m.provider);
		map.set(provider, (map.get(provider) || 0) + analyticsTokens(m));
	}
	return [...map].map(([provider, tokens]) => ({ provider, tokens }));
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

// One value per day and provider. A provider with no usage that day is null, not 0.
export function usageSeries(providerDaily, daily) {
	const series = [];
	const byDate = new Map();
	for (const cell of providerDaily || []) {
		const provider = normalizeProviderKey(cell.provider);
		if (!series.includes(provider)) series.push(provider);
		const day = byDate.get(cell.date) || new Map();
		day.set(provider, (day.get(provider) || 0) + analyticsTokens(cell));
		byDate.set(cell.date, day);
	}
	if (!series.length) {
		return {
			series: [USAGE_TOTAL_SERIES],
			rows: (daily || []).map((d) => ({
				date: d.date,
				[USAGE_TOTAL_SERIES]: analyticsTokens(d),
			})),
		};
	}
	const rows = (daily || []).map((d) => {
		const day = byDate.get(d.date);
		return {
			date: d.date,
			...Object.fromEntries(series.map((p) => [p, day?.get(p) ?? null])),
		};
	});
	return { series, rows };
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

// Whether an API credit row has something to show: an amount, or a reason worth reading.
// A provider that did not answer this time has neither.
export function hasCreditToShow(row) {
	return Boolean(
		row &&
			typeof row === "object" &&
			(row.balance ||
				(Array.isArray(row.balances) && row.balances.length > 0) ||
				row.spendingLimit ||
				row.status === "not_authorized" ||
				row.status === "rate_limited")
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
