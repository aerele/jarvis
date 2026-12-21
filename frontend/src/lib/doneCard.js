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
		result: openLink(view),
		at: Number.isFinite(stamp) ? stamp : nowMs,
		now: nowMs,
	};
}

// A session record of an approved card (ChatView settledApprovals) is covered once its own tool
// row is in the thread: that row draws the card, so the record must not draw a second one.
export function settledCovered(rec, rows) {
	if (!rec || rec.state !== "done" || rec.approveAll) return false;
	const label = rec.result && rec.result.label;
	return (rows || []).some((r) => {
		if (!r || r.role !== "tool" || r.tool_name !== rec.tool) return false;
		const card = doneCardFor(r);
		if (!card) return false;
		if (!label) return true;
		const v = receiptView(
			r.tool_name,
			parse(r.tool_args) || {},
			parse(r.tool_result),
			"confirmed"
		);
		return v.targets.some((t) => t.name === label);
	});
}
