// What the practice page needs to know about an agent and its report. Read defensively: the
// server may not send a field yet.

import { reactive } from "vue";

// The agent the person has just made: its practice page puts the focus on Run practice.
export const fresh = reactive({ name: "" });

// A draft agent that must practise before its chat opens.
export const needsPractice = (agent) =>
	!!agent && !!agent.draft && !!agent.needs_practice && !agent.practice_passed;

// The server's refusal of a chat for an agent that has not practised.
export const PRACTICE_CODE = "practice_needed";
// The start-chat path sends the exception class (PracticeNeededError); the send path a reason code.
const PRACTICE_EXC = "PracticeNeededError";
export const isPracticeRefusal = (e) =>
	!!e && [e.exc_type, e.code, e.reason].some((v) => v === PRACTICE_CODE || v === PRACTICE_EXC);

const asList = (x) => (Array.isArray(x) ? x : x ? [x] : []);

// One line of "reads as" or "will not": a plain string or {title, sub}.
export function lines(x) {
	return asList(x).map((l) =>
		typeof l === "string"
			? { title: l, sub: "" }
			: { title: l.title || l.label || "", sub: l.sub || "" }
	);
}

export const routinesOn = (report) =>
	(report?.routines || []).filter((r) => r.enabled === undefined || !!r.enabled);

// A chat-only helper: the practice is done and no routine is on, so there is nothing to mark.
// The chat opens (the server's chat_open says the same).
export const chatOnly = (report) =>
	!!report && report.status === "done" && routinesOn(report).length === 0;

// The banner sentence.
export function bannerText(report) {
	const status = report?.status || "none";
	if (chatOnly(report))
		return "No routine is on, so there is nothing to practise. The chat is open.";
	if (report?.chat_open) return "The practice passed. Now try it.";
	if (status === "running")
		return "Practising on your records. This usually takes under a minute.";
	if (status === "error") return "The practice run stopped. Fix it and run again.";
	if (status !== "done") return "Run a practice first. The chat opens when it passes.";
	const on = routinesOn(report);
	const right = on.filter((r) => r.verdict === "right").length;
	if (right === on.length) return "Every routine is right.";
	const many = on.length - right > 1;
	return `${right} of ${on.length} routines right. Fix the other${many ? "s" : ""}, or turn ${
		many ? "them" : "it"
	} off, to open the chat.`;
}

export function composerText(report) {
	if (chatOnly(report) || report?.chat_open) return "The chat is open.";
	return report?.status === "done"
		? "The chat opens when every routine still on is marked right."
		: "The chat opens after the practice run passes.";
}

// After "add to": the line that says what is left to do (also the practice card of the routines).
export const addedLine = (agentName, n) =>
	`${agentName} has ${n} new ${n === 1 ? "routine" : "routines"}. Run practice to switch ${
		n === 1 ? "it" : "them"
	} on.`;
