import { reactive } from "vue";
import { turnErrorInfo } from "../../../jarvis/public/js/turn_errors.mjs";

import { agentName } from "@/branding";
import { report as reportError } from "@shared/lib/errorReporter";
import { exportFeedEntry } from "./exportFeed.js";
import { failureLine } from "./failureLine.js";
import { isMacroConversation, macroDoneEntry, noteMacroConversation } from "./macroFeed.js";

// The notification feed, assembled client-side from realtime events — the bench
// has no persistent notification store (the desktop uses live toasts, the native
// app builds the same feed in memory from the same events).
//
// It IS persisted here, and that is a deliberate divergence from the native app:
// a native process survives being backgrounded, so an in-memory feed is fine. A
// web page does not — every reload, every tab-restore, every cold launch of an
// installed PWA starts a fresh JS heap. An in-memory feed would therefore be
// empty exactly when the user goes looking for it ("Jarvis buzzed while I was in
// another app — what did it want?"), which is the only moment the bell matters.
const KEY = "jarvis.notifications";
const CAP = 100;

function read() {
	try {
		const raw = JSON.parse(localStorage.getItem(KEY) || "[]");
		return Array.isArray(raw) ? raw.slice(0, CAP) : [];
	} catch {
		return [];
	}
}

export const feed = reactive({
	items: read(),
	get unread() {
		return this.items.filter((i) => !i.read).length;
	},
});

function persist() {
	try {
		localStorage.setItem(KEY, JSON.stringify(feed.items));
	} catch {
		/* private mode / quota: the feed just won't survive the reload */
	}
}

/** Ids are derived from the run/token, so a replayed event can't double-post. */
function push(item) {
	if (feed.items.some((i) => i.id === item.id)) return;
	feed.items.unshift(item);
	if (feed.items.length > CAP) feed.items.length = CAP;
	persist();
}

export function markRead(id) {
	const row = feed.items.find((i) => i.id === id);
	if (row && !row.read) {
		row.read = true;
		persist();
	}
}

export function markAllRead() {
	feed.items.forEach((i) => (i.read = true));
	persist();
}

// The feed is one person's task history. Signing out must drop it, or the next
// user of this browser inherits it — and its unread badge.
export function resetFeed() {
	feed.items.length = 0;
	try {
		localStorage.removeItem(KEY);
	} catch {
		/* ignore */
	}
}

/** Fold one realtime event into the feed. Same four kinds the native app tracks. */
export function recordEvent(e) {
	const conv = e.conversation_id || e.conversation;
	const at = Date.now();

	if (e.kind === "macro:progress") {
		noteMacroConversation(conv);
		return;
	}
	if (e.kind === "macro:done") {
		noteMacroConversation(conv);
		const entry = macroDoneEntry(e);
		if (entry && e.macro_run)
			push({
				id: `macro:${e.macro_run}`,
				kind: e.status === "failed" ? "task-failed" : "task-finished",
				...entry,
				conversation: conv || "",
				at,
				read: false,
			});
		return;
	}
	const macroStep = isMacroConversation(conv);

	// A stopped run is not a finished task. This feed is durable (localStorage +
	// unread badge), so without the guard the user finds an unread "Task
	// finished" hours after they killed the reply themselves.
	if (e.kind === "run:end" && !e.stopped && conv) {
		if (macroStep) return;
		push({
			id: `end:${e.run_id || e.message_id}`,
			kind: "task-finished",
			title: "Task finished",
			body: `${agentName} finished working on your request.`,
			conversation: conv,
			at,
			read: false,
		});
	} else if (e.kind === "run:error" && conv) {
		// The turn failed - report it (classified) to the admin. A socket event,
		// so the global handlers never see it.
		reportError({
			surface: "pwa_chat",
			error_code: e.code || "run_error",
			error_class: "RunError",
			message: e.error || "The run failed and sent no error text.",
			conversation: conv,
			run_id: e.run_id || "",
		});
		if (macroStep) return; // the run's end says how it went
		// Same classified copy the chat shows, never the raw provider text.
		const info = turnErrorInfo(e.error, e.code, {
			admin: !!globalThis.window?.is_jarvis_admin,
			brand: agentName,
		});
		push({
			id: `err:${e.run_id || e.message_id}`,
			kind: "task-failed",
			title: "Task failed",
			body: failureLine(info),
			conversation: conv,
			at,
			read: false,
		});
	} else if (e.kind === "action:pending" && e.pending_card_safe === true) {
		push({
			id: `dec:${e.token || e.run_id}`,
			kind: "needs-decision",
			title: "Needs your decision",
			body: e.summary || `${agentName} is waiting for your approval.`,
			conversation: conv,
			at,
			read: false,
		});
	} else if (e.kind === "conversation:new" && conv) {
		push({
			id: `new:${conv}`,
			kind: "new-conversation",
			title: e.title || "New conversation",
			body: e.preview || `${agentName} started a conversation for you.`,
			conversation: conv,
			at,
			read: false,
		});
	} else if (e.kind === "export:changed") {
		// A background export reached an outcome; the card in the chat has the details.
		// Bell feed only, no push toast (like the import below).
		const entry = exportFeedEntry(e, at);
		if (entry) push(entry);
	} else if (e.kind === "import:finished" && conv) {
		// Slice B: the completion message already landed in the conversation
		// (this event carries no filename/tally — just the pointer); the feed
		// entry just tells the user something finished while they were away.
		// No push toast here, only the bell feed.
		push({
			id: `imp:${e.message_id || conv}`,
			kind: "import-finished",
			title: "Import finished",
			body: `${agentName} finished processing your import.`,
			conversation: conv,
			at,
			read: false,
		});
	}
}
