// The reply a turn is writing, from the moment it is sent to the moment it is done,
// as ONE row: one key, one label that only moves forward, no row swapped under it.
// Pure helpers for ChatView; the specs pin each rule.

import { SESSION_PREP } from "@/lib/liveTurn";

/** The row that stands in for the reply until the server's own row exists. */
export const INFLIGHT_ROW = "__inflight__";

/**
 * The rows without the live turn's blank row (a reply that is only its loader so far). The thread
 * drops it while a card's Confirm / Discard is still being answered, so the loader never shows
 * above the card's done state. The row parked for background recovery (`keepName`) stays: its
 * own copy renders inside it.
 */
export function withoutBlankLiveRows(rows, keepName = "") {
	return (rows || []).filter(
		(m) =>
			m.name === keepName ||
			!(
				m.role === "assistant" &&
				m.streaming &&
				!(m.content || "").trim() &&
				!m.error &&
				!(m.canvas && m.canvas.length)
			)
	);
}

/**
 * The v-for key of a thread row. The placeholder and the real row of one turn share
 * a key (rowKeys remembers it per message), so the hand-off at run:start patches the
 * same component instead of unmounting one and mounting another.
 */
export function rowKey(m, rowKeys, inflightKey) {
	if (!m) return "";
	if (m.name === INFLIGHT_ROW) return inflightKey;
	return (rowKeys && rowKeys[m.name]) || m.name;
}

/**
 * Whether the turn is the one that sets up the chat's agent session: the server said
 * so (`waking`), or no other reply exists in the chat yet. A later turn of the same
 * chat is never one, so "Preparing your session" cannot show on it.
 * @param {{waking?: boolean, messages?: Array, ownName?: string|null}} a
 */
export function isSessionTurn({ waking = false, messages = [], ownName = null } = {}) {
	if (waking) return true;
	return !messages.some((x) => x && x.role === "assistant" && x.name !== ownName);
}

/**
 * Hand the live row's own object back after a mid-turn reload (tab focus, a silent
 * run's resync). The reload carries the row as the server last saved it, which lags the
 * stream: swapping it in made the text jump back and the box flick. The row on screen
 * keeps its object and its text (the socket is fresher than the save) and takes the
 * server's other fields. A row the server has settled is taken as the server has it.
 * Returns the rows to show.
 */
export function keepLiveRow(held, rows, liveId) {
	if (!liveId || !Array.isArray(rows)) return rows;
	const mine = (held || []).find((m) => m && m.name === liveId && m.streaming);
	if (!mine) return rows;
	return rows.map((r) => {
		if (!r || r.name !== liveId || !r.streaming) return r;
		const keep = { content: mine.content, streaming: true };
		for (const k of Object.keys(r)) if (!(k in keep)) mine[k] = r[k];
		return mine;
	});
}

/**
 * The heading rule for one turn: Preparing your session (first turn only) -> Thinking ->
 * a step. The label moves forward and never back, so nothing flips between "Thinking" and
 * a step heading or "Preparing" when a reload or a late event re-evaluates the box.
 * `build(allowPrep)` builds the live view; `idle` is the Thinking text.
 */
export function createHeadingLatch() {
	const turns = new Map(); // turn key -> { stage, step }
	function stageOf(view, idle) {
		const row = (view.rows || []).find((r) => r.state === "current") || {};
		if (row.text === SESSION_PREP.text) return 1;
		if (row.text === idle) return 2;
		return 3;
	}
	return {
		apply(turnKey, build, { idle, overridden = false }) {
			let st = turns.get(turnKey);
			if (!st) turns.set(turnKey, (st = { stage: 0, step: null }));
			let view = build(true);
			if (overridden) return view;
			let stage = stageOf(view, idle);
			if (stage < st.stage) {
				if (st.stage === 3 && st.step) return st.step;
				view = build(false); // Thinking again is fine, Preparing is not
				stage = stageOf(view, idle);
				if (stage < st.stage) return view;
			}
			st.stage = Math.max(st.stage, stage);
			if (stage === 3) st.step = view;
			return view;
		},
		forget(turnKey) {
			turns.delete(turnKey);
		},
		clear() {
			turns.clear();
		},
	};
}

/** The words the loader row turns through before a step shows (C-20). */
export const IDLE_WORDS = ["Thinking", "Mulling it over", "Checking that"];
/** Seconds each idle word stays. */
export const IDLE_WORD_SECONDS = 3;

/** The idle word for a second count on the turn's clock. */
export function idleWordAt(tick) {
	const at = Math.floor(Math.max(0, Number(tick) || 0) / IDLE_WORD_SECONDS);
	return IDLE_WORDS[at % IDLE_WORDS.length];
}

const trimEllipsis = (s) =>
	String(s || "")
		.replace(/[….]+$/, "")
		.trim();

/**
 * The one word of the loader row. A state that owns the step (preparing the session,
 * recovering, compacting) or a running tool says its friendly label; narration, the idle
 * "Thinking", the gaps between steps and a turn waiting in the queue (the position is
 * never shown) turn through IDLE_WORDS. `view` is the live view
 * the heading latch built, so "Preparing your session" keeps its first-turn-only rule.
 * @param {{view?: object, toolPhrase?: string, overrideText?: string, tick?: number}} a
 */
export function loaderWord({ view = null, toolPhrase = "", overrideText = "", tick = 0 } = {}) {
	const rows = (view && view.rows) || [];
	const cur = rows.find((r) => r.state === "current");
	const text = cur ? cur.text : "";
	if (!text && overrideText) return trimEllipsis(overrideText);
	const owned = [overrideText, toolPhrase, SESSION_PREP.text].filter(Boolean);
	if (text && owned.includes(text)) return trimEllipsis(text);
	return idleWordAt(tick);
}

/**
 * Whether a reply row is still working: the placeholder, or a streaming row that has
 * neither failed nor been stopped. While it is, no streamed text is painted.
 */
export function isWorkingRow(m) {
	if (!m) return false;
	if (m.name === INFLIGHT_ROW) return !!m.streaming;
	return !!m.streaming && !m.error && !m.stopped;
}
