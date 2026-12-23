// The way a draft agent goes live, as the side panel's "Get it ready" card and the chat's Try
// read it: Try 3 questions (optional), Go live. Pure helpers.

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

export function counts(agent) {
	const tests = testsOf(agent);
	return {
		right: tests.filter((t) => t.verdict === "right").length,
		wrong: tests.filter((t) => t.verdict === "wrong").length,
		total: tests.length,
	};
}

// The checklist rows: {key, n, title, sub, state: "done" | "now"}. Nothing blocks Go live.
export function steps(agent) {
	const { right, wrong } = counts(agent);
	return [
		{
			key: "try",
			n: 1,
			title: `Try ${MIN_RIGHT} questions`,
			state: right >= MIN_RIGHT && wrong === 0 ? "done" : "now",
			sub: `${Math.min(right, MIN_RIGHT)} of ${MIN_RIGHT} right. Optional.`,
		},
		{ key: "live", n: 2, title: "Go live", state: "now", sub: "Ready when you are" },
	];
}

// What the Go live confirm says: a second line when answers are still marked wrong.
export function goLiveMessage(agent) {
	const { wrong } = counts(agent);
	const message =
		"Once live, you can share it, turn its routines on and connect it to Telegram.";
	if (!wrong) return message;
	const left = wrong === 1 ? "1 answer is" : `${wrong} answers are`;
	return `${message}\n${left} still marked wrong.`;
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
	if (!isTrying(agent)) return [];
	const asked = new Set(
		(messages || []).filter((m) => m.role === "user").map((m) => normQuestion(m.content))
	);
	return testsOf(agent)
		.filter((t) => !t.verdict && !asked.has(normQuestion(t.question)))
		.map((t) => t.question)
		.slice(0, MIN_RIGHT); // the card says "Try 3 questions": never show more chips than that
}
