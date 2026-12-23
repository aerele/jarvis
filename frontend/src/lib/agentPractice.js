// What the practice page needs to know about an agent and its report. Read defensively: the
// server may not send a field yet.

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
export const chatOnly = (report) =>
	!!report && report.status === "done" && routinesOn(report).length === 0;

// The banner sentence.
export function bannerText(report) {
	const status = report?.status || "none";
	if (chatOnly(report)) return "No routine is on, so there is nothing to practise.";
	if (report?.chat_open) return "The practice passed.";
	if (status === "running")
		return "Practising on your records. This usually takes under a minute.";
	if (status === "error") return "The practice run stopped. Fix it and run again.";
	if (status !== "done") return "Run a practice first.";
	const on = routinesOn(report);
	const right = on.filter((r) => r.verdict === "right").length;
	if (right === on.length) return "Every routine is right.";
	const many = on.length - right > 1;
	return `${right} of ${on.length} routines right. Fix the other${many ? "s" : ""}, or turn ${
		many ? "them" : "it"
	} off, to finish.`;
}

// After "add to": the line that says what is left to do. A draft practises after it goes live.
export const addedLine = (agentName, n, draft) => {
	const them = n === 1 ? "it" : "them";
	const todo = draft
		? `After it goes live, run practice to switch ${them} on.`
		: `Run practice to switch ${them} on.`;
	return `${agentName} has ${n} new ${n === 1 ? "routine" : "routines"}. ${todo}`;
};
