// Saving a draft from the desktop chat (round 2, R2-9): the open draft panel and the
// read-only summary card both go through apply_action. Pure, so the rules are
// pinned without mounting ChatView.
//
// - A model is stamped when it is built with the draft's message (actionFor goes
//   null while a turn runs and moves on with the next reply, so read at save time
//   it could name another draft: the server tells the assistant "the user is fixing
//   it in the panel" once per draft) and the card it came from.
// - Only the open panel is `editable`: after a fixable failure the person fixes it
//   there. The summary card cannot be edited, so it sends `editable: 0` and the
//   server never tells the assistant someone is fixing it (the card then stays, with
//   its error, instead of the person being left with neither card nor panel).
import { draftValues } from "./draftApply.js";
import { draftCardDirty } from "./draftCardValues.js";
import { draftFailureOf } from "./draftFailure.js";
import { parkedNoteOf } from "./draftParked.js";
import { liveDraftRow } from "./liveDraft.js";

export function stampDraftModel(model, { messageKey, card, editable, actionKey }) {
	model.messageKey = messageKey || "";
	model.card = card || null;
	model.editable = !!editable;
	model.actionKey = actionKey || "";
	return model;
}

// What a proposed create/update would write. Two actions with the same key propose the
// same record, so the panel open on one is the panel for the other.
export function draftActionKey(a) {
	return JSON.stringify([
		a.verb || "create",
		a.doctype,
		a.name || "",
		a.fields || [],
		a.tables || [],
	]);
}

// The open panel when it edits the draft `actionKey` names, else null. The summary
// card's Confirm, Preview and Edit act on it, so a value the person changed there is
// never bypassed (Confirm saving the card's copy) or dropped (a rebuild from the
// agent's proposal). An empty key never matches.
export function openPanelFor(panel, actionKey) {
	return panel && actionKey && panel.actionKey === actionKey ? panel : null;
}

// The apply_action payload for `model`. `fallback` ({messageKey, card}) covers a
// model built before the stamp existed. `patternFields`: the "From pattern" fields
// the draft showed and the person kept; the server fills only these, so a field
// they cleared or turned off stays blank.
export function applyActionPayload(
	model,
	{ values, submit, conversation, fallback = {}, patternFields = [] }
) {
	return {
		verb: model.verb,
		doctype: model.doctype,
		name: model.docName || "",
		values,
		submit: submit ? 1 : 0,
		conversation: conversation || "",
		continue: model.cont ? 1 : 0,
		// which card this confirms: a File Box chat parks exactly this one
		message: model.messageKey || fallback.messageKey || "",
		card: model.card || fallback.card || null,
		editable: model.editable ? 1 : 0,
		pattern_fields: Array.isArray(patternFields) ? patternFields : [],
	};
}

// What the screen does with apply_action's answer:
// closed (close the panel, toast `note`; `cardOpen: true`, present only then, means the card is
// still pending, so keep it), keep (keep the panel or card open with
// `error`), parked (a confirmation card now waits, `note`) or saved.
export function draftSaveOutcome(r, agent, opts) {
	const failed = draftFailureOf(r, agent, opts);
	if (failed && failed.closed) {
		return {
			kind: "closed",
			note: failed.note,
			...(failed.cardOpen ? { cardOpen: true } : {}),
		};
	}
	if (failed) return { kind: "keep", error: failed.error };
	const parked = parkedNoteOf(r);
	if (parked) return { kind: "parked", note: parked };
	return { kind: "saved" };
}

// What the panel would save when it opened, so a click outside it can tell whether
// closing would throw the person's work away.
export function markDraftBaseline(model) {
	model.baseline = JSON.stringify(draftValues(model));
	return model;
}

// Whether closing the panel would lose the person's work: a value changed since it
// opened. A model with no baseline (never opened as a panel) is never dirty. The form of a
// server draft card (`tool`) is dirty when a save would send anything: draftCardDirty against
// the snapshot taken when it opened.
export function draftIsDirty(model) {
	if (model && model.tool) return draftCardDirty(model, model.snapshot, model.card);
	if (!model || model.baseline === undefined) return false;
	return JSON.stringify(draftValues(model)) !== model.baseline;
}

// The row that owns the live draft card: the newest unsaved draft, kept until it is
// saved, cancelled or replaced (lib/liveDraft, the one rule the phone and the server
// share). `last` is the last assistant message; it is null while a turn runs or the
// snapshot is not current, and then no card shows. The card is drawn under `last`, but
// every save and cancel names the row returned here. `rows` are the loaded messages as the
// server counts them: every role and every tool row, not only the ones the thread shows.
export function liveDraftMessage(rows, last) {
	return last ? liveDraftRow(rows) : null;
}
