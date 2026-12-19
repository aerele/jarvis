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

describe("StepMatch templates", () => {
	const many = [1, 2, 3, 4, 5].map((n) => ({ template: `t${n}`, title: `Job ${n}` }));

	it("lists the top three and links to all of them", async () => {
		const w = mount(StepMatch, {
			props: { setup: {}, offers: { agents: [], templates: many } },
		});
		expect(w.findAll("[data-choice='template']")).toHaveLength(3);
		await w.find("[data-browse-templates]").trigger("click");
		expect(w.emitted("browse")).toHaveLength(1);
	});

	it("keeps a template picked elsewhere on the list, even from further down", () => {
		const w = mount(StepMatch, {
			props: { setup: { template: "t5" }, offers: { agents: [], templates: many } },
		});
		const titles = w.findAll("[data-choice='template']").map((b) => b.text());
		expect(titles).toHaveLength(4);
		expect(titles.some((t) => t.includes("Job 5"))).toBe(true);
	});
});
