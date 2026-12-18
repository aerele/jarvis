// The chat list's sections and row times, as a phone's messages app shows them.
// Pure (no Vue, no DOM); `now` is injected so node can test any day.
import { parseTs } from "./time.js";

const DAY_MS = 86400000;

// Starred chats first, then by the calendar day of their last activity. Rows keep
// the order they arrive in (list_conversations sorts newest first); empty sections
// are left out.
export function groupConversations(rows, now = Date.now()) {
	const sections = [
		{ key: "starred", label: "Starred", rows: [] },
		{ key: "today", label: "Today", rows: [] },
		{ key: "yesterday", label: "Yesterday", rows: [] },
		{ key: "week", label: "Previous 7 days", rows: [] },
		{ key: "earlier", label: "Earlier", rows: [] },
	];
	const byKey = Object.fromEntries(sections.map((s) => [s.key, s]));
	for (const row of rows || []) {
		const key = row.starred ? "starred" : dayBucket(row.last_active_at, now);
		byKey[key].rows.push(row);
	}
	return sections.filter((s) => s.rows.length);
}

// "2:05 PM" (in the phone's locale) today, "Yesterday", a weekday within the week, then "Dec 3".
export function rowTime(value, now = Date.now()) {
	const then = parseTs(value);
	if (Number.isNaN(then)) return "";
	const days = daysAgo(then, now);
	const date = new Date(then);
	if (days <= 0)
		return date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
	if (days === 1) return "Yesterday";
	if (days < 7) return date.toLocaleDateString(undefined, { weekday: "short" });
	return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function dayBucket(value, now) {
	const then = parseTs(value);
	if (Number.isNaN(then)) return "earlier";
	const days = daysAgo(then, now);
	if (days <= 0) return "today";
	if (days === 1) return "yesterday";
	if (days < 7) return "week";
	return "earlier";
}

// Whole calendar days between two instants, in the phone's own time zone.
function daysAgo(then, now) {
	const start = (t) => {
		const d = new Date(t);
		d.setHours(0, 0, 0, 0);
		return d.getTime();
	};
	return Math.round((start(now) - start(then)) / DAY_MS);
}
