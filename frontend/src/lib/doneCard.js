// The done state of a confirmed approval, drawn from its saved tool row so it sits where the
// card was in the thread (time order, survives a reload) and replaces the separate receipt chip.
// Pure; ApprovalDone draws it. null for every row that keeps its receipt chip: auto-applied,
// discarded, failed, draft-card receipts, and tools that never had a record card.
import { receiptView } from "./actionSummary.js";

export const DONE_CARD_TOOLS = new Set([
	"create_doc",
	"create_docs",
	"update_doc",
	"submit_doc",
	"cancel_doc",
	"amend_doc",
	"apply_workflow_action",
]);

function parse(v) {
	if (v == null || typeof v === "object") return v;
	try {
		return JSON.parse(v);
	} catch (e) {
		return null;
	}
}

// One record: "Open ↗" to the record. Several: "Open list ↗" to the doctype's list filtered to
// exactly those records.
function openLink(view) {
	const links = (view.targets || []).filter((t) => t && t.url);
	if (!links.length) return { label: "", href: "" };
	if (links.length === 1) return { label: "Open ↗", href: links[0].url };
	const base = links[0].url.replace(/\/[^/]*$/, "");
	const names = JSON.stringify(["in", links.map((t) => t.name)]);
	return { label: "Open list ↗", href: `${base}?name=${encodeURIComponent(names)}` };
}

// A batch's grey line: the names it made as a range, so the link's list reads as exactly these,
// and how many were not made (a one-card create that ended with some rows failed or left out).
function subOf(view, result) {
	const names = (view.targets || []).map((t) => t && t.name).filter(Boolean);
	const data = (result && result.data) || {};
	const parts = [];
	if (names.length > 1) {
		parts.push(
			`${names[0]} to ${names[names.length - 1]}, in the ${
				view.doctype
			} list filtered to these ${names.length}`
		);
	}
	const failed = Array.isArray(data.failed) ? data.failed.length : 0;
	if (failed) parts.push(`${failed} failed`);
	const left = Number(data.not_created) || 0;
	if (left) parts.push(`${left} not created`);
	return parts.join(". ");
}

export function doneCardFor(row, nowMs = Date.now()) {
	if (!row || row.role !== "tool" || row.action_outcome !== "confirmed") return null;
	if (!DONE_CARD_TOOLS.has(row.tool_name) || row.draft_receipt) return null;
	const view = receiptView(
		row.tool_name,
		parse(row.tool_args) || {},
		parse(row.tool_result),
		"confirmed"
	);
	if (view.icon !== "confirmed") return null;
	const stamp = Date.parse(String(row.creation || "").replace(" ", "T"));
	return {
		state: "done",
		title: view.title,
		sub: subOf(view, parse(row.tool_result)),
		result: openLink(view),
		at: Number.isFinite(stamp) ? stamp : nowMs,
		now: nowMs,
	};
}

// The done card the saved tool row will draw for a confirm reply, so the session record can say
// the same words before the row arrives. null unless it carries a link to the record (a reply of
// another shape would read "Created a record", worse than the record's own words).
export function rowCardOf(tool, reply) {
	const card = doneCardFor({
		role: "tool",
		tool_name: tool,
		action_outcome: "confirmed",
		tool_args: {},
		tool_result: reply,
	});
	return card && card.result && card.result.href ? card : null;
}

// The tool row that draws a session record's card (ChatView settledApprovals), if it is in the
// thread yet. Only rows after the one the record was answered under count (rec.after), so an
// older approval of the same tool never stands in for a new one, and a row in `taken` already
// draws another record.
function coverOf(rec, rows, taken, others = new Set()) {
	if (!rec || rec.state !== "done" || rec.approveAll) return null;
	const list = rows || [];
	// A card parked with others in one turn is saved BEFORE the replies that came after it, so its
	// row can sit above the row the record was answered under: the row's own token finds it.
	const own =
		rec.token && list.find((r) => r && r.role === "tool" && r.tool_call_id === rec.token);
	if (own && !taken.has(own) && doneCardFor(own)) return own;
	const at = rec.after ? list.findIndex((r) => r && r.name === rec.after) : -1;
	const label = rec.result && rec.result.label;
	return (
		(at >= 0 ? list.slice(at + 1) : list).find((r) => {
			if (!r || r.role !== "tool" || r.tool_name !== rec.tool || taken.has(r)) return false;
			// the row of another answered card is that card's, not this one's
			if (r.tool_call_id && others.has(r.tool_call_id)) return false;
			if (!doneCardFor(r)) return false;
			if (!label) return true;
			const v = receiptView(
				r.tool_name,
				parse(r.tool_args) || {},
				parse(r.tool_result),
				"confirmed"
			);
			return v.targets.some((t) => t.name === label);
		}) || null
	);
}

// A session record of an approved card is covered once its own tool row is in the thread: that row
// draws the card, so the record must not draw a second one.
export function settledCovered(rec, rows) {
	return !!coverOf(rec, rows, new Set());
}

// The records no tool row draws yet, oldest first; one row covers at most one record, so two cards
// of the same tool answered one after the other each keep their own until their own row lands.
export function settledUncovered(recs, rows) {
	const taken = new Set();
	const tokens = (recs || []).map((r) => r.token).filter(Boolean);
	return (recs || []).filter((rec) => {
		const row = coverOf(rec, rows, taken, new Set(tokens.filter((t) => t !== rec.token)));
		if (row) taken.add(row);
		return !row;
	});
}

// Where each uncovered record is drawn: under the thread row it was answered under (rec.after), so
// every row that comes later (the working loader, the reply) sits below the done card. A record
// whose row is not in the thread keeps the old place, after the last row. `rowNames` is the names
// of the thread rows in screen order, the live placeholder included.
export function settledSlots(recs, rowNames) {
	const names = new Set(rowNames || []);
	const byRow = {};
	const trailing = [];
	for (const rec of recs || []) {
		if (rec.after && names.has(rec.after)) (byRow[rec.after] ||= []).push(rec);
		else trailing.push(rec);
	}
	return { byRow, trailing };
}

// The row a record is drawn under: the last thread row before the card's own saved row, because
// that is where the saved row will draw the card once it is confirmed (rows sit in the order they
// were saved, and a card parked together with another, or before a reply, is saved above them).
// A card with no saved row yet (it arrived live) sits under the last row of the thread. `allRows`
// is every loaded message, `shownRows` the ones the thread draws.
export function settleAnchorFor(token, allRows, shownRows) {
	const all = allRows || [];
	const shown = shownRows || [];
	const names = new Set(shown.map((r) => r.name));
	const at = token
		? all.findIndex((r) => r && r.role === "tool" && r.tool_call_id === token)
		: -1;
	if (at < 0) return shown.length ? shown[shown.length - 1].name : "";
	for (let i = at - 1; i >= 0; i--) if (names.has(all[i].name)) return all[i].name;
	return "";
}
