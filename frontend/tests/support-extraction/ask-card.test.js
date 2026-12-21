// AskCard, the ONE renderer for the agent's ```jarvis-ask blocks (extracted
// from ChatView so the Dashboards builder pane shows the same cards instead of
// deleting the block into an empty bubble). chatAsk.test.js proves the parsing
// and answer formatting headlessly; this drives the CARDS - picking, toggling,
// the own-answer/pick exclusivity, and what Send finally emits. One single-choice
// question is a one-tap card (a tap on a row sends it, the footer takes an own
// answer); several questions are chips with Send; an answered card folds.
import { expect, test, vi } from "vitest";

// AskCard's link-type questions search records through @/api, whose frappe-ui
// resources chain does not resolve under vitest. Only searchLink is used here.
vi.mock("@/api", () => ({
	searchLink: vi.fn(async () => []),
	getDoctypeFields: vi.fn(),
}));

// frappe-ui does not load under vitest either: a stand-in Select that keeps its
// props and emits like the real one.
vi.mock("frappe-ui", () => ({
	Select: {
		name: "Select",
		props: ["options", "modelValue", "placeholder", "disabled"],
		emits: ["update:modelValue"],
		template: "<div class='fui-select' />",
	},
	LoadingIndicator: { name: "LoadingIndicator", template: "<span class='fui-loading' />" },
	DatePicker: {
		name: "DatePicker",
		props: ["modelValue"],
		template: "<input class='fui-date' />",
	},
	DateTimePicker: {
		name: "DateTimePicker",
		props: ["modelValue"],
		template: "<input class='fui-datetime' />",
	},
	TimePicker: {
		name: "TimePicker",
		props: ["modelValue"],
		template: "<input class='fui-time' />",
	},
}));

import { Select } from "frappe-ui";
import { searchLink, getDoctypeFields } from "@/api";
import { ref } from "vue";
import { flushPromises } from "@vue/test-utils";
import AskCard from "../../src/components/chat/AskCard.vue";
import { parseAsk } from "../../src/lib/chatAsk.js";
import { mountWithPalette } from "./fixtures.js";

const spec = (json) => parseAsk("Lead-in.\n\n```jarvis-ask\n" + json + "\n```");
const CHOICES = spec(
	'[{"q":"Which records?","type":"single","options":["Open","Closed"]},' +
		'{"q":"Send it?","type":"yesno","options":["Approve","Reject"]}]'
);
const findCard = (w) => w.findComponent(AskCard);
const optionNamed = (w, label) =>
	w.findAll("button.jv-ask-opt").find((b) => b.text().includes(label));
const submit = (w) => w.find("button.jv-ask-submit");
// Mount with a host-controlled `busy` (mountWithPalette fixes props at mount).
const mountBusy = (spec) => {
	const busy = ref(true);
	const w = mountWithPalette(AskCard, {
		spec,
		get busy() {
			return busy.value;
		},
	});
	w.busy = busy;
	return w;
};
const fold = (w) => w.find(".jv-ask-done");
const ONE = spec('[{"q":"Which records?","type":"single","options":["Open","Closed"]}]');

test("renders one question block per question, with its options", () => {
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	expect(w.findAll(".jv-ask-q")).toHaveLength(2);
	expect(w.text()).toContain("Which records?");
	// a yesno with two custom labels uses them instead of Yes/No
	expect(w.text()).toContain("Approve");
	expect(w.text()).toContain("Reject");
	expect(w.text()).not.toContain("Yes");
});

test("Send is disabled until every question is answered; the header counts them", async () => {
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	expect(submit(w).attributes("disabled")).toBeDefined();
	expect(w.find(".jv-ask-meta").text()).toBe("0 of 2 answered");

	await optionNamed(w, "Open").trigger("click");
	expect(submit(w).attributes("disabled")).toBeDefined();
	expect(w.find(".jv-ask-meta").text()).toBe("1 of 2 answered");

	await optionNamed(w, "Approve").trigger("click");
	expect(submit(w).attributes("disabled")).toBeUndefined();
	expect(w.find(".jv-ask-meta").text()).toBe("2 of 2 answered");
});

test("Submit emits the formatted answers once", async () => {
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	await submit(w).trigger("click");
	const emitted = findCard(w).emitted("submit");
	expect(emitted).toHaveLength(1);
	expect(emitted[0][0]).toBe(
		"Here are my answers:\n1. Which records? → Open\n2. Send it? → Approve"
	);
});

test("the picks survive Send: the folded line still shows them", async () => {
	// DashboardChatPane.sendText and ChatView.send both return early while a send
	// is in flight. The card must not clear sel/other on Send - the folded line
	// and its opened list read the picks back. (A refused dispatch is covered by
	// the busy tests below.)
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")).toHaveLength(1);
	expect(fold(w).text()).toContain("Answered · Open · Approve");
	await w.find("button.jv-ask-fold").trigger("click");
	expect(w.find(".jv-ask-sumlist").text()).toContain("Which records?");
	expect(w.find(".jv-ask-sumlist").text()).toContain("Approve");
});

test("single-send: once answered, Send is gone and a second dispatch is impossible", async () => {
	// Repeat-click / repeat-Enter is the owner-reported bug: the SAME picks
	// firing a second "submit" is a duplicate answer, not a legitimate resend.
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	await submit(w).trigger("click");
	// the card folded at once (optimistic): the controls are not rendered at all
	expect(submit(w).exists()).toBe(false);
	expect(fold(w).exists()).toBe(true);
	expect(findCard(w).emitted("submit")).toHaveLength(1);

	// a one-tap card: the tapped row is gone too, so a second tap cannot resend
	const one = mountWithPalette(AskCard, { spec: ONE });
	await optionNamed(one, "Open").trigger("click");
	expect(optionNamed(one, "Open")).toBeUndefined();
	expect(findCard(one).emitted("submit")).toHaveLength(1);
});

test("an answered ask stays inert: no controls, the opened list is read-only", async () => {
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	await submit(w).trigger("click");
	// no option can be clicked to change the picks - the buttons do not exist
	expect(optionNamed(w, "Closed")).toBeUndefined();
	await w.find("button.jv-ask-fold").trigger("click");
	expect(w.find(".jv-ask-sumlist").exists()).toBe(true);
	expect(w.findAll("button.jv-ask-opt")).toHaveLength(0);
	expect(submit(w).exists()).toBe(false);
	expect(w.find("button.jv-ask-skip").exists()).toBe(false);
	expect(findCard(w).emitted("submit")).toHaveLength(1);
});

test("busy=true refuses the dispatch (host would swallow it) without locking the card", async () => {
	// The busy window (a send in flight, a turn's tail still running) must not
	// let the card lock on an answer that was never actually accepted - that
	// would strand the user behind an inert "Answered" card with nothing sent.
	const w = mountBusy(CHOICES);
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	expect(submit(w).attributes("disabled")).toBeDefined();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")).toBeUndefined();
	// not locked: still the open card, picks kept, Send still reads as Send
	expect(fold(w).exists()).toBe(false);
	expect(optionNamed(w, "Open").classes()).toContain("on");
	expect(submit(w).text()).toBe("Send");
	// once the host is free, the kept picks go out
	w.busy.value = false;
	await w.vm.$nextTick();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")).toHaveLength(1);

	// a one-tap card: the tap keeps its pick instead of sending into a busy host
	const one = mountWithPalette(AskCard, { spec: ONE, busy: true });
	await optionNamed(one, "Open").trigger("click");
	expect(findCard(one).emitted("submit")).toBeUndefined();
	expect(optionNamed(one, "Open").classes()).toContain("on");
	expect(fold(one).exists()).toBe(false);
});

test("busy=false lets an otherwise-ready ask actually dispatch", async () => {
	const w = mountWithPalette(AskCard, { spec: CHOICES, busy: false });
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	expect(submit(w).attributes("disabled")).toBeUndefined();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")).toHaveLength(1);
});

test("answering closes an open link-search dropdown for good, not just the input", async () => {
	// The dropdown's own buttons had no `answered` gate - only @blur closed it,
	// timing-fragile against a click that lands before the blur does. Focus AND
	// input both call searchLink (empty query, then "acm"), so mock persistently.
	searchLink.mockResolvedValue([{ value: "ACME Corp", description: "Customer" }]);
	const withLink = spec('[{"q":"Which record?","type":"link","doctype":"Customer"}]');
	const w = mountWithPalette(AskCard, { spec: withLink });
	const input = w.find("input.jv-ask-field");
	await input.trigger("focus");
	await input.setValue("acm");
	await vi.waitFor(() => expect(w.findAll(".jv-ask-linkmenu button").length).toBeGreaterThan(0));
	await w.findAll(".jv-ask-linkmenu button")[0].trigger("mousedown");
	expect(w.find(".jv-ask-linkmenu").exists()).toBe(false);
	expect(submit(w).attributes("disabled")).toBeUndefined();
	await submit(w).trigger("click");
	// re-focusing (or any other path) must not resurrect the dropdown once answered
	await input.trigger("focus");
	expect(w.find(".jv-ask-linkmenu").exists()).toBe(false);
});

test("clicking a picked option unpicks it (and disarms Submit)", async () => {
	const w = mountWithPalette(AskCard, { spec: CHOICES });
	await optionNamed(w, "Open").trigger("click");
	await optionNamed(w, "Approve").trigger("click");
	expect(optionNamed(w, "Open").classes()).toContain("on");
	await optionNamed(w, "Open").trigger("click");
	expect(optionNamed(w, "Open").classes()).not.toContain("on");
	expect(submit(w).attributes("disabled")).toBeDefined();
});

test("a one-tap card: an own answer in the footer replaces the pick, never both", async () => {
	// busy keeps a tapped pick on the card, so a pick and typed text can meet.
	const w = mountBusy(ONE);
	await optionNamed(w, "Open").trigger("click");
	expect(optionNamed(w, "Open").classes()).toContain("on");
	await w.find("input.jv-ask-ownin").setValue("only the escalated ones");
	expect(optionNamed(w, "Open").classes()).not.toContain("on");
	w.busy.value = false;
	await w.vm.$nextTick();
	await submit(w).trigger("click");
	// the typed answer replaces the pick - never both
	expect(findCard(w).emitted("submit")[0][0]).toBe(
		"Here are my answers:\n1. Which records? → only the escalated ones"
	);
});

test("a one-tap card: a tap clears typed own-answer text, and Send sends the typed answer", async () => {
	const typed = mountWithPalette(AskCard, { spec: ONE });
	expect(submit(typed).attributes("disabled")).toBeDefined();
	await typed.find("input.jv-ask-ownin").setValue("neither");
	expect(submit(typed).attributes("disabled")).toBeUndefined();
	await submit(typed).trigger("click");
	expect(findCard(typed).emitted("submit")[0][0]).toContain("→ neither");

	const w = mountBusy(ONE);
	await w.find("input.jv-ask-ownin").setValue("neither");
	await optionNamed(w, "Closed").trigger("click");
	expect(w.find("input.jv-ask-ownin").element.value).toBe("");
	w.busy.value = false;
	await w.vm.$nextTick();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toContain("→ Closed");
});

test("multi keeps several picks; there is no own-answer box, Type instead hands over", async () => {
	// By design a several-pick card has no "Other" text: the footer's "Type instead"
	// moves the user to the composer.
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"Which?","type":"multi","options":["a","b","c"]}]'),
	});
	await optionNamed(w, "a").trigger("click");
	await optionNamed(w, "c").trigger("click");
	expect(optionNamed(w, "a").classes()).toContain("on");
	expect(w.find("input.jv-ask-ownin").exists()).toBe(false);
	await w.find("button.jv-ask-typei").trigger("click");
	expect(findCard(w).emitted("typeInstead")).toHaveLength(1);
	expect(findCard(w).emitted("submit")).toBeUndefined();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toBe("Here are my answers:\n1. Which? → a, c");
});

test("an all-field-type ask renders as the compact mini-form", async () => {
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"From","type":"date"},{"q":"Note","type":"text"}]'),
	});
	expect(w.find(".jv-ask").classes()).toContain("jv-ask--form");
	// field questions have no Other box
	expect(w.findAll("input.jv-ask-other")).toHaveLength(0);
	w.findComponent({ name: "DatePicker" }).vm.$emit("update:modelValue", "2026-07-27");
	await w.vm.$nextTick();
	expect(submit(w).attributes("disabled")).toBeDefined();
	await w.find('input[type="text"]').setValue("quarter close");
	expect(submit(w).attributes("disabled")).toBeUndefined();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toBe(
		"Here are my answers:\n1. From → 2026-07-27\n2. Note → quarter close"
	);
});

test("a mixed ask keeps the numbered-list look", () => {
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"From","type":"date"},{"q":"Scope","type":"single","options":["All"]}]'),
	});
	expect(w.find(".jv-ask").classes()).not.toContain("jv-ask--form");
});

test("a select question renders the frappe-ui dropdown and submits the chosen option", async () => {
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"HSN Code","type":"select","options":["84713010","99831"]}]'),
	});
	expect(w.find(".jv-ask").classes()).toContain("jv-ask--form");
	// the frappe-ui Select, not a text box or option buttons
	expect(w.find('input[type="text"]').exists()).toBe(false);
	expect(w.findAll("button.jv-ask-opt")).toHaveLength(0);
	const dd = w.findComponent(Select);
	expect(dd.exists()).toBe(true);
	expect(dd.props("options").map((o) => o.value)).toEqual(["84713010", "99831"]);
	expect(submit(w).attributes("disabled")).toBeDefined();
	dd.vm.$emit("update:modelValue", "99831");
	await w.vm.$nextTick();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toBe("Here are my answers:\n1. HSN Code → 99831");
});

// ---- field: the model names the field, the card draws its real control ------
// Each test uses its own DocType name: the card caches a DocType's field list.
let dtn = 0;
const fieldCard = async (df, { q = "HSN Code", fail = false } = {}) => {
	const doctype = "Doc" + ++dtn;
	if (fail) getDoctypeFields.mockRejectedValueOnce(new Error("no"));
	else
		getDoctypeFields.mockResolvedValueOnce({
			ok: true,
			doctype,
			fields: df ? [{ fieldname: "f", label: "Meta Label", ...df }] : [],
		});
	const w = mountWithPalette(AskCard, {
		spec: spec(JSON.stringify([{ q, type: "field", doctype, fieldname: "f" }])),
	});
	await flushPromises();
	return w;
};

test("field: shows the loading indicator until the meta arrives", async () => {
	getDoctypeFields.mockReturnValueOnce(new Promise(() => {}));
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"X","type":"field","doctype":"Slow","fieldname":"f"}]'),
	});
	await flushPromises();
	expect(w.find(".fui-loading").exists()).toBe(true);
	expect(w.find("input").exists()).toBe(false);
});

test("field: a Select field renders the dropdown with ALL its options", async () => {
	const opts = Array.from({ length: 12 }, (_, i) => "Opt " + i);
	const w = await fieldCard({ fieldtype: "Select", options: "\n" + opts.join("\n") + "\n" });
	const dd = w.findComponent(Select);
	expect(dd.exists()).toBe(true);
	expect(dd.props("options").map((o) => o.value)).toEqual(opts);
	dd.vm.$emit("update:modelValue", "Opt 7");
	await w.vm.$nextTick();
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toBe("Here are my answers:\n1. HSN Code → Opt 7");
});

test("field: a Link field renders the record picker over its DocType", async () => {
	const w = await fieldCard({ fieldtype: "Link", options: "Customer" });
	const input = w.find(".jv-ask-link input");
	expect(input.exists()).toBe(true);
	expect(input.attributes("placeholder")).toContain("Customer");
	await input.trigger("focus");
	expect(searchLink).toHaveBeenLastCalledWith("Customer", "");
});

test("field: Date and Datetime fields render frappe-ui's date pickers (#833)", async () => {
	expect(
		(await fieldCard({ fieldtype: "Date" })).findComponent({ name: "DatePicker" }).exists()
	).toBe(true);
	expect(
		(await fieldCard({ fieldtype: "Datetime" }))
			.findComponent({ name: "DateTimePicker" })
			.exists()
	).toBe(true);
});

test("field: a Check field renders the Yes/No buttons, with no Other box", async () => {
	const w = await fieldCard({ fieldtype: "Check" });
	expect(w.findAll("button.jv-ask-opt").map((b) => b.text())).toEqual(["Yes", "No"]);
	expect(w.find(".jv-ask-other").exists()).toBe(false);
	await optionNamed(w, "Yes").trigger("click");
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toBe("Here are my answers:\n1. HSN Code → Yes");
});

// The card's own field (jarvis-admin-v2#806): a frappe-ui FormControl painted as
// a bare browser input on the chat surface, unlike the date/text/link siblings.
test("field: Int / Float / Currency / Percent render a decimal .jv-ask-field input", async () => {
	for (const fieldtype of ["Int", "Float", "Currency", "Percent"]) {
		const w = await fieldCard({ fieldtype });
		const c = w.find('input[inputmode="decimal"]');
		expect(c.exists(), fieldtype).toBe(true);
		expect(c.classes(), fieldtype).toContain("jv-ask-field");
		await c.setValue("42");
		expect(submit(w).attributes("disabled")).toBeUndefined();
	}
});

test("field: any other fieldtype renders the text input", async () => {
	const w = await fieldCard({ fieldtype: "Data" });
	expect(w.find('input[type="text"]').exists()).toBe(true);
});

test("field: an empty q takes the label from the meta", async () => {
	const w = await fieldCard({ fieldtype: "Data" }, { q: "" });
	expect(w.find(".jv-ask-qt").text()).toContain("Meta Label");
	await w.find('input[type="text"]').setValue("abc");
	await submit(w).trigger("click");
	expect(findCard(w).emitted("submit")[0][0]).toBe("Here are my answers:\n1. Meta Label → abc");
});

test("field: a failed meta fetch falls back to the text input", async () => {
	const w = await fieldCard(null, { fail: true });
	expect(w.find('input[type="text"]').exists()).toBe(true);
	expect(w.find(".fui-loading").exists()).toBe(false);
});

test("field: a field the meta does not list falls back to the text input", async () => {
	const w = await fieldCard(null);
	expect(w.find('input[type="text"]').exists()).toBe(true);
});

test("field: a numeric control rejects non-numbers and accepts numbers", async () => {
	const w = await fieldCard({ fieldtype: "Int" });
	const c = w.find('input[inputmode="decimal"]');
	await c.setValue("abc");
	expect(submit(w).attributes("disabled")).toBeDefined();
	await c.setValue("1,200");
	expect(submit(w).attributes("disabled")).toBeUndefined();
});

test("field: a loading question keeps Submit disabled", async () => {
	getDoctypeFields.mockReturnValueOnce(new Promise(() => {}));
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"X","type":"field","doctype":"Pending","fieldname":"f"}]'),
	});
	await flushPromises();
	expect(submit(w).attributes("disabled")).toBeDefined();
});

test("field: a meta request that never settles falls back to the text input after 8s", async () => {
	vi.useFakeTimers();
	try {
		getDoctypeFields.mockReturnValueOnce(new Promise(() => {}));
		const w = mountWithPalette(AskCard, {
			spec: spec('[{"q":"X","type":"field","doctype":"Hung","fieldname":"f"}]'),
		});
		await flushPromises();
		expect(w.find(".fui-loading").exists()).toBe(true);
		await vi.advanceTimersByTimeAsync(7900);
		expect(w.find(".fui-loading").exists()).toBe(true);
		await vi.advanceTimersByTimeAsync(200);
		await flushPromises();
		expect(w.find(".fui-loading").exists()).toBe(false);
		expect(w.find('input[type="text"]').exists()).toBe(true);
	} finally {
		vi.useRealTimers();
	}
});

test("field: an ok:false or fields-less response is a failure, not a cached success", async () => {
	for (const resp of [{ ok: false, error: "denied" }, { ok: true }, null]) {
		getDoctypeFields.mockReset();
		getDoctypeFields.mockResolvedValueOnce(resp);
		const w = mountWithPalette(AskCard, {
			spec: spec(`[{"q":"X","type":"field","doctype":"Bad${++dtn}","fieldname":"f"}]`),
		});
		await flushPromises();
		expect(w.find(".fui-loading").exists()).toBe(false);
		expect(w.find('input[type="text"]').exists()).toBe(true);
	}
});

test("field: a failed fetch is dropped from the cache so a re-ask retries", async () => {
	getDoctypeFields.mockReset();
	getDoctypeFields.mockRejectedValueOnce(new Error("no"));
	getDoctypeFields.mockResolvedValueOnce({
		ok: true,
		fields: [{ fieldname: "f", label: "L", fieldtype: "Date" }],
	});
	const s = spec('[{"q":"X","type":"field","doctype":"Retry","fieldname":"f"}]');
	const w = mountWithPalette(AskCard, { spec: s });
	await flushPromises();
	expect(w.find('input[type="text"]').exists()).toBe(true);
	expect(getDoctypeFields).toHaveBeenCalledTimes(1);
});

test("field: a blank q with no usable meta label shows the humanized fieldname", async () => {
	const doctype = "Doc" + ++dtn;
	getDoctypeFields.mockRejectedValueOnce(new Error("no"));
	const w = mountWithPalette(AskCard, {
		spec: spec(JSON.stringify([{ type: "field", doctype, fieldname: "custom_gstin_2" }])),
	});
	await flushPromises();
	expect(w.find(".jv-ask-qt").text()).toContain("Gstin 2");
	expect(w.find(".jv-ask-qt").text()).not.toContain("custom_");
});

test("field: a bad identifier renders as a text question instead of vanishing", () => {
	const w = mountWithPalette(AskCard, {
		spec: spec('[{"q":"Your GSTIN","type":"field","doctype":"Item","fieldname":"a b"}]'),
	});
	expect(w.find(".jv-ask-qt").text()).toContain("Your GSTIN");
	expect(w.find('input[type="text"]').exists()).toBe(true);
});
