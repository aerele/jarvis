import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
import AgentAbilityChoice from "./AgentAbilityChoice.vue";

const mountChoice = (props = {}) =>
	mount(AgentAbilityChoice, { props: { modelValue: "read", ...props } });

describe("AgentAbilityChoice", () => {
	it("offers exactly two options in plain words", () => {
		const w = mountChoice();
		const labels = w.findAll("button").map((b) => b.attributes("data-label"));
		expect(labels).toEqual(["Read only", "Can make changes"]);
	});

	it("marks the chosen one and emits the other on click", async () => {
		const w = mountChoice();
		expect(w.find("[data-ability='read']").attributes("aria-pressed")).toBe("true");
		await w.find("[data-ability='change']").trigger("click");
		expect(w.emitted("update:modelValue")[0]).toEqual(["change"]);
	});

	it("explains the chosen option when the agent has no lines of its own", () => {
		expect(
			mountChoice()
				.findAll("[data-ability-lines] li")
				.map((l) => l.text())
		).toEqual(["Reads records and runs reports"]);
		const change = mountChoice({ modelValue: "change" }).findAll("[data-ability-lines] li");
		expect(change.length).toBe(3);
		expect(change.at(-1).text()).toBe("Asks you before it changes anything");
		expect(change.map((l) => l.text())).toContain(
			"Creates, updates, deletes, submits and cancels records"
		);
	});

	it("shows the agent's own plain lines under the choice", () => {
		const w = mountChoice({ abilities: ["Reads invoices", "Adds comments"] });
		expect(w.findAll("[data-ability-lines] li").map((l) => l.text())).toEqual([
			"Reads invoices",
			"Adds comments",
		]);
	});

	it("a custom set shows a Custom Badge and one line, and both options stay selectable", async () => {
		const w = mountChoice({ modelValue: "custom" });
		expect(w.find(".badge").text()).toBe("Custom");
		expect(w.text()).toContain("This agent has a custom set of abilities.");
		expect(w.find("[data-ability='read']").attributes("aria-pressed")).toBe("false");
		await w.find("[data-ability='change']").trigger("click");
		expect(w.emitted("update:modelValue")[0]).toEqual(["change"]);
	});

	it("can be locked", () => {
		const w = mountChoice({ disabled: true });
		expect(w.find("[data-ability='change']").attributes("disabled")).toBeDefined();
	});
});
