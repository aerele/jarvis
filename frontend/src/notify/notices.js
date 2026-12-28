// The bell's state (#3226): one list per tab, re-read from the server on every
// notice event, so a missed or doubled event can never leave it wrong. The global
// notifier feeds it; NoticeBell.vue renders it. With the site switch off nothing
// here ever asks the server.
import { ref } from "vue";
import { listNotices, markNoticesRead } from "@/api/notices";

export const noticesOn = () => !!window.approval_notices_enabled;

const rows = ref([]);
const unread = ref(0);
const state = ref("loading"); // loading | ready | failed: how the last read ended
const reading = ref(false);

export function useNotices() {
	return { rows, unread, state, reading };
}

let inflight = null;
let again = false;
export function loadNotices() {
	if (!noticesOn()) return Promise.resolve();
	if (inflight) {
		// the running read may predate what just changed
		again = true;
		return inflight;
	}
	reading.value = true;
	inflight = (async () => {
		do {
			again = false;
			try {
				const res = (await listNotices()) || {};
				if (again) continue;
				rows.value = Array.isArray(res.rows) ? res.rows : [];
				unread.value = Number(res.unread) || 0;
				state.value = "ready";
			} catch (e) {
				// the last known list stays, and the bell says it may be out of date
				state.value = "failed";
			}
		} while (again);
		inflight = null;
		reading.value = false;
	})();
	return inflight;
}

export function onNoticeEvent(p) {
	if (p.kind === "notice:closed") {
		// gone at once: opening it would lead to an item someone already answered
		const row = rows.value.find((r) => r.name === p.notice);
		rows.value = rows.value.filter((r) => r !== row);
		if (row && !row.read) unread.value = Math.max(0, unread.value - 1);
	}
	return loadNotices();
}

// One notice, or all of them without a name.
export async function readNotices(name) {
	const hit = rows.value.filter((r) => !r.read && (!name || r.name === name));
	if (name && !hit.length) return;
	rows.value = rows.value.map((r) => (hit.includes(r) ? { ...r, read: true } : r));
	unread.value = name ? Math.max(0, unread.value - 1) : 0;
	try {
		await markNoticesRead(name);
	} catch (e) {
		// the re-read below puts back what was not saved
	}
	await loadNotices();
}

// A server link ("/jarvis/…", or a desk form for someone without Jarvis access).
export function noticePath(link) {
	const s = String(link || "");
	return s.startsWith("/jarvis/") ? s.slice("/jarvis".length) : "";
}
// Any other link is not followed: the Approval Board opens, so the click is not lost.
export function openNoticeLink(router, link) {
	if (String(link || "").startsWith("/app/")) window.location.assign(link);
	else router.push(noticePath(link) || "/approvals");
}
