// Real executable tests for the shared ```jarvis-ask contract (chatAsk.js), plus
// source assertions fencing the ONE renderer it feeds. Plain node built-ins
// (node:test + node:assert), like eventFence.test.js / voiceSendGlue.test.js.
// Run directly (`node --test chatAsk.test.js`) or via `npm run test:node`.
//
// What is being defended: the clarifying-question cards used to exist only
// inside ChatView, and the Dashboards builder pane DELETED the block instead of
// rendering it - so an agent that asked before building produced an empty
// bubble the user could not answer. The parsing/readiness/answer rules now live
// here and the cards live in <AskCard>, so both surfaces behave identically. A
// fork of either would silently drift, which is what the source fences catch.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
	parseAsk,
	isAskReady,
	askAnswerText,
	humanizeFieldname,
	ASK_FIELD_TYPES,
} from "./chatAsk.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const read = (...p) => fs.readFileSync(path.join(HERE, ...p), "utf8");
const askCardSrc = read("..", "components", "chat", "AskCard.vue");
const chatViewSrc = read("..", "views", "ChatView.vue");
const dashPaneSrc = read("..", "pages", "dashboards", "DashboardChatPane.vue");

const fence = (body) => "Some lead-in.\n\n```jarvis-ask\n" + body + "\n```";

// ---- parsing -------------------------------------------------------------

test("parses a bare array of questions and defaults the shape", () => {
	const spec = parseAsk(
		fence('[{"q":"Which records?","type":"multi","options":["Draft","Submitted"]}]')
	);
	assert.deepEqual(spec, {
		questions: [
			{ q: "Which records?", type: "multi", options: ["Draft", "Submitted"], doctype: "" },
		],
	});
});

test("accepts the {questions: [...]} envelope as well as a bare array", () => {
	const spec = parseAsk(fence('{"questions":[{"q":"Go?","type":"yesno"}]}'));
	assert.equal(spec.questions.length, 1);
	assert.equal(spec.questions[0].type, "yesno");
});

test("boolean is normalised to yesno and an unknown type falls back to single", () => {
	const spec = parseAsk(
		fence(
			'[{"q":"A","type":"boolean"},' +
				'{"q":"B","type":"wat","options":["x"]},' +
				'{"q":"C","type":"link","link":"Customer"}]'
		)
	);
	assert.deepEqual(
		spec.questions.map((q) => q.type),
		["yesno", "single", "link"]
	);
	// `link` is accepted under either key; only link questions keep a doctype.
	assert.equal(spec.questions[2].doctype, "Customer");
	assert.equal(spec.questions[0].doctype, "");
});

test("object options show their label, else their value, never [object Object] (#837)", () => {
	const spec = parseAsk(
		fence(
			'[{"q":"Where should the remaining 30 minutes go?","type":"single","options":[' +
				'{"label":"14:00 to 14:30","value":"14:00-14:30"},' +
				'{"value":"17:00-17:30"},' +
				'{"title":"Another time you specify"},' +
				'{"id":7},null,"",42]}]'
		)
	);
	assert.deepEqual(spec.questions[0].options, [
		"14:00 to 14:30",
		"17:00-17:30",
		"Another time you specify",
		"42",
	]);
});

test("scalar options read the same as the Approval Board row (chat_asks.py)", () => {
	const spec = parseAsk(
		fence(
			'[{"q":"Pick","type":"single","options":[true,false,1.0,2.5,{"value":true},{"label":3.0}]}]'
		)
	);
	assert.deepEqual(spec.questions[0].options, ["true", "false", "1", "2.5", "true", "3"]);
});

test("choice questions with no options are dropped; field types survive without them", () => {
	const spec = parseAsk(fence('[{"q":"No opts","type":"single"},{"q":"When?","type":"date"}]'));
	assert.deepEqual(
		spec.questions.map((q) => q.q),
		["When?"]
	);
});

test("caps: 6 questions, 8 options; empty prompts dropped; all-dropped yields null", () => {
	const many = Array.from({ length: 9 }, (_, i) => ({
		q: `Q${i}`,
		type: "single",
		options: Array.from({ length: 12 }, (_, o) => `o${o}`),
	}));
	const spec = parseAsk(fence(JSON.stringify(many)));
	assert.equal(spec.questions.length, 6);
	assert.equal(spec.questions[0].options.length, 8);
	assert.equal(parseAsk(fence('[{"q":"  ","type":"yesno"}]')), null);
});

test("no block, malformed JSON, and a non-list payload all parse to null", () => {
	assert.equal(parseAsk("just prose"), null);
	assert.equal(parseAsk(""), null);
	assert.equal(parseAsk(null), null);
	assert.equal(parseAsk(fence("{not json")), null);
	assert.equal(parseAsk(fence('"a string"')), null);
});

test("an unterminated block does not parse (a half-streamed reply shows no card)", () => {
	assert.equal(parseAsk('```jarvis-ask\n[{"q":"Which records?","type":"yesno"}]'), null);
});

// ---- readiness -----------------------------------------------------------

const twoQ = parseAsk(
	fence('[{"q":"Scope?","type":"single","options":["All","Mine"]},{"q":"When?","type":"date"}]')
);

test("readiness needs every question answered", () => {
	assert.equal(isAskReady(twoQ, {}, {}), false);
	assert.equal(isAskReady(twoQ, { 0: "All" }, {}), false);
	assert.equal(isAskReady(twoQ, { 0: "All", 1: "2026-07-27" }, {}), true);
	assert.equal(isAskReady(null, {}, {}), false);
});

test('"Other…" alone answers a choice question but never a field question', () => {
	assert.equal(isAskReady(twoQ, { 1: "2026-07-27" }, { 0: "Something else" }), true);
	// whitespace is not an answer
	assert.equal(isAskReady(twoQ, { 1: "2026-07-27" }, { 0: "   " }), false);
	// a field question cannot be satisfied by the Other box (it has none)
	assert.equal(isAskReady(twoQ, { 0: "All" }, { 1: "next friday" }), false);
});

test("multi needs at least one pick (an empty array is not an answer)", () => {
	const spec = parseAsk(fence('[{"q":"Which?","type":"multi","options":["a","b"]}]'));
	assert.equal(isAskReady(spec, { 0: [] }, {}), false);
	assert.equal(isAskReady(spec, { 0: ["a"] }, {}), true);
});

test("select keeps its options (up to 200, past the 8 of the button types)", () => {
	const opts = Array.from({ length: 250 }, (_, i) => `c${i}`);
	const spec = parseAsk(
		fence(JSON.stringify([{ q: "HSN Code?", type: "select", options: opts }]))
	);
	assert.equal(spec.questions[0].type, "select");
	assert.equal(spec.questions[0].options.length, 200);
	const few = parseAsk(fence('[{"q":"HSN?","type":"select","options":["8471","8517"]}]'));
	assert.deepEqual(few.questions[0].options, ["8471", "8517"]);
});

test("a select with no options degrades to text", () => {
	const spec = parseAsk(fence('[{"q":"HSN?","type":"select"}]'));
	assert.equal(spec.questions[0].type, "text");
});

test("an answered select is ready and is a field type", () => {
	const spec = parseAsk(fence('[{"q":"HSN?","type":"select","options":["8471"]}]'));
	assert.equal(isAskReady(spec, {}, {}), false);
	assert.equal(isAskReady(spec, { 0: "8471" }, {}), true);
	assert.equal(askAnswerText(spec, { 0: "8471" }, {}), "Here are my answers:\n1. HSN? → 8471");
});

test("a field question keeps doctype + fieldname and is a field type", () => {
	const spec = parseAsk(
		fence('[{"q":"HSN Code","type":"field","doctype":"Item","fieldname":"gst_hsn_code"}]')
	);
	assert.equal(spec.questions[0].type, "field");
	assert.equal(spec.questions[0].doctype, "Item");
	assert.equal(spec.questions[0].fieldname, "gst_hsn_code");
	assert.equal(isAskReady(spec, {}, {}), false);
	assert.equal(isAskReady(spec, { 0: "8471" }, {}), true);
});

test("a field question may omit q (the card takes the label from meta)", () => {
	const spec = parseAsk(
		fence('[{"type":"field","doctype":"Sales Invoice","fieldname":"po_no"}]')
	);
	assert.equal(spec.questions.length, 1);
	assert.equal(spec.questions[0].q, "");
});

test("a field question missing doctype or fieldname degrades to text", () => {
	for (const raw of [
		'[{"q":"x","type":"field","fieldname":"a"}]',
		'[{"q":"x","type":"field","doctype":"Item"}]',
	]) {
		const [q] = parseAsk(fence(raw)).questions;
		assert.equal(q.type, "text");
		assert.equal(q.q, "x");
	}
});

test("a field question with a non-identifier doctype or fieldname degrades to a text question", () => {
	for (const [doctype, fieldname] of [
		["Item", "gst hsn"],
		["Item", "a-b"],
		["Item", "1abc"],
		["Item", "a.b"],
		["Item<script>", "a"],
		["It/em", "a"],
	]) {
		const raw = JSON.stringify([{ q: "My label", type: "field", doctype, fieldname }]);
		const [q] = parseAsk(fence(raw)).questions;
		assert.equal(q.type, "text", `${doctype} / ${fieldname}`);
		assert.equal(q.q, "My label");
		assert.equal(q.doctype, "");
		assert.equal(q.fieldname, undefined);
	}
});

test("a degraded field question with a blank q takes the humanized fieldname", () => {
	const raw = JSON.stringify([
		{ type: "field", doctype: "Item<x>", fieldname: "custom_gstin_2" },
	]);
	assert.equal(parseAsk(fence(raw)).questions[0].q, "Gstin 2");
});

test("a degraded field question with nothing usable left is dropped", () => {
	const raw = JSON.stringify([{ type: "field", doctype: "Item", fieldname: "" }]);
	assert.equal(parseAsk(fence(raw)), null);
});

test("humanizeFieldname strips custom_, spaces underscores and capitalises", () => {
	assert.equal(humanizeFieldname("custom_gstin_2"), "Gstin 2");
	assert.equal(humanizeFieldname("po_no"), "Po no");
	assert.equal(humanizeFieldname("customer"), "Customer");
	assert.equal(humanizeFieldname(""), "");
});

test("a number question is ready only for a finite number (commas allowed)", () => {
	const spec = { questions: [{ q: "Qty", type: "number" }] };
	for (const bad of [undefined, "", "  ", "abc", "1x", "Infinity"]) {
		assert.equal(isAskReady(spec, { 0: bad }, {}), false, String(bad));
	}
	for (const ok of ["42", " 3.5 ", "-1", "1,234.50", "0"]) {
		assert.equal(isAskReady(spec, { 0: ok }, {}), true, ok);
	}
	assert.equal(askAnswerText(spec, { 0: "1,234" }, {}), "Here are my answers:\n1. Qty → 1,234");
});

test("a loading question is never ready and prints as no answer", () => {
	const spec = { questions: [{ q: "X", type: "loading" }] };
	assert.equal(isAskReady(spec, { 0: "anything" }, {}), false);
	assert.match(askAnswerText(spec, {}, {}), /1\. X → \(no answer\)/);
});

// ---- answer formatting ---------------------------------------------------

test("answers render as a numbered list the agent can read back", () => {
	const text = askAnswerText(twoQ, { 0: "All", 1: "2026-07-27" }, {});
	assert.equal(text, "Here are my answers:\n1. Scope? → All\n2. When? → 2026-07-27");
});

test("multi picks join with commas; a single-answer Other REPLACES a stale pick", () => {
	const spec = parseAsk(
		fence(
			'[{"q":"Which?","type":"multi","options":["a","b"]},' +
				'{"q":"Scope?","type":"single","options":["All"]}]'
		)
	);
	const text = askAnswerText(spec, { 0: ["a", "b"], 1: "All" }, { 1: "just EU" });
	// The UI keeps pick and Other exclusive; if stale state ever ships both, the
	// typed text wins and the pick is dropped (sending both was a reported bug).
	assert.equal(text, "Here are my answers:\n1. Which? → a, b\n2. Scope? → just EU");
});

test("multi keeps BOTH its picks and its Other text", () => {
	const spec = parseAsk(fence('[{"q":"Which?","type":"multi","options":["a","b"]}]'));
	assert.equal(
		askAnswerText(spec, { 0: ["a"] }, { 0: "and c" }),
		"Here are my answers:\n1. Which? → a, and c"
	);
});

test("an unanswered question is spelled out, never sent as an empty arrow", () => {
	assert.match(askAnswerText(twoQ, {}, {}), /1\. Scope\? → \(no answer\)/);
});

test("ASK_FIELD_TYPES is the value-typed set (no option buttons)", () => {
	assert.deepEqual([...ASK_FIELD_TYPES].sort(), [
		"date",
		"datetime",
		"field",
		"link",
		"number",
		"select",
		"text",
	]);
});

// ---- source fences: one parser, one renderer, two surfaces ---------------

test("AskCard is the renderer and it reads its rules from chatAsk", () => {
	assert.match(askCardSrc, /from "@\/lib\/chatAsk"/);
	assert.match(askCardSrc, /isAskReady/);
	assert.match(askCardSrc, /askAnswerText/);
	assert.match(askCardSrc, /class="jv-ask-submit"/);
	// It must not re-implement the parser it is handed a spec from.
	assert.doesNotMatch(askCardSrc, /jarvis-ask\[ \\t\]/);
});

test("ChatView renders AskCard instead of its own copy of the cards", () => {
	assert.match(chatViewSrc, /import AskCard from "@\/components\/chat\/AskCard\.vue"/);
	assert.match(chatViewSrc, /import \{ parseAsk \} from "@\/lib\/chatAsk"/);
	assert.match(chatViewSrc, /<AskCard[\s\S]{0,200}:spec="activeAsk"/);
	// the extracted duplicates are gone
	for (const dead of ["askSel", "askOther", "submitAsk", "askReady", "_ASK_RE"]) {
		assert.doesNotMatch(chatViewSrc, new RegExp(dead), `ChatView still defines ${dead}`);
	}
});

test("the Dashboards builder pane RENDERS the ask instead of swallowing it", () => {
	assert.match(dashPaneSrc, /import AskCard from "@\/components\/chat\/AskCard\.vue"/);
	assert.match(dashPaneSrc, /<AskCard[\s\S]{0,240}:spec="activeAsk"/);
	// Answers go back into the SAME conversation as an ordinary user message.
	assert.match(dashPaneSrc, /@submit="sendText"/);
	// AskCard styles with the jv-* tokens, which this frappe-ui page must bind.
	assert.match(dashPaneSrc, /useJarvisTheme/);
	assert.match(dashPaneSrc, /<AskCard[\s\S]{0,240}:style="paletteVars"/);
	// Both surfaces key the card by message so a new ask starts a clean draft.
	assert.match(dashPaneSrc, /<AskCard[\s\S]{0,240}:key="m\.name"/);
	assert.match(chatViewSrc, /<AskCard[\s\S]{0,200}:key="m\.name"/);
});

// ---- owner-reported: clicking Submit/answer twice fires duplicate answers -

const fnBody = (src, decl) => {
	const start = src.indexOf(decl);
	assert.notEqual(start, -1, `source must still define ${decl}`);
	const end = src.indexOf("\n}", start + decl.length);
	assert.notEqual(end, -1, `${decl} must close at the top level`);
	return src.slice(start, end);
};

test("submit() locks BEFORE emitting, so a second click cannot dispatch a second answer", () => {
	const submit = fnBody(askCardSrc, "function submit()");
	const lockAt = submit.indexOf("answered.value = true;");
	const emitAt = submit.indexOf('emit("submit"');
	assert.notEqual(lockAt, -1, "submit() must set the answered lock");
	assert.notEqual(emitAt, -1);
	assert.ok(lockAt < emitAt, "the lock must be set before the emit (optimistic)");
	// re-entrant/re-render guard: already answered, or the host is busy, refuses
	assert.match(submit, /if \(!ready\.value \|\| answered\.value \|\| props\.busy\) return;/);
});

test("an answered ask folds: its controls are not rendered at all, and Send gates on readiness and busy", () => {
	// The card is a v-else of the folded "Answered" line, so nothing a user could still poke
	// (option rows, chips, fields, Send) exists once the answer is dispatched.
	assert.match(askCardSrc, /<div v-if="answered" class="jv-ask-done">/);
	assert.match(askCardSrc, /<div\s+v-else\s+class="jv-ask"/);
	assert.match(askCardSrc, /:disabled="!ready \|\| busy"/);
	assert.doesNotMatch(askCardSrc, /:disabled="answered"/);
});

test("the Submit button also refuses while the host would silently swallow the answer", () => {
	// AskCard declares the busy prop...
	assert.match(askCardSrc, /busy: \{ type: Boolean, default: false \}/);
	// ...both hosts wire their real in-flight signal into it...
	assert.match(chatViewSrc, /<AskCard[\s\S]{0,200}:busy="sending"/);
	assert.match(dashPaneSrc, /<AskCard[\s\S]{0,240}:busy="sending \|\| runActive"/);
});

// ---- shapes models actually send -----------------------------------------
// Real blocks from chats where the card drew nothing; shared with the python
// mirror test (jarvis/tests/test_chat_asks.py) through one fixture file.
const REAL = JSON.parse(
	read("..", "..", "..", "jarvis", "tests", "fixtures", "reply_cleanup_real_chats.json")
);

test("a single question object with `question` parses as a one-item list", () => {
	const spec = parseAsk(fence(REAL.broken_ask_blocks.bn2pbg418f));
	assert.equal(spec.questions.length, 1);
	assert.equal(spec.questions[0].type, "single");
	assert.match(spec.questions[0].q, /^ACC-PINV-2026-00008 \(MA Inc\./);
	assert.deepEqual(spec.questions[0].options, [
		"Use the existing invoice ACC-PINV-2026-00008",
		"Draft a new invoice anyway (confirmed not a duplicate)",
	]);
});

test("`kind`, `title`, `prompt` and a nested `field` make a field question", () => {
	const spec = parseAsk(fence(REAL.broken_ask_blocks.jr7apok0g6));
	assert.deepEqual(spec, {
		questions: [
			{
				q: "Supplier invoice number",
				type: "field",
				options: [],
				doctype: "Purchase Invoice",
				fieldname: "bill_no",
			},
		],
	});
});

test("a nested field with a bad identifier degrades to a typed answer", () => {
	const spec = parseAsk(
		fence('{"title":"Ref","field":{"doctype":"Purchase Invoice","fieldname":"bill no; x"}}')
	);
	assert.equal(spec.questions[0].type, "text");
	assert.equal(spec.questions[0].q, "Ref");
});

test("an empty or list `field` is not a field reference", () => {
	for (const field of ["{}", "[]", '["x"]']) {
		const spec = parseAsk(
			fence(`{"q":"Pick","type":"single","options":["a","b"],"field":${field}}`)
		);
		assert.equal(spec.questions[0].type, "single");
		assert.deepEqual(spec.questions[0].options, ["a", "b"]);
	}
});

test("{questions: [...]} items may use `label` for the text", () => {
	const spec = parseAsk(fence(REAL.broken_ask_blocks.ch1n4ju8js));
	assert.equal(spec.questions.length, 1);
	assert.equal(spec.questions[0].type, "single");
	assert.match(spec.questions[0].q, /^ACC-PINV-2026-00008 already matches/);
	assert.equal(spec.questions[0].options.length, 3);
});

test("`kind` is used only when it is a known type, and `type` wins", () => {
	const kind = parseAsk(fence('{"kind":"date","label":"When?"}'));
	assert.equal(kind.questions[0].type, "date");
	const typed = parseAsk(fence('{"type":"yesno","kind":"text","q":"Go?"}'));
	assert.equal(typed.questions[0].type, "yesno");
	const odd = parseAsk(fence('{"kind":"wat","q":"Pick","options":["a"]}'));
	assert.equal(odd.questions[0].type, "single");
});

test("an object with no question text and no type is still not a question", () => {
	assert.equal(parseAsk(fence('{"foo":1}')), null);
	assert.equal(parseAsk(fence('{"questions":"nope"}')), null);
});

test("the real blocks that parsed before still parse the same", () => {
	const b = REAL.valid_ask_blocks;
	assert.deepEqual(parseAsk(fence(b.b1kllbcn7j)).questions, [
		{
			q: "ACC-PINV-2026-00008 already covers this. Still draft the new Purchase Invoice for review?",
			type: "yesno",
			options: ["Draft it anyway", "Leave it, 00008 stands"],
			doctype: "",
		},
	]);
	assert.equal(parseAsk(fence(b.ftofg3mkjj)).questions[0].type, "single");
	assert.deepEqual(parseAsk(fence(b["9rbnkqvrhr"])).questions, [
		{ q: "Supplier invoice number for this bill", type: "text", options: [], doctype: "" },
	]);
});

// ---- optional questions (Aerele-RnD/jarvis-admin-v2#789) -----------------

// The issue's mini-form: email, first name, and a last name the model marked
// optional in its label. Submit stayed disabled until the last name was typed.
const userForm = parseAsk(
	fence(
		'[{"q":"Email address","type":"text"},{"q":"First name","type":"text"},{"q":"Last name (optional)","type":"text"}]'
	)
);

test("a label ending in (optional), optional:true or required:false marks the question optional", () => {
	assert.deepEqual(
		userForm.questions.map((q) => !!q.optional),
		[false, false, true]
	);
	// the label is kept as written (the board and the answer text quote it)
	assert.equal(userForm.questions[2].q, "Last name (optional)");
	const flagged = parseAsk(
		fence(
			'[{"q":"Notes","type":"text","optional":true},{"q":"Ref","type":"text","required":false},' +
				'{"q":"Why?","type":"single","options":["a"],"optional":"yes"},{"q":"Due","type":"date","required":true},' +
				'{"q":"HSN","type":"field","doctype":"Item","fieldname":"gst_hsn_code","optional":true},' +
				'{"q":"Bad ( Optional )","type":"field","doctype":"Item","fieldname":"a b"}]'
		)
	);
	assert.deepEqual(
		flagged.questions.map((q) => !!q.optional),
		[true, true, false, false, true, true]
	);
	// a required question's shape is unchanged (no `optional` key at all)
	assert.equal("optional" in flagged.questions[3], false);
});

test("a blank optional question does not hold Submit back; a blank required one still does", () => {
	assert.equal(isAskReady(userForm, {}, {}), false);
	assert.equal(isAskReady(userForm, { 0: "a@b.c" }, {}), false);
	assert.equal(isAskReady(userForm, { 0: "a@b.c", 1: "Jarvis" }, {}), true);
	assert.equal(isAskReady(userForm, { 0: "a@b.c", 1: "Jarvis", 2: "   " }, {}), true);
	assert.equal(isAskReady(userForm, { 0: "a@b.c", 1: "Jarvis", 2: "User" }, {}), true);
	// every kind of blank counts: multi with no picks, a loading field control
	const kinds = {
		questions: [
			{ q: "Which?", type: "multi", options: ["a"], optional: true },
			{ q: "Item", type: "loading", optional: true },
			{ q: "Go?", type: "yesno", options: [], optional: true },
		],
	};
	assert.equal(isAskReady(kinds, { 0: [] }, {}), true);
});

test("an optional question that IS answered must still be a valid answer", () => {
	const spec = { questions: [{ q: "Qty", type: "number", optional: true }] };
	assert.equal(isAskReady(spec, {}, {}), true);
	assert.equal(isAskReady(spec, { 0: "abc" }, {}), false);
	assert.equal(isAskReady(spec, { 0: "12" }, {}), true);
	// an "Other…" text on an optional choice question is an answer, not a blank
	const choice = { questions: [{ q: "Why?", type: "single", options: ["a"], optional: true }] };
	assert.equal(isAskReady(choice, {}, { 0: "because" }), true);
});

test("a skipped optional question is reported as skipped, a missing required one as no answer", () => {
	assert.equal(
		askAnswerText(userForm, { 0: "a@b.c", 1: "Jarvis" }, {}),
		"Here are my answers:\n1. Email address → a@b.c\n2. First name → Jarvis\n3. Last name (optional) → (skipped)"
	);
	assert.match(askAnswerText(userForm, { 0: "a@b.c" }, {}), /2\. First name → \(no answer\)/);
});

// ---- template questions (a site template's own shape: text, type, choices) ----

test("a template question reads its text from `text` and a number keeps its number type", () => {
	const spec = parseAsk(
		fence('[{"key":"n","text":"How many days?","type":"number","min":1,"max":30,"default":7}]')
	);
	assert.deepEqual(spec, {
		questions: [{ q: "How many days?", type: "number", options: [], doctype: "" }],
	});
	for (const t of ["int", "float", "currency"]) {
		const one = parseAsk(fence(`[{"text":"Amount?","type":"${t}"}]`));
		assert.equal(one.questions[0].type, "number", t);
	}
	// A unit is display only and appears only when given.
	const unit = parseAsk(fence('[{"q":"Reorder level","type":"number","unit":" Nos "}]'));
	assert.equal(unit.questions[0].unit, "Nos");
	assert.ok(!("unit" in spec.questions[0]));
});

test("`text` is read after the other question keys", () => {
	const spec = parseAsk(fence('[{"q":"First","text":"Second","type":"yesno"}]'));
	assert.equal(spec.questions[0].q, "First");
});

test("a choice question is a pick from `choices`; without choices it is a typed answer", () => {
	const spec = parseAsk(
		fence(
			'[{"text":"Which?","type":"choice","choices":["A","B"]},' +
				'{"text":"Free text?","type":"choice"},' +
				'{"text":"Also","type":"single","choices":["X"]}]'
		)
	);
	assert.deepEqual(spec.questions, [
		{ q: "Which?", type: "single", options: ["A", "B"], doctype: "" },
		{ q: "Free text?", type: "text", options: [], doctype: "" },
		{ q: "Also", type: "single", options: ["X"], doctype: "" },
	]);
});

test("`options` wins over `choices` when it is an array", () => {
	const spec = parseAsk(fence('[{"q":"Pick","type":"single","options":["a"],"choices":["b"]}]'));
	assert.deepEqual(spec.questions[0].options, ["a"]);
});

test("the ask a template answer carries parses whole (name first, then each question)", () => {
	const spec = parseAsk(
		fence(
			'[{"q":"What should the new agent be called?","type":"text"},' +
				'{"q":"How many?","type":"text"},{"q":"Send it?","type":"yesno"},' +
				'{"q":"Customer?","type":"link","doctype":"Customer"},' +
				'{"q":"Which?","type":"single","options":["A","B"]}]'
		)
	);
	assert.deepEqual(
		spec.questions.map((q) => q.type),
		["text", "text", "yesno", "link", "single"]
	);
	assert.equal(spec.questions[3].doctype, "Customer");
});

test("a {type:'form', fields:[...]} ask becomes one question per field (owner chat gokevf62ne)", () => {
	const body = JSON.stringify({
		question: "Which items need reorder levels?",
		type: "form",
		fields: [
			{ name: "items", label: "Item codes or names", type: "text" },
			{ name: "reorder_level", label: "Reorder level (qty)", type: "number", unit: "Nos" },
			{ name: "stock_wh", label: "Stock location", type: "link", doctype: "Warehouse" },
			{ name: "due", label: "Due", type: "date" },
			{
				name: "request_type",
				label: "Request type",
				type: "choice",
				options: ["Purchase", "Transfer"],
			},
			{ name: "warehouse" },
		],
	});
	const { questions } = parseAsk(fence(body));
	assert.deepEqual(
		questions.map((q) => [q.q, q.type, q.options]),
		[
			["Item codes or names", "text", []],
			["Reorder level (qty)", "number", []],
			["Stock location", "link", []],
			["Due", "date", []],
			["Request type", "select", ["Purchase", "Transfer"]],
			["Warehouse", "text", []],
		]
	);
	// The form's own question is the card's header; its number keeps the unit and its link the
	// doctype (a Link drawn as a text box would have no record search).
	const { title } = parseAsk(fence(body));
	assert.equal(title, "Which items need reorder levels?");
	assert.equal(questions[1].unit, "Nos");
	assert.equal(questions[2].doctype, "Warehouse");
	// A link field that names no doctype has nothing to search: a typed answer.
	const loose = parseAsk(
		fence('{"type":"form","fields":[{"name":"x","label":"Loose","type":"link"}]}')
	);
	assert.equal(loose.questions[0].type, "text");
});
