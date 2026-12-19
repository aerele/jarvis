import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("../frappeUiStubs.js")).stubs);
vi.mock("@/components/VoiceRecorder.vue", () => ({ default: { template: "<span />" } }));
import StepDay from "./StepDay.vue";

const part = (extra) => ({
	work_part: "WP-1",
	included: true,
	title: "Purchase Invoice",
	doctype: "Purchase Invoice",
	evidence: { made: 0 },
	transitions: [],
	...extra,
});

describe("StepDay", () => {
	it("tells a part from her words apart from one from her activity, and has no Update the list button", () => {
		const parts = [
			part({ source: "words" }),
			part({
				work_part: "WP-2",
				title: "Sales Invoice",
				doctype: "Sales Invoice",
				source: "activity",
				evidence: { made: 12 },
			}),
		];
		const w = mount(StepDay, { props: { setup: { parts, day_text: "" } } });
		expect(w.find("[data-part='Purchase Invoice'] [data-from-words]").exists()).toBe(true);
		expect(w.find("[data-part='Sales Invoice'] [data-from-words]").exists()).toBe(false);
		expect(w.find("[data-part='Sales Invoice']").text()).toContain("12 in 90 days");
		expect(w.find("[data-propose]").exists()).toBe(false);
	});

	it("shows Updating while the list is being made", () => {
		const w = mount(StepDay, {
			props: { setup: { parts: [], day_text: "" }, updating: true },
		});
		expect(w.find("[data-updating]").text()).toContain("Updating");
	});
});
