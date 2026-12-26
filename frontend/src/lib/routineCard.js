// The words and the tick rules of a routine run's approval card (RoutineApprovalCard). Pure: the
// card is what jarvis.agents.api_routines.get_approval_card returns, every value in it comes from
// an agent and is shown as text only.
import { dayjsLocal } from "frappe-ui";

export const COLS = { tick: "6%", change: "58.1%", why: "35.9%" };
// A value longer than this, or with a line break, sits in the grey box.
export const LONG_VALUE = 72;

export const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// "change" or "email": what the card counts.
export const nounOf = (card) => (card?.noun === "email" ? "email" : "change");
export const counted = (card, n) => plural(n, nounOf(card), nounOf(card) + "s");

export const isLong = (value) => {
	const s = String(value ?? "");
	return s.length > LONG_VALUE || s.includes("\n");
};

export const hasWhy = (card) => (card?.changes || []).some((c) => (c.why || "").trim());

// "3 changes in GitHub" or "3 changes"
export function titleOf(card) {
	const n = card.total || (card.changes || []).length;
	const base = counted(card, n);
	return card.app ? `${base} in ${card.app}` : base;
}

// Header once it was answered: "3 changes made" / "2 of 3 changes made"
export function resultTitle(card) {
	const n = card.total || (card.changes || []).length;
	const made = card.done ?? (card.changes || []).filter((c) => c.state === "made").length;
	const of = card.approved ?? n;
	if (of < n || made < of) return `${made} of ${counted(card, n)} made`;
	return `${counted(card, n)} made`;
}

export const failedCount = (card) =>
	(card.changes || []).filter((c) => c.state === "failed").length;

// Tick or untick one change. Unticking it also unticks every change that needs it (and theirs);
// ticking it ticks what it needs (and what those need). Returns a new Set.
export function toggled(changes, ticked, index, on) {
	const next = new Set(ticked);
	const byIndex = new Map(changes.map((c) => [c.index, c]));
	if (on) {
		const stack = [index];
		while (stack.length) {
			const i = stack.pop();
			if (next.has(i) && i !== index) continue;
			next.add(i);
			for (const n of byIndex.get(i)?.needs || []) if (!next.has(n)) stack.push(n);
		}
		return next;
	}
	next.delete(index);
	let moved = true;
	while (moved) {
		moved = false;
		for (const c of changes) {
			if (next.has(c.index) && (c.needs || []).some((n) => !next.has(n))) {
				next.delete(c.index);
				moved = true;
			}
		}
	}
	return next;
}

export const leaveOutOf = (changes, ticked) =>
	changes.filter((c) => !ticked.has(c.index)).map((c) => c.index);

export const approveLabel = (card, n) => (n > 0 ? `Approve ${counted(card, n)}` : "Approve");

// "tomorrow at 6:00 AM", "today at 6:00 AM", "on Mon 28 Dec at 6:00 AM"
export function whenWords(value, now = Date.now()) {
	if (!value) return "";
	const d = dayjsLocal(String(value));
	if (!d || typeof d.isValid !== "function" || !d.isValid()) return "";
	const today = dayjsLocal(new Date(now).toISOString()).startOf("day");
	const diff = d.startOf("day").diff(today, "day");
	const time = d.format("h:mm A");
	if (diff === 0) return `today at ${time}`;
	if (diff === 1) return `tomorrow at ${time}`;
	if (diff === -1) return `yesterday at ${time}`;
	return `on ${d.format("ddd D MMM")} at ${time}`;
}

export const endsLabel = (card, now = Date.now()) => {
	const w = whenWords(card.ends_at, now);
	if (!w) return "";
	const past = dayjsLocal(String(card.ends_at)).valueOf() < now;
	return past ? "Ending now" : `Ends ${w}`;
};

// The ERP record a made change links to, or "" (made elsewhere: no link).
export function recordHref(change) {
	if (!change.doctype || !change.name) return "";
	const slug = String(change.doctype).trim().toLowerCase().replace(/\s+/g, "-");
	return `/app/${encodeURIComponent(slug)}/${encodeURIComponent(change.name)}`;
}

// "/jarvis/c/x" is the browser path; the router is mounted under /jarvis.
export const routerPath = (chat) => String(chat || "").replace(/^\/jarvis(?=\/)/, "");
