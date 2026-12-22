import test from "node:test";
import assert from "node:assert/strict";
import { groupConversations, rowTime } from "./chatGroups.js";

// Noon local time, so "yesterday" and "a week ago" never straddle a DST edge.
const NOW = new Date(2026, 11, 17, 12, 0, 0).getTime();
const at = (daysBack, hour = 9) => {
	const d = new Date(NOW);
	d.setDate(d.getDate() - daysBack);
	d.setHours(hour, 5, 0, 0);
	const pad = (n) => String(n).padStart(2, "0");
	return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(
		d.getHours()
	)}:${pad(d.getMinutes())}:00`;
};

test("groupConversations: starred first, then by calendar day, empty sections dropped", () => {
	const rows = [
		{ name: "a", last_active_at: at(0) },
		{ name: "b", last_active_at: at(1) },
		{ name: "c", last_active_at: at(3) },
		{ name: "d", last_active_at: at(30) },
		{ name: "s", last_active_at: at(30), starred: 1 },
	];
	const groups = groupConversations(rows, NOW);
	assert.deepEqual(
		groups.map((g) => [g.key, g.rows.map((r) => r.name)]),
		[
			["starred", ["s"]],
			["today", ["a"]],
			["yesterday", ["b"]],
			["week", ["c"]],
			["earlier", ["d"]],
		]
	);
});

test("groupConversations: a late-night chat from yesterday is not 'Today'", () => {
	const groups = groupConversations([{ name: "x", last_active_at: at(1, 23) }], NOW);
	assert.equal(groups[0].key, "yesterday");
});

test("groupConversations: keeps the server's order inside a section", () => {
	const rows = [
		{ name: "new", last_active_at: at(0, 11) },
		{ name: "old", last_active_at: at(0, 8) },
	];
	assert.deepEqual(
		groupConversations(rows, NOW)[0].rows.map((r) => r.name),
		["new", "old"]
	);
});

test("groupConversations: a missing or bad timestamp lands in Earlier, not lost", () => {
	const groups = groupConversations([{ name: "x" }, { name: "y", last_active_at: "nope" }], NOW);
	assert.deepEqual(
		groups.map((g) => [g.key, g.rows.length]),
		[["earlier", 2]]
	);
});

test("groupConversations: no rows gives no sections", () => {
	assert.deepEqual(groupConversations([], NOW), []);
	assert.deepEqual(groupConversations(undefined, NOW), []);
});

test("rowTime: clock today, Yesterday, weekday this week, date after", () => {
	assert.match(rowTime(at(0), NOW), /\b9.05/);
	assert.equal(rowTime(at(1), NOW), "Yesterday");
	const weekday = new Date(NOW - 3 * 86400000).toLocaleDateString(undefined, {
		weekday: "short",
	});
	assert.equal(rowTime(at(3), NOW), weekday);
	assert.match(rowTime(at(30), NOW), /\d/);
	assert.notEqual(rowTime(at(30), NOW), "Yesterday");
});

test("rowTime: nothing for a missing or bad timestamp", () => {
	assert.equal(rowTime(null, NOW), "");
	assert.equal(rowTime("nope", NOW), "");
});
