import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("../frappeUiStubs.js")).stubs);
import StepMatch from "./StepMatch.vue";

const tpl = { template: "tpl-1", title: "Bills helper" };

describe("StepMatch start choice", () => {
	it("picks blank by itself when blank is the only start, so Next opens", () => {
		const w = mount(StepMatch, {
			props: { setup: {}, offers: { agents: [], templates: [] } },
		});
		expect(w.emitted("choose")).toEqual([[""]]);
		expect(w.find("[data-choice='blank']").attributes("aria-checked")).toBe("true");
	});

	it("shows nothing picked until she picks, when there is more than one start", () => {
		const w = mount(StepMatch, {
			props: { setup: {}, offers: { agents: [], templates: [tpl] } },
		});
		expect(w.emitted("choose")).toBeUndefined();
		expect(w.findAll("[aria-checked='true']")).toHaveLength(0);
	});
});
