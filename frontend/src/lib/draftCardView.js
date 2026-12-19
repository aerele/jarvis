// What the shared draft card draws for one stored draft. Pure: no Vue, no DOM, relative
// imports only, so the desktop SPA, the phone PWA and bare `node --test` all run it.
//
// `draftCardView(card, ctx)` never throws; a card it cannot read becomes state S12.
//
// It returns only the CARD states of the State Table: S1 ready, S2 earlier, S3 editing,
// S4 working, S11 sensitive, S12 unreadable, S13 turn running. The others are not card
// states: S5 (fix needed) lives in the edit form, S6 to S10 are receipts drawn elsewhere.
//
// ROUTING: a sensitive card (state S11, `useLegacyCard: true`) is NOT drawn by DraftCard. The
// view carries no content and no buttons for it, because the existing PendingCard shows more
// (line diffs, from/to tables, consequence, warning) and a sensitive change must never be
// confirmed with less detail. Hosts check `view.state === "S11"` (or `isSensitiveCard(card)`)
// and mount their PendingCard, whose buttons read Confirm change / Cancel. `isDraftCard(card)` is
// true only for a readable, non-sensitive draft.
//
// ctx = { earlier, busy: "create"|"cancel"|"busy"|""|null, editing, streaming, surface: "desktop"|"phone",
//         position, count, stackHint, readOnly }
// `readOnly: true` draws Review disabled in the ready states (S1, S2), so the layout
// does not move when a host that cannot open it yet starts to. Every other button and state
// is unchanged by it. No host passes it now that the desktop and the phone both open the Review
// panel; it stays for a host that cannot yet.
// `position` (1-based place in the pending stack), `count` (cards in the stack) and `stackHint`
// (the hint for the whole stack) tell a card that shares the screen with others where it is.
// Without them, or with a stack of one, the card is alone and says what it always said.
// Precedence when several flags are true:
//   unreadable > sensitive > busy > streaming > editing > earlier > ready
import { typedApprovalHint } from "./typedCardReply.js";
import { cardWarningOf } from "./actionSummary.js";
import { currencyOf, money } from "./draftFormat.js";

export const UNREADABLE_TEXT = "Couldn't show this draft. Ask Jarvis to send it again.";

// A table on the card shows this many rows, then "Show all N items" (which opens the Review panel).
// The same on the desktop and the phone: one card, one rule.
export const MAX_ROWS_DESKTOP = 5;
export const MAX_ROWS_PHONE = 5;
// The card shows at most this many key fields; Review shows all of them.
export const MAX_CARD_FIELDS = 6;

const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);
// Objects and arrays never print as "[object Object]"; "null" and "undefined" count as empty.
const text = (v) => {
	if (v === null || v === undefined || typeof v === "object") return "";
	const t = String(v).trim();
	return t === "null" || t === "undefined" ? "" : t;
};
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// A raw tool name (`create_doc`, `jarvis__update_doc`, any snake_case word) is never a title. The SAME
// pattern as jarvis/public/js/shared/draft_pending.mjs (the dashboard pane and the Desk widget name a
// draft with it); draftPending.drift.spec.js compares the two over one table of titles.
const TOOL_NAME = /\b(?:create|update)_doc\b|^[A-Za-z0-9]+(?:_+[A-Za-z0-9]+)+$/i;

function isReadable(card) {
	if (!isObject(card) || !isObject(card.draft)) return false;
	const d = card.draft;
	return (d.verb === "create" || d.verb === "update") && isObject(d.values);
}

// True only for a readable, non-sensitive draft (the S1 family).
export function isDraftCard(card) {
	return isReadable(card) && !card.risk;
}

// True for any object card with `risk`: the host draws its legacy PendingCard.
export function isSensitiveCard(card) {
	return isObject(card) && !!card.risk;
}

function pressed(id, label, opts = {}) {
	return { id, label, primary: false, disabled: false, loading: false, ...opts };
}

// The buttons of a ready card, in tab order: the one primary first. One name per action:
// Create (an update: Save changes), Review (one panel that shows the draft and edits it) and
// Cancel (throws the draft away).
function readyButtons(verb, ctx = {}) {
	const readOnly = ctx.readOnly === true;
	return [
		pressed(
			verb === "update" ? "save" : "create",
			verb === "update" ? "Save changes" : "Create",
			{
				primary: true,
			}
		),
		pressed("review", "Review", { disabled: readOnly }),
		pressed("cancel", "Cancel"),
	];
}

// S3 leaves Cancel live (it closes the editor); S4 and S13 disable everything.
function lockedButtons(buttons, ctx, state) {
	return buttons.map((b) => ({
		...b,
		disabled: state === "S3" ? b.id !== "cancel" : true,
		loading: isPressed(b, ctx),
	}));
}

// The pressed button spins: Cancel for busy "cancel", the primary for busy "create". Any other
// truthy busy ("busy": in flight, button unknown) locks every button and spins none.
function isPressed(b, ctx) {
	if (ctx.busy === "cancel") return b.id === "cancel";
	return ctx.busy === "create" && b.primary;
}

// A column is dropped only when every cell is empty. "No", "0" and false are real values the
// agent drafted and the person must see before pressing Create. If every column would go, the
// first one stays so the rows can still be told apart.
function usefulColumns(columns, rows) {
	const keep = [];
	columns.forEach((_, i) => {
		if (!rows.every((r) => text(r[i]) === "")) keep.push(i);
	});
	return keep.length || !columns.length ? keep : [0];
}

const NUMERIC_TYPES = new Set(["Int", "Float", "Currency", "Percent"]);

function tableView(t, surface, currency = "") {
	const rows = (Array.isArray(t.rows) ? t.rows : []).map((r) =>
		Array.isArray(r && r.cells) ? r.cells : []
	);
	// A row wider than the header keeps its extra cells under an empty header.
	const width = Math.max(
		Array.isArray(t.columns) ? t.columns.length : 0,
		...rows.map((r) => r.length)
	);
	const columns = Array.from({ length: width }, (_, i) => text((t.columns || [])[i]));
	const keep = usefulColumns(columns, rows);
	const max = surface === "phone" ? MAX_ROWS_PHONE : MAX_ROWS_DESKTOP;
	const shown = rows.slice(0, max);
	const count = Math.max(Number.isInteger(t.count) && t.count >= 0 ? t.count : 0, shown.length);
	// The server names each column's field type with a draft's table: numbers line up on the right
	// and money is written as money.
	const types = keep.map((i) => text((Array.isArray(t.fieldtypes) ? t.fieldtypes : [])[i]));
	return {
		label: text(t.label),
		columns: keep.map((i) => columns[i]),
		numeric: types.map((x) => NUMERIC_TYPES.has(x)),
		rows: shown.map((r) =>
			keep.map((i, k) =>
				types[k] === "Currency" ? money(text(r[i]), currency) : text(r[i])
			)
		),
		count,
		more: Math.max(0, count - shown.length),
		// "Show all 10 items": the footer row of a table that has more rows than the card draws.
		showAll: count > shown.length ? `Show all ${count} items` : "",
		moreColumns:
			Number.isInteger(t.extra_columns) && t.extra_columns > 0 ? t.extra_columns : 0,
	};
}

const MONTHS = [
	"Jan",
	"Feb",
	"Mar",
	"Apr",
	"May",
	"Jun",
	"Jul",
	"Aug",
	"Sep",
	"Oct",
	"Nov",
	"Dec",
];
// "2026-12-16" or "2026-12-16 15:45:00" -> "16 Dec 2026" (a time keeps its hour and minute). Anything else
// comes back as it is, so a value the card cannot read is shown, never hidden.
export function plainDate(value) {
	const m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/.exec(text(value));
	if (!m || +m[2] < 1 || +m[2] > 12) return text(value);
	const day = `${+m[3]} ${MONTHS[+m[2] - 1]} ${m[1]}`;
	return m[4] === undefined ? day : `${day}, ${m[4]}:${m[5]}`;
}
// The record's address in Desk, as the chat's record links build it (lib/docLinkify).
export const deskHref = (doctype, name) =>
	`/app/${encodeURIComponent(
		text(doctype).toLowerCase().replace(/ /g, "-")
	)}/${encodeURIComponent(name)}`;

// The currency a card writes its money in: the record's own (`draft.currency`), else one the record
// itself holds, so the card keeps its symbol when it carries no default currency. A field that
// names its own currency still wins (currencyOf).
const HELD_CURRENCY = ["currency", "paid_to_account_currency", "paid_from_account_currency"];
function cardCurrency(draft) {
	const own = text(draft.currency);
	if (own) return own;
	const v = isObject(draft.values) ? draft.values : {};
	const k = HELD_CURRENCY.find((x) => /^[A-Z]{3}$/.test(text(v[x])));
	return k ? text(v[k]) : "";
}
// The currency one summary amount is written in: the amount field's own, else the card's.
function amountCurrency(card, draft, key) {
	const row = (Array.isArray(card.rows) ? card.rows : []).find(
		(r) => r && text(r.fieldname) === key
	);
	return currencyOf(row, isObject(draft.values) ? draft.values : {}, cardCurrency(draft));
}

// One key field. A row that names its field type (`fieldtype`, `options`, `fieldname`: the server
// sends them with a draft's rows) is drawn as the field is: a Date as "16 Dec 2026", a Currency as
// "₹ 76,000.00", a Link or Dynamic Link as a record link. Every other row is the server's text.
function fieldView(r, values, currency, refs) {
	const label = text(r && r.label);
	const value = text(r && r.value);
	const type = text(r && r.fieldtype);
	const v = isObject(values) ? values : {};
	const raw = text(v[text(r && r.fieldname)]) || value;
	if (type === "Date" || type === "Datetime")
		return { label, value: plainDate(raw), href: "", type };
	if (type === "Currency")
		return { label, value: money(raw, currencyOf(r, v, currency)), href: "", type };
	const target = type === "Dynamic Link" ? text(v[text(r.options)]) : text(r && r.options);
	if ((type === "Link" || type === "Dynamic Link") && target && raw)
		return { label, value: raw, href: deskHref(target, raw), type };
	// A reference number that is the name of a document the draft pays or settles is that record.
	if (raw && refs[raw]) return { label, value: raw, href: deskHref(refs[raw], raw), type };
	return { label, value, href: "", type };
}

// name -> DocType of the documents a draft's reference rows point at (a Payment Entry's references).
function referencesOf(values) {
	const out = {};
	for (const rows of Object.values(isObject(values) ? values : {})) {
		if (!Array.isArray(rows)) continue;
		for (const row of rows)
			if (isObject(row) && text(row.reference_doctype) && text(row.reference_name))
				out[text(row.reference_name)] = text(row.reference_doctype);
	}
	return out;
}

const draftOf = (card) => (isObject(card.draft) ? card.draft : {});

function rowsView(card) {
	const draft = draftOf(card);
	const refs = referencesOf(draft.values);
	const all = (Array.isArray(card.rows) ? card.rows : [])
		.filter(
			(r) => text(r && r.value) !== "" && text(r.value) !== "-" && text(r && r.label) !== ""
		)
		.map((r) => fieldView(r, draft.values, cardCurrency(draft), refs));
	const shown = all.slice(0, MAX_CARD_FIELDS);
	// The date is a key field: if it is past the cut, it takes the last place.
	const date = all.findIndex((r) => r.type === "Date");
	if (date >= MAX_CARD_FIELDS) shown[MAX_CARD_FIELDS - 1] = all[date];
	return shown.map(({ type, ...row }) => row);
}

// The grand total of a draft with many rows: the server's own (`card.total`, {label, value}) or the
// card's "Grand Total" / "Total" field. Never added up here: a total ERPNext sets is not the sum of
// the rows a card shows.
const TOTAL_LABELS = /^(grand total|total amount|total)$/i;
function totalView(card) {
	const given = isObject(card.total) ? card.total : null;
	const row =
		given ||
		(Array.isArray(card.rows) ? card.rows : []).find(
			(r) => r && TOTAL_LABELS.test(text(r.label)) && text(r.value) !== ""
		);
	if (!row) return "";
	const draft = draftOf(card);
	return `Total ${fieldView(row, draft.values, cardCurrency(draft), {}).value}`;
}

const STATUS_LABEL = { changed: "Changed", new: "New" };
const VERIFY_NOTE = "This table could not be fully compared. Check its rows before you save.";
const HIDDEN_CHANGE_NOTE = "A value not shown here changes.";
const hiddenChange = (r) => isObject(r) && r.hidden_change === true;
const countOf = (n) => (Number.isInteger(n) && n >= 0 ? n : null);
const asList = (v) => (Array.isArray(v) ? v : []);
const cellsOf = (r) => asList(isObject(r) ? r.cells : null);
const statusOf = (r) => {
	const s = isObject(r) ? r.status : "";
	return s === "changed" || s === "new" ? s : "kept";
};

// "1 row changed, 2 rows added, 1 row will be removed, 3 rows unchanged": non-zero parts only.
// Per part the larger of the server's count and what the lists show, so the sentence never says
// fewer rows than the card lists. `moreRemoved` is the server's removed rows beyond its list.
function changeSummary(rc, rows, removed, moreRemoved, reordered) {
	const given = isObject(rc.counts) ? rc.counts : {};
	const of = (k, derived) => Math.max(countOf(given[k]) || 0, derived);
	const inRows = (s) => rows.filter((r) => statusOf(r) === s).length;
	const n = {
		changed: of("changed", inRows("changed")),
		new: of("new", inRows("new")),
		kept: of("kept", inRows("kept")),
		removed: of("removed", removed.length + moreRemoved),
	};
	const row = (c) => (c === 1 ? "row" : "rows");
	const parts = [
		n.changed && `${n.changed} ${row(n.changed)} changed`,
		n.new && `${n.new} ${row(n.new)} added`,
		n.removed && `${n.removed} ${row(n.removed)} will be removed`,
		n.kept && `${n.kept} ${row(n.kept)} unchanged`,
		reordered && "row order changes",
	].filter(Boolean);
	const sentence = parts.join(", ");
	// Defensive: the row-order part is lowercase in a list, so a lone one is capitalised.
	// Kept in case a server ever sends a reorder with all counts zero.
	return parts.length === 1 && reordered ? "Row order changes" : sentence;
}

// Changed and new rows are always shown (the server sends at most 50); unchanged rows only fill
// what is left of the per-surface cap. The call's order is kept among the shown rows.
function shownRows(rows, max) {
	const room = Math.max(0, max - rows.filter((r) => statusOf(r) !== "kept").length);
	let kept = 0;
	return rows.filter((r) => statusOf(r) !== "kept" || kept++ < room);
}

// What an update does to a child table, row by row. Null when there is nothing to draw, so the
// plain "3 rows -> 3 rows" text stays. A column goes only when it is empty in every row, every
// old value and every removed row. Rows shown are capped per surface, rows and removed apart.
function rowChangesView(rc, surface) {
	if (!isObject(rc)) return null;
	const rows = asList(rc.rows);
	const removed = asList(rc.removed);
	if (!rows.length && !removed.length) return null;
	const was = (r) => (statusOf(r) === "changed" ? asList(r.was) : []);
	const grids = [...rows.map(cellsOf), ...rows.map(was), ...removed.map(cellsOf)];
	const head = asList(rc.columns);
	const width = Math.max(head.length, ...grids.map((g) => g.length));
	const keep = [];
	for (let i = 0; i < width; i++) if (!grids.every((g) => text(g[i]) === "")) keep.push(i);
	if (!keep.length) keep.push(0);
	const max = surface === "phone" ? MAX_ROWS_PHONE : MAX_ROWS_DESKTOP;
	const shown = shownRows(rows, max);
	const shownRemoved = removed.slice(0, max);
	const reordered = rc.reordered === true;
	const unverified = rc.unverified === true;
	const given = isObject(rc.more) ? rc.more : {};
	const hiddenKept = rows.length - shown.length;
	const moreRemoved = removed.length - shownRemoved.length;
	const serverRemoved = countOf(given.removed) || 0;
	const serverRows = countOf(given.rows) || 0;
	return {
		columns: keep.map((i) => text(head[i])),
		summary: changeSummary(rc, rows, removed, serverRemoved, reordered),
		reordered,
		unverified,
		verifyNote: unverified ? VERIFY_NOTE : "",
		keptLabel: unverified ? "Not compared" : "Unchanged",
		rows: shown.map((r) => {
			const cells = keep.map((i) => {
				const now = text(cellsOf(r)[i]);
				const old = statusOf(r) === "changed" && !hiddenChange(r) ? text(was(r)[i]) : "";
				return { text: now, was: old === now ? "" : old };
			});
			// "Changed" always comes with a reason: a hidden value, or a visible old value.
			const unexplained = statusOf(r) === "changed" && !cells.some((c) => c.was !== "");
			return {
				status: statusOf(r),
				statusLabel: STATUS_LABEL[statusOf(r)] || "",
				note: hiddenChange(r) || unexplained ? HIDDEN_CHANGE_NOTE : "",
				cells,
			};
		}),
		removed: shownRemoved.map((r) => ({ cells: keep.map((i) => text(cellsOf(r)[i])) })),
		more: [
			hiddenKept && `and ${plural(hiddenKept, "more unchanged row", "more unchanged rows")}`,
			moreRemoved + serverRemoved &&
				`and ${moreRemoved + serverRemoved} more ${
					moreRemoved + serverRemoved === 1 ? "row" : "rows"
				} will be removed`,
		]
			.filter(Boolean)
			.join(", "),
		notShown: serverRows ? `and ${plural(serverRows, "more row", "more rows")} not shown` : "",
	};
}

// A diff entry may carry `to_table` (rows the draft adds); only those new rows are drawn, under
// the label "New rows". `from_table` and `lines` are not drawn on a normal draft card.
// `row_changes` (an update of a child table) replaces the entry's "3 rows -> 3 rows" text.
function diffView(card, surface) {
	return (Array.isArray(card.diff) ? card.diff : []).filter(isObject).map((d) => {
		const rowChanges = rowChangesView(d.row_changes, surface);
		return {
			label: text(d.label),
			old: rowChanges ? "" : text(d.from),
			new: rowChanges ? "" : text(d.to),
			multiline: d.multiline === true,
			rowChanges,
			// The note under the entry: the row-changes table's own, or the server's flag on
			// the entry itself (a child table it could not compare at all; strict `=== true`).
			verifyNote:
				(rowChanges && rowChanges.verifyNote) ||
				(d.unverified === true ? VERIFY_NOTE : ""),
			table: isObject(d.to_table)
				? tableView({ ...d.to_table, label: "New rows" }, surface)
				: null,
		};
	});
}

function labels(list) {
	return (Array.isArray(list) ? list : []).map(text).filter(Boolean).join(", ");
}

function noteFor(draft) {
	const left = labels(draft.ignored);
	const dropped = labels(draft.dropped);
	const parts = [];
	if (left) parts.push(`Left out: ${left}. These are not fields on this form.`);
	if (dropped) parts.push(`Not saved because you can't edit them: ${dropped}.`);
	return parts.join(" ");
}

function titleFor(draft) {
	const given = text(draft.title);
	if (given && !TOOL_NAME.test(given)) return given;
	const doctype = text(draft.doctype) || "record";
	return draft.verb === "update" ? `${doctype} ${text(draft.name)}`.trim() : `New ${doctype}`;
}

// The one plain line under the title: what pressing Create does. The server's own (`card.summary`)
// wins. A Payment Entry reads "Receive ₹ 76,000.00 from Maruti Hardware into Cash - ATD"; any other
// DocType "Create Sales Invoice for Maruti Hardware · ₹ 4,72,780.00". Never a line about the button.
const PARTY_KEYS = ["party", "customer", "supplier", "employee", "student", "lead", "party_name"];
const TOTAL_KEYS = [
	"grand_total",
	"rounded_total",
	"total_amount",
	"total",
	"paid_amount",
	"amount",
];
const firstOf = (values, keys) => {
	for (const k of keys) if (text(values[k]) !== "") return k;
	return "";
};

function paymentSummary(card, draft, v) {
	const type = text(v.payment_type);
	const key = firstOf(v, ["paid_amount", "received_amount"]);
	const amount = key ? money(text(v[key]), amountCurrency(card, draft, key)) : "";
	const party = text(v.party);
	const parts = { Receive: ["from", "into", "paid_to"], Pay: ["to", "from", "paid_from"] }[type];
	if (!parts || !amount) return "";
	const account = text(v[parts[2]]);
	return [type, amount, party && `${parts[0]} ${party}`, account && `${parts[1]} ${account}`]
		.filter(Boolean)
		.join(" ");
}

function summaryFor(card, draft) {
	const given = text(card.summary);
	if (given) return given;
	const v = isObject(draft.values) ? draft.values : {};
	const doctype = text(draft.doctype);
	if (doctype === "Payment Entry") {
		const line = paymentSummary(card, draft, v);
		if (line) return line;
	}
	const verb = draft.verb === "update" ? "Update" : "Create";
	const what = draft.verb === "update" ? `${doctype} ${text(draft.name)}`.trim() : doctype;
	const party = text(v[firstOf(v, PARTY_KEYS)]);
	const totalKey = firstOf(v, TOTAL_KEYS);
	const total = totalKey ? money(text(v[totalKey]), amountCurrency(card, draft, totalKey)) : "";
	return [`${verb} ${what}${party ? ` for ${party}` : ""}`.trim(), total]
		.filter(Boolean)
		.join(" · ");
}

const EMPTY = {
	state: "S12",
	title: "",
	summary: "",
	badge: "",
	total: "",
	rows: [],
	tables: [],
	diff: [],
	ignoredNote: "",
	warning: "",
	buttons: [],
	hint: "",
	footer: "",
	tag: "",
	custom: false,
	number: "",
	message: "",
	useLegacyCard: false,
};

// Cancel is the only way out of an unreadable card: it stays live unless a request is in flight.
function unreadable(ctx = {}) {
	return {
		...EMPTY,
		buttons: [
			pressed("cancel", "Cancel", { disabled: !!ctx.busy, loading: ctx.busy === "cancel" }),
		],
		message: UNREADABLE_TEXT,
	};
}

// No content, no buttons: see ROUTING above.
function sensitive() {
	return { ...EMPTY, state: "S11", useLegacyCard: true };
}

// Where this card sits in a stack of two or more, or null when it is alone (or ctx does not say).
function stackOf(ctx) {
	const { position, count } = ctx;
	const ok = Number.isInteger(position) && Number.isInteger(count);
	return ok && count > 1 && position >= 1 && position <= count ? { position, count } : null;
}

// The typed-approval hint of a ready card. Alone: the card's own. In a stack a bare phrase
// ("go ahead") would approve other cards too, so a card says only the number that selects it
// ("confirm 2"); the stack-wide hint is drawn once, on the LAST card, whatever kind it is, so a
// last card that is Earlier (S2) draws it too: it names that card's number among the others (an
// Earlier card is in a stack that is not all recent, and its hint is then "confirm 1 and N").
// A last card in a state with no hint line (S3, S4, S12, S13) draws none: the host puts the
// stack hint under the stack then (toolDraftHost orphanStackHint).
function hintOf(ctx, state) {
	const stack = stackOf(ctx);
	if (!stack) return typedApprovalHint([{ recent: state === "S1" }]);
	const own = `or type "confirm ${stack.position}"`;
	if (stack.position < stack.count) return own;
	return text(ctx.stackHint) || own;
}

function stateOf(ctx) {
	if (ctx.busy) return "S4";
	if (ctx.streaming) return "S13";
	if (ctx.editing) return "S3";
	if (ctx.earlier) return "S2";
	return "S1";
}

function build(card, ctx) {
	if (isSensitiveCard(card)) return sensitive();
	if (!isReadable(card)) return unreadable(ctx);
	const draft = card.draft;
	const state = stateOf(ctx);
	const tables = (Array.isArray(card.tables) ? card.tables : [])
		.filter(isObject)
		.map((t) => tableView(t, ctx.surface, cardCurrency(draft)));
	const ready = state === "S1" || state === "S2";
	return {
		...EMPTY,
		state,
		title: titleFor(draft),
		summary: summaryFor(card, draft),
		badge: "Draft",
		total: tables.some((t) => t.showAll) ? totalView(card) : "",
		rows: rowsView(card),
		tables,
		diff: draft.verb === "update" ? diffView(card, ctx.surface) : [],
		warning: cardWarningOf(card),
		ignoredNote: noteFor(draft),
		buttons: ready
			? readyButtons(draft.verb, ctx)
			: lockedButtons(readyButtons(draft.verb, ctx), ctx, state),
		hint: ready ? hintOf(ctx, state) : "",
		footer:
			state === "S3"
				? "Editing in the panel"
				: state === "S13"
				? "Jarvis is replying. Wait for the reply."
				: "",
		tag: state === "S2" ? "Earlier" : "",
		custom: draft.is_custom === true,
		number: stackOf(ctx) ? `${ctx.position} of ${ctx.count}` : "",
		message: "",
	};
}

export function draftCardView(card, ctx) {
	try {
		return build(card, isObject(ctx) ? ctx : {});
	} catch {
		return unreadable();
	}
}
