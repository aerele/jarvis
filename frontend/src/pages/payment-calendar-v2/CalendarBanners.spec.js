import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import CalendarBanners from "./CalendarBanners.vue";

const format = { count: (value) => String(value) };

function render(overview) {
	return mount(CalendarBanners, {
		props: {
			overview,
			books: [],
			context: null,
			view: "due",
			basis: "gross",
			format,
		},
	});
}

function bannerStrongs(wrapper) {
	return wrapper.findAll(".pcal2-banner strong").map((node) => node.text());
}

describe("Calendar banners job text (AC1, AC2)", () => {
	it("AC1: shows a queued job's text alone, with no 'waiting'", () => {
		const wrapper = render({ state: "calculating", job: { queued: true } });
		expect(bannerStrongs(wrapper)).toContain("Calculating totals…");
		expect(wrapper.text()).not.toMatch(/waiting/i);
	});

	it("AC1: shows the progress percent for a running job", () => {
		const wrapper = render({ state: "calculating", job: { queued: false, progress: 42 } });
		expect(bannerStrongs(wrapper)).toContain("Calculating totals… 42%");
	});

	it("AC2: shows the preparing text alone for a queued preparing job", () => {
		const wrapper = render({ state: "preparing", job: { queued: true } });
		expect(bannerStrongs(wrapper)).toContain("Preparing outstanding amounts…");
		expect(wrapper.text()).not.toMatch(/waiting/i);
	});
});

describe("Calendar banners job text, no second sentence (AC8, AC9)", () => {
	it("AC9: calculating queued banner shows only 'Calculating totals…', no second sentence", () => {
		const wrapper = render({ state: "calculating", job: { queued: true } });
		expect(wrapper.get(".pcal2-banner p").element.textContent).toBe("Calculating totals…");
		expect(wrapper.text()).not.toContain("Calculating totals for permitted records.");
	});

	it("AC9: calculating running banner shows the percent with no second sentence", () => {
		const wrapper = render({ state: "calculating", job: { queued: false, progress: 42 } });
		expect(wrapper.get(".pcal2-banner p").element.textContent).toBe("Calculating totals… 42%");
		expect(wrapper.text()).not.toContain("Calculating totals for permitted records.");
	});

	it("AC8: preparing queued banner shows only 'Preparing outstanding amounts…', no second sentence", () => {
		const wrapper = render({ state: "preparing", job: { queued: true } });
		expect(wrapper.get(".pcal2-banner p").element.textContent).toBe(
			"Preparing outstanding amounts…"
		);
		expect(wrapper.text()).not.toContain("Outstanding amounts are being calculated.");
	});
});
