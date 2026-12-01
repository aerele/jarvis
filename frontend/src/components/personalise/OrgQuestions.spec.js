import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * Personalise > questions from the organisation: shows only open questions an
 * admin rule or a reviewer asked, renders nothing without any, and Answer /
 * Not now drop the question from the list.
 */

vi.mock("frappe-ui", () => ({
	Button: {
		name: "Button",
		props: ["label", "variant", "loading", "disabled"],
		emits: ["click"],
		template: `<button class="stub-button" :disabled="disabled" @click="$emit('click', $event)">{{ label }}</button>`,
	},
	FormControl: {
		name: "FormControl",
		props: ["modelValue", "type", "rows", "placeholder"],
		emits: ["update:modelValue"],
		template: `<textarea class="stub-input" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	toast: { error: vi.fn(), success: vi.fn() },
}));
vi.mock("@/lib/errors", () => ({ errHtml: (e) => String(e) }));

const api = vi.hoisted(() => ({
	listQuestionsPage: vi.fn(),
	answerQuestion: vi.fn(),
	ignoreQuestion: vi.fn(),
}));
vi.mock("@/api/personalise", () => api);

import OrgQuestions from "./OrgQuestions.vue";

const Q = {
	name: "Q-1",
	question: "Which warehouse do you ship from?",
	origin: "From your organisation",
};

function btn(w, text) {
	return w.findAll("button").find((b) => b.text() === text);
}

async function mounted(rows) {
	api.listQuestionsPage.mockResolvedValue({ rows });
	const w = mount(OrgQuestions);
	await flushPromises();
	return w;
}

describe("OrgQuestions", () => {
	beforeEach(() => vi.clearAllMocks());

	it("asks only for open organisation and reviewer questions", async () => {
		await mounted([]);
		expect(api.listQuestionsPage).toHaveBeenCalledWith(
			expect.objectContaining({
				status: "Unanswered",
				origins: "From your organisation,From your reviewer",
			})
		);
	});

	it("renders nothing without questions", async () => {
		const w = await mounted([]);
		expect(w.find("section").exists()).toBe(false);
	});

	it("answers a question and drops it", async () => {
		api.answerQuestion.mockResolvedValue({ ok: true });
		const w = await mounted([Q]);
		expect(w.text()).toContain(Q.question);
		await w.find("textarea").setValue("  Main store  ");
		await btn(w, "Answer").trigger("click");
		await flushPromises();
		expect(api.answerQuestion).toHaveBeenCalledWith({ name: "Q-1", text: "Main store" });
		expect(w.find("section").exists()).toBe(false);
	});

	it("Not now sets the question aside", async () => {
		api.ignoreQuestion.mockResolvedValue({ ok: true });
		const w = await mounted([Q]);
		await btn(w, "Not now").trigger("click");
		await flushPromises();
		expect(api.ignoreQuestion).toHaveBeenCalledWith("Q-1");
		expect(w.find("section").exists()).toBe(false);
	});
});
