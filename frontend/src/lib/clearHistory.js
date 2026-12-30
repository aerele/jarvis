// Settings -> "Delete my chats". The server can keep a chat for a live
// reply or a linked physical count plan. It answers { ok, deleted,
// skipped, kept: [names], retained_count_plan_names?: [names], failed,
// failed_names: [names], failed_not_tried?: count }. What the user is told, and
// whether the chat they have open stays open, is decided here so it can be tested
// without mounting ChatView.
// An older server answers without these: that reads as "nothing was kept, nothing
// failed", which is what it did.

export const CLEAR_HISTORY_CONFIRM =
	"Your chats and all their messages will be permanently deleted, including chats that Jarvis started for you. People you shared them with lose access. Chats that belong to other people are not affected. Chats with a reply in progress, an active physical count plan, or recorded counts are kept. Macros, skills and settings stay. This can't be undone.";

function deletedChatsLine(deleted) {
	if (!Number.isFinite(deleted) || deleted < 0) return "";
	if (deleted === 0) return "No chats were deleted. ";
	return deleted === 1 ? "Deleted 1 chat. " : `Deleted ${deleted} chats. `;
}

// What went, what stayed, and what to do about what stayed. `deleted` is left out
// of the line when the server did not say.
export function keptChatsNotice(kept, deleted) {
	if (!(kept > 0)) return "";
	const stayed =
		kept === 1
			? "1 chat was kept because a reply is still in progress. Delete my chats again once the reply finishes."
			: `${kept} chats were kept because their replies are still in progress. Delete my chats again once the replies finish.`;
	return deletedChatsLine(deleted) + stayed;
}

export function retainedCountPlanNotice(retained) {
	if (!(retained > 0)) return "";
	return retained === 1
		? "1 chat belongs to Physical count plans, so clearing history kept it. Open Physical count plans to view it."
		: `${retained} chats belong to Physical count plans, so clearing history kept them. Open Physical count plans to view them.`;
}

// A chat the server could not delete (an error, not a reply in progress): waiting
// does not help, trying again may.
// `notTried` is how many of them the server never tried, after several failures in a row.
export function failedChatsNotice(failed, notTried) {
	if (!(failed > 0)) return "";
	if (notTried > 0)
		return "Deleting chats stopped early. Several deletes failed in a row, so the rest were skipped. Select Delete my chats again.";
	return failed === 1
		? "1 chat was not deleted and no reason was sent. Select Delete my chats again. If it fails again, report the problem."
		: `${failed} chats were not deleted and no reason was sent. Select Delete my chats again. If it fails again, report the problem.`;
}

// The server deletes chat by chat, so a request that failed may have deleted some.
export function clearHistoryFailedNotice(detail) {
	const what = String(detail || "").trim() || "Could not delete history";
	return `${what.replace(/[.\s]+$/, "")}. Some chats may already have been deleted.`;
}

function countOf(count, names) {
	const n = Number(count);
	return Number.isFinite(n) && n > 0 ? n : names.length;
}

function retainedCountPlanCount(value, keptNames) {
	if (!Array.isArray(value)) return 0;
	const kept = new Set(keptNames);
	return new Set(value.filter((name) => typeof name === "string" && kept.has(name))).size;
}

// -> { notice, failed, openChatKept }: the line to show ("" for none), whether any
// chat could not be deleted, and whether the conversation open in the view
// (`openId`) is still there, kept for a reply or count plan, or left by a
// failure.
export function clearHistoryOutcome(res, openId) {
	const keptNames = Array.isArray(res?.kept) ? res.kept : [];
	const failedNames = Array.isArray(res?.failed_names) ? res.failed_names : [];
	const kept = countOf(res?.skipped, keptNames);
	const retained = retainedCountPlanCount(res?.retained_count_plan_names, keptNames);
	const replyKept = Math.max(0, kept - retained);
	const failed = countOf(res?.failed, failedNames);
	const deleted = res?.deleted == null ? NaN : Number(res.deleted);
	const replyKeptLine = keptChatsNotice(replyKept, deleted);
	const retainedLine = retainedCountPlanNotice(retained);
	const keptLine = replyKeptLine
		? retainedLine
			? `${replyKeptLine} ${retainedLine}`
			: replyKeptLine
		: retainedLine && deletedChatsLine(deleted) + retainedLine;
	const failedLine = failedChatsNotice(failed, Number(res?.failed_not_tried));
	return {
		notice:
			keptLine && failedLine
				? `${keptLine} ${failedLine}`
				: keptLine || (failedLine && deletedChatsLine(deleted) + failedLine),
		failed: failed > 0,
		openChatKept:
			Boolean(openId) && (keptNames.includes(openId) || failedNames.includes(openId)),
	};
}
