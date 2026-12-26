import { test } from "node:test";
import assert from "node:assert/strict";
import { usageTrendBarOption } from "./usageCharts.js";

test("usageTrendBarOption: no chart without tokens", () => {
	for (const rows of [
		[],
		[{ date: "2026-12-16", anthropic: null }],
		[{ date: "2026-12-16", anthropic: 0 }],
	]) {
		assert.equal(usageTrendBarOption({ rows, series: ["anthropic"] }), null);
	}
});

test("usageTrendBarOption: builds stacked bar option with rounded top segment", () => {
	const opt = usageTrendBarOption({
		rows: [
			{ date: "2026-12-16", anthropic: 5, openai: 3 },
			{ date: "2026-12-17", anthropic: 4, openai: 0 },
		],
		series: ["anthropic", "openai"],
		bucket: "day",
		seriesColor: (p) => (p === "anthropic" ? "#D97757" : "#10A37F"),
	});
	assert.ok(opt);
	assert.equal(opt.series.length, 2);
	// On 2026-12-16, openai (index 1) is the topmost non-zero segment
	assert.deepEqual(opt.series[0].data[0].itemStyle.borderRadius, [0, 0, 0, 0]);
	assert.deepEqual(opt.series[1].data[0].itemStyle.borderRadius, [4, 4, 0, 0]);
	// On 2026-12-17, anthropic (index 0) is the topmost non-zero segment
	assert.deepEqual(opt.series[0].data[1].itemStyle.borderRadius, [4, 4, 0, 0]);
});

test("usageTrendBarOption: tooltip lists each provider and the total, escaped and confined", () => {
	const provider = '<img src=x onerror="alert(1)">';
	const opt = usageTrendBarOption({
		rows: [
			{ date: "<script>", [provider]: 5000, anthropic: 2000, openai: null },
			{ date: "2026-12-17", [provider]: null, anthropic: 1 },
		],
		series: [provider, "anthropic", "openai"],
		dark: true,
	});
	const tooltip = opt.tooltip.formatter([{ dataIndex: 0 }]);
	assert.match(tooltip, /&lt;img/);
	assert.match(tooltip, /&lt;script&gt;/);
	assert.doesNotMatch(tooltip, /<img|<script|OpenAI/);
	assert.match(tooltip, /Claude <strong>2,000 tokens/);
	assert.match(tooltip, /Total 7,000 tokens/);
	assert.doesNotMatch(opt.tooltip.formatter([{ dataIndex: 1 }]), /Total/);
	assert.equal(opt.tooltip.confine, true);
	assert.match(opt.tooltip.extraCssText, /overflow-wrap:anywhere/);
});
