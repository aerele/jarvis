import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	markChatAnswer: vi.fn(),
	markTest: vi.fn(),
	correctChatAnswer: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentTryChips from "./AgentTryChips.vue";
import AgentAnswerVerdict from "./AgentAnswerVerdict.vue";
import AgentDraftSection from "./AgentDraftSection.vue";

const tests = (...v) => v.map((verdict, i) => ({ question: `Q${i}?`, expect: "a", verdict }));
const agent = (t, extra = {}) => ({
	name: "UA-1",
	agent_name: "Bot",
	is_owner: true,
	draft: true,
	needs_practice: false,
	practice_passed: true,
	tests: t,
	...extra,
});

describe("Try asking chips", () => {
	it("a click sends the question; asked and marked questions have no chip", async () => {
		const messages = [
			{ role: "user", content: "Q1?" },
			{ role: "assistant", content: "x" },
		];
		const w = mount(AgentTryChips, {
			props: { agent: agent(tests("right", "", "")), messages },
		});
		const chips = w.findAll("[data-try-chip]");
		expect(chips.map((c) => c.text())).toEqual(["Q2?"]);
		await chips[0].trigger("click");
		expect(w.emitted("send")[0]).toEqual(["Q2?"]);
	});

	it("shows at most 3 chips, as the card says Try 3 questions", () => {
		const w = mount(AgentTryChips, { props: { agent: agent(tests("", "", "", "")) } });
		expect(w.findAll("[data-try-chip]")).toHaveLength(3);
	});

	it("shows chips for an unpractised draft, none for a live agent", () => {
		const unpractised = agent(tests("", "", ""), {
			needs_practice: true,
			practice_passed: false,
		});
		expect(
			mount(AgentTryChips, { props: { agent: unpractised } }).findAll("[data-try-chip]")
		).toHaveLength(3);
		const live = agent(tests("", "", ""), { draft: false });
		expect(
			mount(AgentTryChips, { props: { agent: live } })
				.find("[data-try-chips]")
				.exists()
		).toBe(false);
	});
});

describe("Right / Wrong under an answer", () => {
	beforeEach(() => vi.clearAllMocks());

	it("an unmarked answer to a test question has the box; Right marks it and the card counts it", async () => {
		const a = agent(tests("", "", ""));
		const w = mount(AgentAnswerVerdict, { props: { agent: a, question: "Q0?", last: false } });
		expect(w.find("[data-verdict-box]").text()).toContain("Is this answer right?");
		api.markChatAnswer.mockResolvedValue(agent(tests("right", "", "")));
		await w.find("[data-mark-right]").trigger("click");
		await flushPromises();
		expect(api.markChatAnswer).toHaveBeenCalledWith("UA-1", "Q0?", "right");
		const fresh = w.emitted("updated")[0][0];
		// the parent hands the new agent back: the box becomes a pill and the checklist moves
		await w.setProps({ agent: fresh });
		expect(w.find("[data-verdict-box]").exists()).toBe(false);
		expect(w.find("[data-verdict-pill]").attributes("data-verdict")).toBe("right");
		expect(w.text()).toContain("Marked right");
		const card = mount(AgentDraftSection, { props: { agent: fresh } });
		expect(card.find("[data-step=try]").text()).toContain("1 of 3 right");
	});

	it("after go live the marked answers keep a read-only pill", async () => {
		const live = agent(tests("right", "wrong", ""), { draft: false });
		const w = mount(AgentAnswerVerdict, {
			props: { agent: live, question: "Q0?", last: true },
		});
		expect(w.find("[data-verdict-pill]").attributes("data-verdict")).toBe("right");
		await w.find("[data-verdict-pill]").trigger("click");
		expect(api.markTest).not.toHaveBeenCalled();
		// an unmarked answer of a live agent gets nothing
		const plain = mount(AgentAnswerVerdict, {
			props: { agent: live, question: "Q2?", last: true },
		});
		expect(plain.find("[data-answer-verdict]").exists()).toBe(false);
	});

	it("a wrong mark is a red pill; a click on it clears the mark", async () => {
		const a = agent(tests("wrong", "", ""));
		const w = mount(AgentAnswerVerdict, { props: { agent: a, question: "Q0?", last: false } });
		expect(w.find("[data-verdict-pill]").attributes("data-verdict")).toBe("wrong");
		expect(w.text()).toContain("Marked wrong");
		api.markTest.mockResolvedValue(agent(tests("", "", "")));
		await w.find("[data-verdict-pill]").trigger("click");
		await flushPromises();
		expect(api.markTest).toHaveBeenCalledWith("UA-1", 0, "");
	});

	it("a wrong answer asks what it should do, saves it as a rule, then offers Ask again", async () => {
		const a = agent(tests("wrong", "", ""));
		const w = mount(AgentAnswerVerdict, { props: { agent: a, question: "Q0?", last: true } });
		const input = w.find("[data-fix-box] input");
		expect(w.find("[data-fix-save]").attributes("disabled")).toBeDefined();
		await input.setValue("  Use the due date.  ");
		// the server adds the rule and clears the mark
		api.correctChatAnswer.mockResolvedValue(agent(tests("", "", "")));
		await w.find("[data-fix-box]").trigger("submit");
		await flushPromises();
		expect(api.correctChatAnswer).toHaveBeenCalledWith("UA-1", "Q0?", "Use the due date.");
		await w.setProps({ agent: w.emitted("updated")[0][0] });
		// this answer is not judged again: no Right / Wrong box, no fix box
		expect(w.find("[data-verdict-box]").exists()).toBe(false);
		expect(w.find("[data-fix-box]").exists()).toBe(false);
		expect(w.find("[data-fix-saved]").text()).toContain("Rule saved");
		// Ask again waits while the agent catches up with the new rule
		await w.setProps({ waiting: true });
		expect(w.find("[data-ask-again]").attributes("disabled")).toBeDefined();
		await w.setProps({ waiting: false });
		await w.find("[data-ask-again]").trigger("click");
		expect(w.emitted("ask")[0]).toEqual(["Q0?"]);
	});

	it("a refused rule keeps the text and the wrong mark; a live agent has no fix box", async () => {
		const a = agent(tests("wrong", "", ""));
		const w = mount(AgentAnswerVerdict, { props: { agent: a, question: "Q0?", last: true } });
		await w.find("[data-fix-box] input").setValue("Too long a rule");
		api.correctChatAnswer.mockRejectedValue(new Error("The instructions are too long."));
		await w.find("[data-fix-box]").trigger("submit");
		await flushPromises();
		expect(w.find("[data-fix-saved]").exists()).toBe(false);
		expect(w.find("[data-fix-box] input").element.value).toBe("Too long a rule");
		const live = mount(AgentAnswerVerdict, {
			props: { agent: agent(tests("wrong", "", ""), { draft: false }), question: "Q0?" },
		});
		expect(live.find("[data-fix-box]").exists()).toBe(false);
	});

	it("a free-typed question gets the box on the latest answer only, and is stored by its text", async () => {
		const a = agent(tests("", "", ""));
		const old = mount(AgentAnswerVerdict, {
			props: { agent: a, question: "Mine?", last: false },
		});
		expect(old.find("[data-answer-verdict]").exists()).toBe(false);
		const w = mount(AgentAnswerVerdict, {
			props: { agent: a, question: "Mine?", last: true },
		});
		api.markChatAnswer.mockResolvedValue(a);
		await w.find("[data-mark-wrong]").trigger("click");
		expect(api.markChatAnswer).toHaveBeenCalledWith("UA-1", "Mine?", "wrong");
	});

	it("a free-typed question gets the box even when the agent already has five tests", () => {
		const full = agent(tests("", "", "", "", ""));
		const w = mount(AgentAnswerVerdict, {
			props: { agent: full, question: "Sixth?", last: true },
		});
		expect(w.find("[data-verdict-box]").exists()).toBe(true);
	});

	it("a long typed question finds its stored mark by its first 300 characters", () => {
		const long = `Tell me   about ${"x".repeat(400)}`;
		const stored = `Tell me about ${"x".repeat(400)}`.slice(0, 300);
		const a = agent([{ question: stored, expect: "Marked in the chat", verdict: "wrong" }]);
		const w = mount(AgentAnswerVerdict, { props: { agent: a, question: long, last: true } });
		expect(w.find("[data-verdict-pill]").attributes("data-verdict")).toBe("wrong");
	});

	it("has the box for an unpractised draft, nothing for a live agent", () => {
		const box = (a) =>
			mount(AgentAnswerVerdict, { props: { agent: a, question: "Q0?", last: true } });
		const unpractised = agent(tests("", "", ""), {
			needs_practice: true,
			practice_passed: false,
		});
		expect(box(unpractised).find("[data-verdict-box]").exists()).toBe(true);
		const live = agent(tests("", "", ""), { draft: false });
		expect(box(live).find("[data-answer-verdict]").exists()).toBe(false);
	});
});
