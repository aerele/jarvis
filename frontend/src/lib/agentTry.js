// The way a draft agent goes live, as the side panel's "Get it ready" card and the chat's Try
// read it: Practice (only for an agent with routines), Try 3 questions, Go live. Pure helpers.

export const MIN_RIGHT = 3;
// The server keeps a question by its first 300 characters (guided_test.MAX_TEXT).
export const MAX_TEXT = 300;

// One line of plain text, so a typed question matches the stored one (the server collapses spaces
// and cuts a long prompt the same way).
export const normQuestion = (s) =>
	String(s || "")
		.split(/\s+/)
		.filter(Boolean)
		.join(" ")
		.slice(0, MAX_TEXT)
		.trimEnd();

export const testsOf = (agent) => (Array.isArray(agent?.tests) ? agent.tests : []);

// The person is trying a draft agent: the owner's draft.
export const isTrying = (agent) => !!agent && !!agent.draft && !!agent.is_owner;

export const practiceWanted = (agent) => !!agent?.needs_practice;
export const practicePending = (agent) => practiceWanted(agent) && !agent?.practice_passed;

export function counts(agent) {
	const tests = testsOf(agent);
	return {
		right: tests.filter((t) => t.verdict === "right").length,
		wrong: tests.filter((t) => t.verdict === "wrong").length,
		total: tests.length,
	};
}

// Go live is offered only when the server would take it: practice passed (when it applies),
// 3 answers right and none wrong.
export function canGoLive(agent) {
	const { right, wrong } = counts(agent);
	return isTrying(agent) && !practicePending(agent) && right >= MIN_RIGHT && wrong === 0;
}

// The checklist rows: {key, n, title, sub, state: "done" | "now" | "later"}.
export function steps(agent) {
	const { right, wrong } = counts(agent);
	const out = [];
	const hasPractice = practiceWanted(agent);
	if (hasPractice) {
		const n = agent.routines_right || 0; // ON routines marked right, not every routine
		out.push({
			key: "practice",
			title: "Practice",
			state: practicePending(agent) ? "now" : "done",
			sub: practicePending(agent)
				? "Not run yet"
				: n
				? `${n} ${n === 1 ? "routine" : "routines"} right`
				: "Done",
		});
	}
	const tryDone = right >= MIN_RIGHT && wrong === 0;
	const tryNow = !practicePending(agent);
	out.push({
		key: "try",
		title: `Try ${MIN_RIGHT} questions`,
		state: tryDone ? "done" : tryNow ? "now" : "later",
		sub: tryNow ? `${Math.min(right, MIN_RIGHT)} of ${MIN_RIGHT} right` : "",
	});
	const ready = canGoLive(agent);
	out.push({
		key: "live",
		title: "Go live",
		state: ready ? "now" : "later",
		sub: ready
			? agent.routines_count
				? "Its routines start running"
				: "Ready to go live"
			: hasPractice
			? "After the steps above"
			: "After the step above",
	});
	return out.map((s, i) => ({ ...s, n: i + 1 }));
}

// The test row an answer belongs to: the question the person asked just before it.
export const testFor = (agent, question) => {
	const q = normQuestion(question);
	const tests = testsOf(agent);
	const i = tests.findIndex((t) => normQuestion(t.question) === q);
	return i < 0 ? null : { index: i, test: tests[i] };
};

// The test questions not asked yet in this chat: no mark, and no user message with that text.
export function chipQuestions(agent, messages) {
	if (!isTrying(agent) || practicePending(agent)) return [];
	const asked = new Set(
		(messages || []).filter((m) => m.role === "user").map((m) => normQuestion(m.content))
	);
	return testsOf(agent)
		.filter((t) => !t.verdict && !asked.has(normQuestion(t.question)))
		.map((t) => t.question)
		.slice(0, MIN_RIGHT); // the card says "Try 3 questions": never show more chips than that
}
