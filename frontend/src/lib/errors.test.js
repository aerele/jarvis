// Unit tests for the shared error-message extractor (#696, plus round-4 review
// findings F1/F2). Pure, node --test - no DOM here, so errMessage() takes its
// typeof document === "undefined" branch and returns the raw string, which is
// exactly what these assert on.

import test from "node:test";
import assert from "node:assert/strict";

import {
	OFFLINE_MESSAGE,
	errMessage,
	isSessionExpired,
	turnErrorInfo,
	GENERIC_ERROR_MESSAGE,
} from "./errors.js";
import rules from "../../../jarvis/public/js/turn_error_rules.mjs";

test("extracts the first server message when present", () => {
	assert.equal(errMessage({ messages: ["Settings -> Developer"] }), "Settings -> Developer");
});

test("falls back to e.message when there are no server messages", () => {
	assert.equal(errMessage({ message: "boom" }), "boom");
});

test("falls back to a generic sentence for a falsy error", () => {
	assert.equal(errMessage(null), GENERIC_ERROR_MESSAGE);
	assert.equal(errMessage(undefined), GENERIC_ERROR_MESSAGE);
});

const UNREADABLE =
	"The server sent a reply this page could not read. It is often restarting. Wait a minute, then try again.";

// #696: frappe-ui's call() can itself crash mid-parse (error.exc_type read with
// no guard after a failed JSON.parse) and throw a raw TypeError instead of the
// Frappe-shaped Error it normally builds. That TypeError's .message is an
// internal property name, never a sentence for a customer - it must never come
// out of this function. Both current and pre-2021 V8 wording are covered.
test("never echoes a raw TypeError's message (the exact #696 crash, current V8 wording)", () => {
	const e = new TypeError("Cannot read properties of undefined (reading 'exc_type')");
	const msg = errMessage(e);
	assert.notEqual(msg, e.message);
	assert.doesNotMatch(msg, /exc_type/);
	assert.equal(msg, UNREADABLE);
});

test("never echoes a raw TypeError's message (pre-2021 V8 wording)", () => {
	const e = new TypeError("Cannot read property 'exc_type' of undefined");
	assert.equal(errMessage(e), UNREADABLE);
});

test("also catches the null-target form of the same crash", () => {
	const e = new TypeError("Cannot read properties of null (reading 'exc_type')");
	assert.equal(errMessage(e), UNREADABLE);
});

// Round-4 review F2: a blanket `instanceof TypeError` (or Reference/SyntaxError)
// check swallowed OTHER real, actionable errors that happen to share a class
// with the #696 crash - most notably the browser's own network failure, which
// support engineers rely on seeing verbatim. Only the SPECIFIC "property read
// on undefined/null" shape may be suppressed; every other TypeError (and any
// ReferenceError/SyntaxError) must surface its own message like any other Error.
test("a TypeError that is NOT the property-read crash still surfaces its own message", () => {
	// A network failure is named in plain words instead (see the OFFLINE_MESSAGE test below).
	assert.equal(errMessage(new TypeError("Invalid file type")), "Invalid file type");
	assert.equal(
		errMessage(new TypeError("Value is not a valid date")),
		"Value is not a valid date"
	);
});

test("a ReferenceError or SyntaxError is shown like any other Error (F2: no longer blanket-suppressed)", () => {
	assert.equal(errMessage(new ReferenceError("x is not defined")), "x is not defined");
	assert.equal(
		errMessage(new SyntaxError("Unexpected token < in JSON")),
		"Unexpected token < in JSON"
	);
});

test("a well-formed Error (not a TypeError) still surfaces its own message", () => {
	// A plain Error carrying a real, useful message (e.g. a validation failure)
	// must not be swept into the generic fallback just because it's an Error.
	const e = new Error("models must be a non-empty list");
	assert.equal(errMessage(e), "models must be a non-empty list");
});

// Round-4 review F1: a blanket 401/403 override buried a real, actionable
// permission message under a generic "session expired" sentence, sending the
// customer through a re-auth into the SAME 403 for a reason expiry never
// caused. The server's own explicit message must win whenever there is one.
test("a specific 403 message (a real permission refusal) wins over the session-expired override", () => {
	assert.equal(
		errMessage({
			status: 403,
			messages: ["You do not have permission to disconnect this model"],
		}),
		"You do not have permission to disconnect this model"
	);
});

test("a specific 401 message also wins over the session-expired override", () => {
	assert.equal(
		errMessage({ status: 401, message: "Two-factor code required" }),
		"Two-factor code required"
	);
});

// Only once there is genuinely nothing specific to show does a 401/403 fall
// back to the session-expired sentence.
test("a 403 with no usable message becomes a session-expired sentence", () => {
	assert.equal(errMessage({ status: 403 }), "Your session has expired. Please sign in again.");
	assert.equal(
		errMessage({ status: 403, messages: [] }),
		"Your session has expired. Please sign in again."
	);
});

test("a 401 with no usable message gets the same session-expired sentence", () => {
	assert.equal(errMessage({ status: 401 }), "Your session has expired. Please sign in again.");
});

// #125: with no sentence from the server, the status names the cause. frappe-ui's own
// `message` (request URL + exception class) and a bare status phrase are never shown.
const BUSY = "The server is restarting or busy. Wait a minute, then try again.";
const CRASHED =
	"The server crashed and sent no reason. Try again. If it fails again, report the problem.";
const FRAPPE_UI_MESSAGE = "/api/method/jarvis.api.routines.save ValidationError";
for (const [name, e, fallback, expected] of [
	[
		"a bare status phrase",
		{ status: 500, message: "Internal Server Error" },
		undefined,
		CRASHED,
	],
	[
		"frappe-ui's composed message",
		{ message: FRAPPE_UI_MESSAGE, exc_type: "ValidationError", messages: [] },
		"Could not save the routine",
		"Could not save the routine. The server refused the request and sent no reason. Reload the page, then try again. If it is refused again, ask your admin.",
	],
	[
		"a crash class with the status lost",
		{ message: FRAPPE_UI_MESSAGE, exc_type: "KeyError", messages: [] },
		"Could not save the routine.",
		`Could not save the routine. ${CRASHED}`,
	],
	[
		"a status kept on the response",
		{ message: FRAPPE_UI_MESSAGE, response: { status: 503 }, messages: [] },
		"Could not load your routines.",
		`Could not load your routines. ${BUSY}`,
	],
	[
		"a too-large upload",
		{ status: 413, message: "Request Entity Too Large" },
		"Could not upload the file.",
		"Could not upload the file. The file or request is too large for the server.",
	],
	[
		"an unreadable reply",
		new TypeError("Cannot read properties of undefined (reading 'exc_type')"),
		"Could not save.",
		`Could not save. ${UNREADABLE}`,
	],
	[
		"the server's own sentence",
		{ status: 500, message: FRAPPE_UI_MESSAGE, messages: ["Routine name is taken."] },
		"Could not save the routine.",
		"Routine name is taken.",
	],
	[
		"frappe-ui's own placeholder sentence",
		{
			message: FRAPPE_UI_MESSAGE,
			messages: ["Internal Server Error"],
			response: { status: 500 },
		},
		"Could not save the routine.",
		`Could not save the routine. ${CRASHED}`,
	],
	[
		"a caller's own Error",
		new Error("Pick a file first."),
		"Could not upload.",
		"Pick a file first.",
	],
]) {
	test(`errMessage names the cause for ${name}`, () => {
		assert.equal(errMessage(e, fallback), expected);
	});
}

// -----------------------------------------------------------------------
// turnErrorInfo (#702): the counterpart to errMessage() above, for a chat
// TURN's raw `error` string instead of a Frappe API exception.
// -----------------------------------------------------------------------

// The exact wire text from #702: the agent's own generic wording for a
// mid-run failure that was actually a device-pairing file caught mid-
// rewrite. It reads as the connection card (tracker #125: a retry, side
// Network), not "unreachable" (we never lost the connection) and not
// "internal" (the old behavior - a dead-end headline with no next step).
test("#702: the observed string classifies as gateway, not unreachable or internal", () => {
	const info = turnErrorInfo("LLM request failed: network connection error.");
	assert.equal(info.code, "gateway");
	assert.notEqual(info.code, "unreachable");
	assert.notEqual(info.code, "internal");
	assert.match(info.hint, /try/i);
});

test("a genuine transport failure stays unreachable", () => {
	assert.equal(turnErrorInfo("ws open failed: connect ECONNREFUSED").code, "unreachable");
	assert.equal(turnErrorInfo("agent unreachable after 3 attempts").code, "unreachable");
});

test("HTTP 429 with generic quota wording receives the rate-limit remedy", () => {
	const info = turnErrorInfo(
		"Google Generative AI API error (429): You exceeded your current quota."
	);
	assert.equal(info.code, "rate-limit");
});

// The Python mirror (turn_handler._classify_error) matches on both "rate
// limit" and the hyphenated "rate-limit". Must agree here too, or the same
// text classifies as provider live and gateway on a reload.
test("a hyphenated rate-limit matches the Python classification", () => {
	assert.equal(turnErrorInfo("upstream rate-limit exceeded").code, "rate-limit");
});

// classifyTurnErrorCode's "connection timed out" belongs to the unreachable
// bucket (a transport failure), not the generic timeout bucket - the Python
// mirror agrees (see test_connection_timed_out_is_unreachable_not_timeout).
test("connection timed out is unreachable, not a generic timeout", () => {
	assert.equal(turnErrorInfo("connection timed out").code, "unreachable");
});

test("a recovery-window expiry and a timeout keep their own codes", () => {
	assert.equal(
		turnErrorInfo("Run did not finish within the recovery window.").code,
		"recovery-expired"
	);
	assert.equal(turnErrorInfo("request timed out after 30s").code, "timeout");
});

// The worker's own explicit code="internal" backstop text - a page refresh
// only has this persisted string and must reclassify it the same way the
// live event did, not fall into the new "gateway" default.
test("the worker backstop's own text stays internal on a reload", () => {
	assert.equal(turnErrorInfo("unexpected worker error: TypeError").code, "internal");
});

// The live run:error event's own `code` always wins over reclassifying the
// text - this is what lets the backend's richer classification (it has the
// raised exception, not just its stringified message) override the text
// heuristic.
test("an explicit live code wins over reclassifying the text", () => {
	const info = turnErrorInfo("some unrelated message", "provider");
	assert.equal(info.code, "provider");
});

// #702 requirement: three failures that need different customer action must
// not collapse into the same headline+hint.
test("unreachable, provider and gateway are three distinct headline+hint pairs", () => {
	const unreachable = turnErrorInfo("ws open failed");
	const provider = turnErrorInfo("insufficient credit");
	const gateway = turnErrorInfo("LLM request failed: network connection error.");
	const pairs = [unreachable, provider, gateway].map((i) => `${i.headline}|${i.hint}`);
	assert.equal(new Set(pairs).size, 3);
	// The transient/gateway case is the one #702 asks to specifically tell the
	// customer to retry.
	assert.match(gateway.hint, /try/i);
});

test("cancelled has no hint - it renders as a muted note, never the error card", () => {
	const info = turnErrorInfo("You cancelled this message.");
	assert.equal(info.code, "cancelled");
	assert.equal(info.hint, "");
});

// The macro engine's marker for a step it cancelled when the run was stopped
// (macros._STOPPED_BEFORE_START). As an error card it would offer Retry, and Retry
// would run the stopped step as a plain turn.
test("a macro step stopped before it started is a cancelled note with no Retry", () => {
	const info = turnErrorInfo("Stopped before it started.");
	assert.equal(info.code, "cancelled");
	assert.equal(info.hint, "");
	assert.equal(info.retryable, false);
});

// MUST be total (same contract as errMessage above): any shape of input
// returns a usable envelope and never throws, including a truthy non-string
// that would otherwise crash a naive `.toLowerCase()` call.
test("turnErrorInfo is total: null, undefined, a number and an object never throw", () => {
	for (const raw of [null, undefined, 42, { message: "boom" }, []]) {
		const info = turnErrorInfo(raw);
		assert.equal(typeof info.code, "string");
		assert.equal(typeof info.headline, "string");
		assert.ok(info.headline.length > 0);
	}
});

// An unrecognized wire code (e.g. a future server-side taxonomy value this
// build does not know yet) must degrade to an actionable message, never the crash copy.
test("an unrecognized explicit code falls back to the no-cause card", () => {
	const info = turnErrorInfo("does not matter", "some-future-code-v2");
	assert.equal(info.code, "some-future-code-v2");
	assert.equal(info.headline, "The reply stopped with this message");
	assert.match(info.hint, /report/);
});

// The backend runs these same fixtures to catch Python/JavaScript regex drift.
import { readFileSync } from "node:fs";
const cases = JSON.parse(
	readFileSync(
		new URL("../../../jarvis/tests/fixtures/turn_errors.json", import.meta.url),
		"utf8"
	)
);
for (const { error, code } of cases) {
	test(`classifies ${error || "(empty error)"} as ${code}`, () => {
		assert.equal(turnErrorInfo(error).code, code);
		assert.equal(turnErrorInfo(error, "gateway").code, code);
	});
}

test("permission failure has an actionable remedy, no immediate retry or provider link", () => {
	const info = turnErrorInfo(cases[0].error, "gateway", { provider: "openai" });
	assert.match(info.hint, /report/i);
	assert.equal(info.retryable, false);
	assert.equal(info.statusUrl, "");
});

test("availability links use the actual provider, including routed models", () => {
	assert.equal(
		turnErrorInfo("Anthropic 529 overloaded_error").statusUrl,
		"https://status.claude.com/"
	);
	assert.equal(turnErrorInfo("OpenAI 503").statusUrl, "https://status.openai.com/");
	assert.equal(
		turnErrorInfo("Claude overloaded", "", { provider: "openrouter" }).statusUrl,
		"https://status.openrouter.ai/"
	);
	assert.equal(
		turnErrorInfo("OpenRouter anthropic/claude 503").statusUrl,
		"https://status.openrouter.ai/"
	);
	assert.equal(
		turnErrorInfo("503", "", { provider: "gemini" }).statusUrl,
		"https://aistudio.google.com/status"
	);
});

test("unknown or custom hosts never inherit the model vendor status URL", () => {
	for (const provider of ["openai_compat", "ollama", "vllm", "custom-proxy"]) {
		assert.equal(turnErrorInfo("OpenAI 503", "", { provider }).statusUrl, "");
	}
	for (const raw of [
		"503",
		"Azure OpenAI 503",
		"openai_compat 503",
		"Claude and Gemini failed 503",
	]) {
		assert.equal(turnErrorInfo(raw).statusUrl, "");
	}
	assert.equal(turnErrorInfo("503", "", { model: "gpt-5" }).statusUrl, "");
});

test("billing, authentication, and local failures do not imply provider outages", () => {
	for (const raw of [
		"OpenAI 429 insufficient_quota",
		"Claude 401 Unauthorized",
		"Gemini EPERM",
	]) {
		assert.equal(turnErrorInfo(raw).statusUrl, "");
		assert.equal(turnErrorInfo(raw).retryable, false);
	}
});

test("unknown errors do not invent a transient cause or trust an external URL", () => {
	const info = turnErrorInfo("unknown problem https://attacker.example/status");
	assert.doesNotMatch(info.hint, /hiccup|our side|temporary/i);
	assert.equal(info.statusUrl, "");
});

test("prototype property names are not valid error codes", () => {
	for (const code of ["__proto__", "constructor", "toString"]) {
		assert.equal(turnErrorInfo("failure", code).headline, "Jarvis stopped the reply early");
	}
});

test("every catalog provider has an explicit status-link expectation", () => {
	const expected = {
		openai: "https://status.openai.com/",
		anthropic: "https://status.claude.com/",
		google: "https://aistudio.google.com/status",
		mistral: "https://status.mistral.ai/",
		groq: "https://groqstatus.com/",
		together: "https://status.together.ai/",
		deepseek: "https://status.deepseek.com/",
		moonshot: "https://status.moonshot.cn/",
		openrouter: "https://status.openrouter.ai/",
		xai: "https://status.x.ai/",
		ollama: "", // Local server: no company status page describes this instance.
		vllm: "",
		openai_compat: "", // Host unknown.
		zai: "", // No verified official public status page.
		zai_coding: "",
	};
	const catalog = readFileSync(
		new URL("../../../jarvis/tests/fixtures/model_catalog.py", import.meta.url),
		"utf8"
	);
	const ids = [...catalog.matchAll(/"provider_id": "([^"]+)"/g)].map((match) => match[1]);
	assert.deepEqual(ids.sort(), Object.keys(expected).sort());
	for (const [provider, url] of Object.entries(expected)) {
		assert.equal(
			turnErrorInfo("503 Service Unavailable", "", { provider }).statusUrl,
			url,
			provider
		);
	}
	assert.equal(turnErrorInfo("Kimi service unavailable").statusUrl, expected.moonshot);
	assert.equal(
		turnErrorInfo("OpenRouter moonshot/kimi service unavailable").statusUrl,
		expected.openrouter
	);
	assert.equal(
		turnErrorInfo("Kimi service unavailable", "", { provider: "openai_compat" }).statusUrl,
		""
	);
});

test("provider status links preserve timeout and connection guidance", () => {
	const timeout = turnErrorInfo("deadline exceeded", "", { provider: "anthropic" });
	assert.equal(timeout.headline, "Claude did not answer in time");
	assert.match(timeout.hint, /smaller parts/);
	assert.equal(timeout.statusUrl, "https://status.claude.com/");
	const connection = turnErrorInfo("ECONNRESET", "", { provider: "openai" });
	assert.equal(connection.headline, "Connection to OpenAI dropped");
	assert.match(connection.hint, /try again/i);
	assert.doesNotMatch(`${timeout.hint} ${connection.hint}`, /is down|outage|our side|hiccup/i);
});

// "together" is ordinary prose; only the vendor's own name links to Together AI.
// The routing-service shortlist outranks model authors, so a false match here
// would also override an explicitly named Anthropic in the same text.
test("the plain word together never attributes a failure to Together AI", () => {
	assert.equal(turnErrorInfo("all retries failed together, 503").statusUrl, "");
	assert.equal(
		turnErrorInfo("Anthropic overloaded, all retries failed together").statusUrl,
		"https://status.claude.com/"
	);
	assert.equal(
		turnErrorInfo("Together AI: 503 Service Unavailable").statusUrl,
		"https://status.together.ai/"
	);
	assert.equal(turnErrorInfo("together.ai timeout").statusUrl, "https://status.together.ai/");
});

// Retry is the headline UX change: pin which codes offer it, in one place.
test("retryable is pinned per code", () => {
	const retryable = new Set([
		"restarted",
		"internal",
		"models-exhausted",
		"unreachable",
		"recovery-expired",
		"rate-limit",
		"service-unavailable",
		"timeout",
		"connection",
		"session-reset",
		"session-archived",
		"empty-reply",
		"empty-reply-tools",
		"gateway",
		"gate-unconfirmed",
	]);
	for (const { code } of rules) {
		assert.equal(turnErrorInfo("x", code).retryable, retryable.has(code), code);
	}
	assert.equal(turnErrorInfo("No endpoints found").retryable, true);
	assert.equal(turnErrorInfo("429 model_not_found").retryable, false);
	assert.equal(turnErrorInfo("503 Service Unavailable: upstream not found").retryable, true);
});

// A chat whose session the gateway archived heals on the next send, so the error must
// offer Retry and read as a reconnect, not as a rejected request.
test("an archived session reads as a reconnect with Retry", () => {
	const rule = rules.find((r) => r.code === "session-archived");
	assert.ok(rule, "session-archived rule exists");
	const texts = ["", "billing", "quota", "rate-limit-timeout", "forbidden"].map(
		(role) =>
			`chat.send rejected: INVALID_REQUEST: Session "agent:${
				role ? `${role}:` : "main:"
			}dashboard:3f2b1c9e" is archived. Restore it before starting new work.`
	);
	for (const text of texts) {
		const info = turnErrorInfo(text);
		assert.equal(info.code, "session-archived", text);
		assert.equal(info.retryable, true, text);
		assert.equal(info.headline, "This chat lost its connection");
	}
	// A different INVALID_REQUEST stays a rejected request without Retry.
	const other = turnErrorInfo("chat.send rejected: INVALID_REQUEST: message is required");
	assert.equal(other.code, "invalid-request");
	assert.equal(other.retryable, false);
});

// A tombstoned session cannot heal (the bench cannot reset it), so there is no Retry, whatever
// role word the session key carries.
test("a tombstoned session reads as a dead chat with no Retry", () => {
	const rule = rules.find((r) => r.code === "session-ended");
	assert.ok(rule, "session-ended rule exists");
	assert.equal(turnErrorInfo("x", "session-ended").retryable, false);
	const texts = ["", "billing", "quota", "rate-limit-timeout", "forbidden"].map(
		(role) =>
			`chat.send rejected: INVALID_REQUEST: Session "agent:${
				role ? `${role}:` : "main:"
			}dashboard:3f2b1c9e" ended during restart recovery. Use /new or /reset to start a replacement session.`
	);
	for (const text of texts) {
		const info = turnErrorInfo(text);
		assert.equal(info.code, "session-ended", text);
		assert.equal(info.retryable, false, text);
		assert.equal(info.headline, "This chat cannot continue");
		assert.equal(info.hint, "Start a new chat.");
	}
});

test("the session rules sit right after internal and ahead of the rules their text can hit", () => {
	const codes = rules.map((r) => r.code);
	assert.equal(codes.indexOf("session-archived"), codes.indexOf("internal") + 1);
	assert.equal(codes.indexOf("session-ended"), codes.indexOf("session-archived") + 1);
	for (const earlier of ["session-archived", "session-ended"]) {
		for (const later of [
			"billing",
			"quota",
			"rate-limit",
			"timeout",
			"permission",
			"invalid-request",
		]) {
			assert.ok(codes.indexOf(earlier) < codes.indexOf(later), `${earlier} before ${later}`);
		}
	}
});

// The runtime name is kept out of this copy by the CI runtime-branding gate.
test("customer copy has no em-dash and no doubled punctuation", () => {
	for (const rule of rules) {
		const copy = `${rule.headline}. ${rule.hint}`;
		assert.ok(!copy.includes("\u2014"), `${rule.code}: em-dash`);
		if (rule.code === "session-archived" || rule.code === "session-ended") {
			assert.ok(!/[.!?,;:]\s*[.!?,;:]/.test(copy), `${rule.code}: doubled punctuation`);
		}
	}
});

// An empty reply names no cause, so the site's expired sign-in for that model explains it.
// The tools variant keeps its own copy: its warning that actions may be done must stay.
test("an empty reply on a model with an expired sign-in reads as that sign-in", () => {
	const expiredModels = { "gpt-5.6-terra": { upstream: "openai" } };
	const context = { model: "gpt-5.6-terra", expiredModels };
	for (const { error, code } of cases.filter((c) => c.code.startsWith("empty-reply"))) {
		assert.equal(turnErrorInfo(error).code, code);
		const expected = code === "empty-reply" ? "subscription-expired" : code;
		assert.equal(turnErrorInfo(error, "", context).code, expected, error);
	}
});

test("a known provider rewrites the availability copy but keeps the rule's retry", () => {
	const info = turnErrorInfo("OpenAI 503 Service Unavailable");
	assert.equal(info.headline, "OpenAI is having problems");
	assert.doesNotMatch(info.hint, /below/);
	assert.equal(info.retryable, true);
	assert.equal(
		turnErrorInfo("503 Service Unavailable").headline,
		// No provider named: the card does not guess whose side failed.
		"No answer came back"
	);
});

test("a legacy explicit provider code is refined from the text, or kept", () => {
	assert.equal(turnErrorInfo("insufficient credit", "provider").code, "billing");
	assert.equal(turnErrorInfo("something odd", "provider").code, "provider");
	assert.equal(turnErrorInfo("something odd", "gateway").code, "gateway");
});

test("two named hosts are ambiguous; one host outranks the model brand", () => {
	assert.equal(turnErrorInfo("openrouter and groq both timed out").statusUrl, "");
	assert.equal(
		turnErrorInfo("mistral and groq both timed out").statusUrl,
		"https://groqstatus.com/"
	);
	assert.equal(turnErrorInfo("mistral and claude both timed out").statusUrl, "");
});

test("classification reads at most the first 8 KB", () => {
	const long = "x".repeat(9000) + " 401 Unauthorized";
	assert.equal(turnErrorInfo(long).code, "gateway");
	const started = Date.now();
	turnErrorInfo("device " + "pairing ".repeat(40000));
	assert.ok(Date.now() - started < 500, "pathological input must stay fast");
});

// #644: an expired session answers 403 with Frappe's own "not whitelisted"
// PermissionError text, and Frappe clears the user_id cookie. The SPA must say
// the session expired instead of echoing that text.
function withCookie(cookie, fn) {
	globalThis.document = {
		cookie,
		createElement: () => ({
			set innerHTML(v) {
				this.textContent = v;
			},
		}),
	};
	try {
		return fn();
	} finally {
		delete globalThis.document;
	}
}
const SESSION_SENTENCE = "Your session has expired. Please sign in again.";
const expired403 = () => {
	const e = new Error("jarvis.chat.dashboards_api.save_dashboard PermissionError");
	e.status = 403;
	e.exc_type = "PermissionError";
	e.messages = [
		"<details><summary>You are not permitted to access this resource. Login to access</summary>Function <strong>jarvis.chat.dashboards_api.save_dashboard</strong> is not whitelisted.</details>",
	];
	return e;
};

test("#644: a 403 with a server message and a cleared cookie reads as an expired session", () => {
	withCookie("user_id=Guest; sid=Guest", () => {
		assert.equal(errMessage(expired403()), SESSION_SENTENCE);
		assert.equal(isSessionExpired(expired403()), true);
	});
	withCookie("", () => assert.equal(errMessage(expired403()), SESSION_SENTENCE));
});

test("#644: the same 403 on a live session keeps the server's own message", () => {
	withCookie("user_id=kavin%40aerele.in; sid=abc", () => {
		const e = expired403();
		assert.equal(isSessionExpired(e), false);
		const [serverMessage] = e.messages;
		assert.equal(errMessage(e), serverMessage);
	});
});

test("#644: a stray % in user_id or a cookie-less document never throws", () => {
	withCookie("user_id=100%; sid=x", () => assert.doesNotThrow(() => errMessage(expired403())));
	globalThis.document = {};
	try {
		assert.doesNotThrow(() => errMessage(expired403()));
	} finally {
		delete globalThis.document;
	}
});

test("#644: a non-auth error is never an expired session", () => {
	withCookie("user_id=Guest", () => {
		assert.equal(isSessionExpired({ status: 500, message: "boom" }), false);
		assert.equal(errMessage({ status: 500, message: "boom" }), "boom");
	});
});

test("a request that never reached the server is named in plain words", () => {
	for (const message of [
		"Failed to fetch",
		"NetworkError when attempting to fetch resource.",
		"Load failed",
	])
		assert.equal(errMessage(new TypeError(message)), OFFLINE_MESSAGE);
	// A server that answered keeps its own words, and our own thrown sentences still show.
	assert.equal(
		errMessage({ status: 500, messages: ["Failed to fetch the invoice"] }),
		"Failed to fetch the invoice"
	);
	assert.equal(errMessage({ message: "boom" }), "boom");
});

// frappe-ui's call() builds e.message as "<method> <exc_type> <_error_message>", so on a crash
// with no sentence the message is the server function's name (#125).
test("a crash with no sentence never shows the server function name", () => {
	const crash = (message, extra) =>
		Object.assign(new Error(message), {
			status: 500,
			messages: ["Internal Server Error"],
			...extra,
		});
	const withClass = crash("jarvis.chat.user_settings_api.update_my_settings ValueError", {
		exc_type: "ValueError",
	});
	const bare = crash("jarvis.chat.user_settings_api.update_my_settings");
	for (const e of [withClass, bare]) {
		const shown = errMessage(e, "The holiday setting was not saved.");
		assert.doesNotMatch(shown, /update_my_settings|ValueError/);
		assert.match(shown, /^The holiday setting was not saved\. The server crashed/);
	}
	// A sentence written for the user still shows, with or without a status.
	assert.equal(errMessage(new Error("Choose a smaller file.")), "Choose a smaller file.");
	assert.equal(
		errMessage(
			Object.assign(new Error("Voice is not set up. Ask your admin."), { status: 503 })
		),
		"Voice is not set up. Ask your admin."
	);
});
