// Pure builders for the LLM Monitor echarts (plain option objects; node:test-able).
import { LIGHT_VARS, DARK_VARS } from "../theme.js";
import {
	usageCompact,
	usageNumber,
	usageProviderName,
	USAGE_TOTAL_SERIES,
} from "../utils/usageAnalytics.js";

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
	bucket = "day",
	seriesColor = () => "#2490ef",
	dark = false,
} = {}) {
	if (!Array.isArray(rows) || !rows.length || !Array.isArray(series) || !series.length) {
		return null;
	}
	const hasData = rows.some((row) =>
		series.some((key) => Number.isFinite(row?.[key]) && row[key] !== 0)
	);
	if (!hasData) return null;

	const palette = dark ? DARK_VARS : LIGHT_VARS;
	const textMuted = palette["--text-2"];
	const textPrimary = palette["--text"];
	const gridColor = palette["--border"];
	const surface = palette["--surface"];
	const named = series[0] !== USAGE_TOTAL_SERIES;
	const formatValue = (value) => `${usageNumber(value)} tokens`;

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
			name: named ? usageProviderName(key) : "Tokens",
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
				let total = 0;
				const lines = [];
				for (const key of series) {
					const value = row?.[key];
					if (!Number.isFinite(value) || value === 0) continue;
					total += value;
					if (!named) continue;
					const name = escapeTooltip(usageProviderName(key));
					lines.push(
						`<div>${name} <strong>${escapeTooltip(formatValue(value))}</strong></div>`
					);
				}
				const amount = escapeTooltip(formatValue(total));
				if (!lines.length) lines.push(`<div>${amount}</div>`);
				else if (lines.length > 1)
					lines.push(`<div><strong>Total ${amount}</strong></div>`);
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
				formatter: (v) => usageCompact(v),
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
