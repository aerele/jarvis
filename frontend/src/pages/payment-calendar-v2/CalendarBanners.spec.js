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
		expect(bannerStrongs(wrapper)).toContain("Calculating…");
		expect(wrapper.text()).not.toMatch(/waiting/i);
	});

	it("AC1: shows the progress percent for a running job", () => {
		const wrapper = render({ state: "calculating", job: { queued: false, progress: 42 } });
		expect(bannerStrongs(wrapper)).toContain("Calculating… 42%");
	});

	it("AC2: shows the preparing text alone for a queued preparing job", () => {
		const wrapper = render({ state: "preparing", job: { queued: true } });
		expect(bannerStrongs(wrapper)).toContain("Preparing outstanding amounts…");
		expect(wrapper.text()).not.toMatch(/waiting/i);
	});
});
