// Pure builders for the LLM Monitor echarts (plain option objects; node:test-able).
import { LIGHT_VARS, DARK_VARS } from "../theme.js";
import {
	usageAxisCost,
	usageCompact,
	usageCost,
	usageCostStatus,
	usageNumber,
	usageProviderName,
	USAGE_TOTAL_SERIES,
} from "../utils/usageAnalytics.js";
const GREEN = "#48bb74",
	AMBER = "#f6ad55",
	RED = "#fc8181";

export function budgetGaugeOption(used, limit, dark = false) {
	const lim = Number(limit) || 0;
	if (lim <= 0) return null;
	const val = Math.max(0, Number(used) || 0);
	const pct = Math.min(100, Math.round((val / lim) * 100));
	const text = dark ? DARK_VARS["--text-2"] : LIGHT_VARS["--text-2"];
	const track = dark ? DARK_VARS["--surface-2"] : LIGHT_VARS["--border"];
	const color = pct >= 90 ? RED : pct >= 70 ? AMBER : GREEN;
	return {
		series: [
			{
				type: "gauge",
				startAngle: 210,
				endAngle: -30,
				min: 0,
				max: 100,
				progress: { show: true, width: 14, itemStyle: { color } },
				axisLine: { lineStyle: { width: 14, color: [[1, track]] } },
				axisTick: { show: false },
				splitLine: { show: false },
				axisLabel: { show: false },
				pointer: { show: false },
				anchor: { show: false },
				detail: {
					valueFormatter: (v) => `${v}%`,
					color: text,
					fontSize: 22,
					offsetCenter: [0, "10%"],
				},
				data: [{ value: pct }],
			},
		],
	};
}

// Real per-model rows (jarvis.account.get_llm_usage -> fleet-agent payload)
// are {model, provider, tokens_in, tokens_out, cost_usd} - there is no flat
// `tokens` or `cost` field. metric="tokens" (default) splits each model into
// its in/out bars (stacked, so the bar length is still the model's total)
// rather than collapsing to one number, which also gives the axis-trigger
// tooltip (chartTheme.js) real "Tokens in" / "Tokens out" values to show
// instead of a single hardcoded "Tokens" series. metric="cost" reads
// cost_usd for a per-model spend view.
export function perModelBarSpec(perModel, metric = "tokens") {
	const rows = Array.isArray(perModel) ? perModel : [];
	const x = rows.map((r) => String((r && r.model) || ""));
	if (metric === "cost") {
		const data = rows.map((r) => Number(r && r.cost_usd) || 0);
		// All-zero cost is real (BYO-key pools may not compute per-model spend) but
		// would otherwise render the same "axes with no bars" pathology this file
		// exists to fix - chartTheme only nulls out a chart when a series has no
		// data POINTS, and [0, 0, ...] still has points. Skip the chart instead.
		// Hide only when there is NO cost signal at all (every value exactly 0).
		// A negative value (a credit/refund adjustment) is real data, not "empty".
		if (!data.some((v) => v !== 0)) return null;
		return {
			type: "bar",
			x,
			series: [{ name: "Cost ($)", data }],
			options: { horizontal: true },
		};
	}
	return {
		type: "bar",
		x,
		series: [
			{ name: "Tokens in", data: rows.map((r) => Number(r && r.tokens_in) || 0) },
			{ name: "Tokens out", data: rows.map((r) => Number(r && r.tokens_out) || 0) },
		],
		options: { horizontal: true, stacked: true },
	};
}

// Shared USD formatter for the Cost tile (and any per-model cost readout).
// null/undefined/NaN and 0 all render as "$0.00" rather than "$NaN" or a bare
// "$". Sub-cent spend would otherwise round to the same "$0.00" as no spend
// at all, so a genuinely nonzero-but-tiny amount gets extra precision instead
// of silently reading as free.
export function formatUsd(v) {
	const n = Number(v);
	if (!Number.isFinite(n)) return "$0.00";
	const decimals = n !== 0 && Math.abs(n) < 0.01 ? 4 : 2;
	// Sign before the $ ("-$12.30", not "$-12.30") for the credit/refund case.
	const sign = n < 0 ? "-" : "";
	return `${sign}$${Math.abs(n).toLocaleString("en-US", {
		minimumFractionDigits: decimals,
		maximumFractionDigits: decimals,
	})}`;
}

function formatChartTick(dateStr, bucket) {
	const day = new Date(`${dateStr}T12:00:00Z`);
	if (Number.isNaN(day.getTime())) return String(dateStr);
	return new Intl.DateTimeFormat(
		"en-US",
		bucket === "month"
			? { month: "short", timeZone: "UTC" }
			: { month: "short", day: "numeric", timeZone: "UTC" }
	).format(day);
}

function formatChartTooltipDate(dateStr, bucket) {
	const day = new Date(`${dateStr}T12:00:00Z`);
	if (Number.isNaN(day.getTime())) return String(dateStr);
	if (bucket === "month") {
		return new Intl.DateTimeFormat("en-US", {
			month: "long",
			year: "numeric",
			timeZone: "UTC",
		}).format(day);
	}
	const formatted = new Intl.DateTimeFormat("en-US", {
		month: "short",
		day: "numeric",
		year: "numeric",
		timeZone: "UTC",
	}).format(day);
	return bucket === "week" ? `Week of ${formatted}` : formatted;
}

function escapeTooltip(value) {
	const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
	return String(value).replace(/[&<>"']/g, (char) => entities[char]);
}

export function usageTrendBarOption({
	rows = [],
	series = [],
	metric = "cost",
	bucket = "day",
	seriesColor = () => "#2490ef",
	dark = false,
} = {}) {
	if (!Array.isArray(rows) || !rows.length || !Array.isArray(series) || !series.length) {
		return null;
	}
	const isCost = metric === "cost";
	const hasData = rows.some((row) =>
		series.some((key) => Number.isFinite(row?.[key]) && (isCost || row[key] !== 0))
	);
	if (!hasData) return null;

	const palette = dark ? DARK_VARS : LIGHT_VARS;
	const textMuted = palette["--text-2"];
	const textPrimary = palette["--text"];
	const gridColor = palette["--border"];
	const surface = palette["--surface"];
	const named = series[0] !== USAGE_TOTAL_SERIES;
	const formatValue = (value) => (isCost ? usageCost(value) : `${usageNumber(value)} tokens`);

	// Determine topmost active series per column so only the top bar segment gets rounded corners.
	const topIndexByCol = rows.map((row) => {
		let top = -1;
		series.forEach((key, idx) => {
			if (Number(row && row[key]) > 0) top = idx;
		});
		return top;
	});

	const echartSeries = series.map((key, sIdx) => {
		const color = named ? seriesColor(key) : "#2490ef";
		return {
			name: named ? usageProviderName(key) : isCost ? "Cost" : "Tokens",
			type: "bar",
			stack: "usage",
			barMaxWidth: 26,
			barCategoryGap: "28%",
			data: rows.map((row, colIdx) => {
				const raw = row ? row[key] : null;
				const val = Number.isFinite(raw) ? raw : null;
				const isTop = topIndexByCol[colIdx] === sIdx;
				return {
					value: val,
					itemStyle: {
						color,
						borderRadius: isTop ? [4, 4, 0, 0] : [0, 0, 0, 0],
					},
				};
			}),
		};
	});

	const tooltipCss =
		"white-space:normal;overflow-wrap:anywhere;box-sizing:border-box;max-width:";
	const tooltipWidth = `${tooltipCss}min(240px,calc(100vw - 48px));`;
	return {
		backgroundColor: "transparent",
		animation: false,
		grid: { left: 8, right: 8, top: 12, bottom: 4, containLabel: true },
		tooltip: {
			trigger: "axis",
			confine: true,
			extraCssText: tooltipWidth,
			backgroundColor: surface,
			borderColor: gridColor,
			borderWidth: 1,
			textStyle: { color: textPrimary, fontSize: 12 },
			axisPointer: {
				type: "shadow",
				shadowStyle: {
					color: dark ? "rgba(255,255,255,0.04)" : "rgba(0,0,0,0.03)",
				},
			},
			formatter: (params) => {
				if (!Array.isArray(params) || !params.length) return "";
				const row = rows[params[0].dataIndex];
				const date = row?.date || params[0].axisValue;
				const header = escapeTooltip(formatChartTooltipDate(date, bucket));
				const status = usageCostStatus(row?.costCoverage?.get(USAGE_TOTAL_SERIES));
				const lines = [];
				let total = 0;
				let known = 0;
				for (const key of series) {
					const value = row?.[key];
					const coverage = usageCostStatus(row?.costCoverage?.get(key));
					const hasValue = Number.isFinite(value);
					if (hasValue) {
						total += value;
						known++;
					}
					if (!named || (!hasValue && (!isCost || coverage !== "unavailable"))) continue;
					if (!isCost && value === 0) continue;
					const name = escapeTooltip(usageProviderName(key));
					const amount = escapeTooltip(formatValue(value));
					const note = isCost && coverage === "partial" ? " (partial)" : "";
					lines.push(`<div>${name} <strong>${amount}</strong>${note}</div>`);
				}
				const amount = escapeTooltip(formatValue(known || !isCost ? total : null));
				const partial = isCost && status === "partial";
				if (!lines.length) lines.push(`<div>${amount}</div>`);
				else if (known > 1 || partial)
					lines.push(`<div><strong>Total ${amount}</strong></div>`);
				if (partial) lines.push("<div>Partial pricing</div>");
				return `<div style="font-weight:600;margin-bottom:4px">${header}</div>${lines.join(
					""
				)}`;
			},
		},
		xAxis: {
			type: "category",
			data: rows.map((r) => r.date),
			axisLine: { show: false },
			axisTick: { show: false },
			axisLabel: {
				color: textMuted,
				fontSize: 11,
				margin: 10,
				hideOverlap: true,
				formatter: (v) => formatChartTick(v, bucket),
			},
		},
		yAxis: {
			type: "value",
			splitNumber: 4,
			axisLine: { show: false },
			axisTick: { show: false },
			axisLabel: {
				color: textMuted,
				fontSize: 11,
				formatter: (v) => (isCost ? usageAxisCost(v) : usageCompact(v)),
			},
			splitLine: {
				lineStyle: { color: gridColor, type: "solid" },
			},
		},
		series: echartSeries,
		media: [
			{
				query: { maxWidth: 480 },
				option: {
					xAxis: {
						axisLabel: { interval: Math.max(0, Math.ceil(rows.length / 4) - 1) },
					},
					yAxis: { splitNumber: 3 },
					tooltip: { extraCssText: tooltipWidth },
				},
			},
			{
				query: { maxWidth: 280 },
				option: {
					tooltip: { extraCssText: `${tooltipCss}min(164px,calc(100vw - 48px));` },
				},
			},
			{
				option: {
					xAxis: { axisLabel: { interval: "auto" } },
					yAxis: { splitNumber: 4 },
					tooltip: { extraCssText: tooltipWidth },
				},
			},
		],
	};
}
