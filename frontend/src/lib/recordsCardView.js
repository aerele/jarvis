// One card for many records (a create_doc(docs=[...]) card the server stamps `rowwise`). Pure: the
// words, counts and rows RecordsCard draws, from the card the server parked plus the state of each
// row (which the server keeps per row, so a reload reads it back) and what only this screen knows
// (the ticks, the search, the row being made now).
//
// Sizes, from the canvas page "Chat: many records" (frame B0), all on the 8 px grid:
//   row 40 (failed row 56, room for its reason); the list shows 12 rows = 480, plus the 40 header
//   row = 520, the short side of the 840 column (840 / 1.618 = 519).
//   inner width 806 = 32 tick + 628 + 146 action; 628 = subject 388 + details 240 (1.617 : 1);
//   details 64 + 80 + 96.
import { cardBannerOf, cardWarningOf } from "./actionSummary.js";

export const ROW_H = 40;
export const FAILED_ROW_H = 56;
export const VISIBLE_ROWS = 12;
export const LIST_H = ROW_H * VISIBLE_ROWS;
export const DETAIL_WIDTHS = [64, 80, 96];
const PILL_LABELS = new Set(["priority", "status", "type", "severity", "state"]);

export function isRecordsCard(card) {
	return !!(
		card &&
		card.kind === "batch_create" &&
		card.rowwise === true &&
		Array.isArray(card.records) &&
		card.records.length
	);
}

function plural(word, n) {
	const w = String(word || "record");
	if (n === 1) return w;
	if (/[^aeiou]y$/i.test(w)) return `${w.slice(0, -1)}ies`;
	if (/(s|x|ch|sh)$/i.test(w)) return `${w}es`;
	return `${w}s`;
}

export function noun(card, n) {
	const types = new Set((card.records || []).map((r) => r && r.doctype).filter(Boolean));
	// a batch of several doctypes has no one word: "records"
	return types.size === 1 ? plural([...types][0], n) : plural("record", n);
}

// The columns after the subject: the labels of the first record's next three fields.
// A card whose records ERPNext totals (card.summary, stamped by the server) names its own: lines,
// date, total (240 = 48 + 88 + 104). The total comes from the row's preview.
export const SUMMARY_WIDTHS = [48, 88, 104];
export function columnsOf(card) {
	const s = card.summary;
	if (s) {
		return {
			subject: s.title,
			details: [s.count, s.date, s.total].map((label, i) => ({
				label,
				width: SUMMARY_WIDTHS[i],
				pill: false,
				right: i === 2,
			})),
		};
	}
	const first = (card.records[0] && card.records[0].rows) || [];
	const subject = first[0] ? first[0].label : "Name";
	const details = first.slice(1, 1 + DETAIL_WIDTHS.length).map((f, i) => ({
		label: f.label,
		width: DETAIL_WIDTHS[i],
		pill: PILL_LABELS.has(String(f.label || "").toLowerCase()),
	}));
	return { subject, details };
}

const cellOf = (record, label) => {
	const hit = (record.rows || []).find((f) => f && f.label === label);
	return hit && hit.value != null ? String(hit.value) : "";
};

export function rowStateOf(server, i) {
	const hit = server && server.rows && server.rows[String(i)];
	return hit && hit.s ? hit.s : "waiting";
}

// ui: { ticked: Set<number> | null (null = every open row), running: bool, current: number | null,
//       search: string, open: number | null }
export function viewOf(card, server = {}, ui = {}) {
	// a run the server makes in the background (server.run), or the moment between the click and its first reply
	const run = server.run || (ui.starting ? { state: "queued" } : null);
	const cols = columnsOf(card);
	const records = card.records;
	const total = records.length;
	const ticked = ui.ticked || null;
	// the server makes the rows in order: the first one still waiting is the one in flight
	const backgroundNow = !!run && run.state === "running";
	const firstWaiting = backgroundNow
		? records.findIndex((_, i) => rowStateOf(server, i) === "waiting")
		: -1;
	const rows = records.map((rec, i) => {
		let state = rowStateOf(server, i);
		if (ui.running && ui.current === i && state !== "created") state = "creating";
		else if (backgroundNow && state === "waiting" && i === firstWaiting) state = "creating";
		const entry = (server.rows && server.rows[String(i)]) || {};
		const open = state === "waiting";
		return {
			i,
			state,
			title:
				rec.title ||
				(rec.rows && rec.rows[0] && String(rec.rows[0].value || "")) ||
				`Row ${i + 1}`,
			cells: card.summary
				? [
						String((rec.summary && rec.summary.count) || ""),
						(rec.summary && rec.summary.date) || "",
						(ui.totals && ui.totals[i]) || "",
				  ]
				: cols.details.map((d) => cellOf(rec, d.label)),
			fields: (rec.rows || []).filter((f) => f && f.label),
			// what the row detail must also show: fields past the card's own cut and child tables
			more: Number(rec.extra) > 0 ? Number(rec.extra) : 0,
			tables: tablesOf(rec),
			hidden: hiddenOf(rec),
			doctype: entry.doctype || rec.doctype || "",
			name: entry.name || "",
			error: entry.error || "",
			ticked: open && (!ticked || ticked.has(i)),
		};
	});
	const count = (s) => rows.filter((r) => r.state === s).length;
	const created = count("created");
	const failed = count("failed");
	const removed = count("removed");
	const creating = count("creating");
	// the row in flight is neither waiting nor created: the count line says 37 waiting beside it
	const waiting = count("waiting");
	const requested = total - removed;
	const selected = rows.filter((r) => r.ticked && r.state === "waiting").length;
	const selectable = rows.filter((r) => r.state === "waiting").length;
	const what = noun(card, 2);
	let phase = "review";
	if (ui.running || run) phase = "running";
	else if (created > 0 && waiting + creating === 0 && failed > 0) phase = "failed";
	else if (created > 0 || failed > 0 || removed > 0) phase = "idle";
	const q = String(ui.search || "")
		.trim()
		.toLowerCase();
	const shown = rows.filter(
		(r) => !q || `${r.title} ${r.cells.join(" ")}`.toLowerCase().includes(q)
	);
	return {
		phase,
		total,
		created,
		failed,
		removed,
		waiting,
		requested,
		selected,
		selectable,
		allTicked: selectable > 0 && selected === selectable,
		columns: cols,
		// the risk line and the one warning line (money cap, app taint, ...) the check found:
		// the person approves the whole card, so they lead it
		banner: cardBannerOf(card),
		warning: cardWarningOf(card),
		rows,
		shown,
		what,
		title: titleOf(card, { phase, total, created, failed, requested, selected, selectable }),
		status: statusOf({ phase, selected, selectable, failed, removed, waiting }),
		primary: primaryOf(card, {
			run,
			phase,
			created,
			failed,
			requested,
			selected,
			waiting,
			selectable,
		}),
		hint: hintOf({ phase, total, run, checked: card.checked }),
		starting: !!run && run.state === "queued",
		stopping: !!run && run.state === "stopping",
		background: !!run,
		badge: phase === "review" ? "Draft" : phase === "failed" ? `${failed} failed` : "",
		progress: requested ? Math.round(((created + failed) / requested) * 100) : 0,
		unit: noun(card, 1),
	};
}

function titleOf(card, v) {
	if (v.phase === "review") return `Create ${v.total} ${noun(card, v.total)}`;
	if (v.phase === "running") return `Creating ${v.requested} ${noun(card, v.requested)}`;
	if (v.phase === "failed")
		return `Created ${v.created} of ${v.requested} ${noun(card, v.requested)}`;
	return `${v.created} of ${v.requested} ${noun(card, v.requested)} created`;
}

function statusOf(v) {
	if (v.phase === "review") return `${v.selected} of ${v.selectable} selected`;
	const parts = [];
	// once the run is over the badge beside the title says how many failed
	if (v.failed && v.phase !== "failed") parts.push(`${v.failed} failed`);
	if (v.removed) parts.push(`${v.removed} removed`);
	if (v.waiting) parts.push(`${v.waiting} waiting`);
	return parts.join(", ");
}

function primaryOf(card, v) {
	if (v.run && v.run.state === "queued") return "Starting";
	if (v.run && v.run.state === "stopping") return "Stopping";
	if (v.phase === "running")
		return `Creating ${Math.min(v.created + v.failed + 1, v.requested)} of ${v.requested}`;
	if (v.phase === "failed") return `Retry ${v.failed}`;
	if (v.phase === "idle") return `Create ${v.selected} more`;
	return `Create ${v.selected} ${noun(card, v.selected)}`;
}

function hintOf(v) {
	if (v.run && v.run.state === "stopping") return "The rest will wait";
	if (v.run) return "You can close this page";
	if (v.phase === "running") return "You can keep chatting";
	// the first rows were test-saved before the card was shown; the rest are checked as they are made
	if (v.phase === "review" && v.checked > 0)
		return `First ${v.checked} checked. The rest are checked as they are created.`;
	if (v.phase === "review" && v.total > VISIBLE_ROWS) return `Scroll for all ${v.total}`;
	return "";
}

// The failed rows go to the top of the list once the run is over; the created ones fold behind one
// line (B5): [{ rows: failed rows, folded: created rows }].
export function foldedOf(view) {
	if (view.phase !== "failed") return { top: view.shown, folded: [] };
	const failed = view.shown.filter((r) => r.state === "failed");
	const rest = view.shown.filter((r) => r.state !== "failed");
	return { top: failed, folded: rest };
}

export function rowHeight(row) {
	return row.state === "failed" ? FAILED_ROW_H : ROW_H;
}

// A record's child tables as the server drew them ({label, count, columns, rows: [{cells}], note,
// extra, extra_columns, unknown_columns}), each with its one remainder line.
function tablesOf(rec) {
	return (Array.isArray(rec.tables) ? rec.tables : [])
		.filter((t) => t && typeof t === "object")
		.map((t) => ({ ...t, remainder: tableNoteOf(t) }));
}

// The remainder line for a proposed child table: rows, columns and unknown keys the card did not draw.
export function tableNoteOf(t) {
	const parts = [];
	if (t.extra > 0) parts.push(`+${t.extra} more rows`);
	if (t.extra_columns > 0) parts.push(`+${t.extra_columns} more columns`);
	if (t.unknown_columns > 0)
		parts.push(
			`${t.unknown_columns} unrecognized field${t.unknown_columns === 1 ? "" : "s"} ignored`
		);
	return parts.join(" \u00b7 ");
}

// True when a record carries more than its collapsed row shows: child tables or fields past the cut.
function hiddenOf(rec) {
	return (Array.isArray(rec.tables) && rec.tables.length > 0) || Number(rec.extra) > 0;
}
