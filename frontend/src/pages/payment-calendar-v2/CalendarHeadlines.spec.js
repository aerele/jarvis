import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import CalendarHeadlines from "./CalendarHeadlines.vue";
import CalendarBanners from "./CalendarBanners.vue";

const format = { money: () => "", date: () => "", count: (value) => String(value) };

function renderHeadlines(overview) {
	return mount(CalendarHeadlines, {
		props: { overview, book: null, ym: "2026-12", basis: "grand", format },
	});
}

function renderBanners(overview) {
	return mount(CalendarBanners, {
		props: { overview, books: [], context: null, view: "due", basis: "gross", format },
	});
}

function countPhrase(text, phrase) {
	return text.split(phrase).length - 1;
}

function preparingCards(wrapper) {
	return wrapper.findAll(".pcal2-headline-card").filter((card) => {
		const pill = card.find(".pcal2-metric-state");
		return pill.exists() && pill.text() === "Preparing";
	});
}

describe("Calendar headlines preparing card (AC7, AC13)", () => {
	// Rev 3: the card value no longer carries the phrase (AC12); it shows the same
	// placeholder the calculating state uses instead (AC13). The rev 2 assertion that
	// the value text equals "Preparing outstanding amounts…" is replaced below.
	it("AC13: shows the Preparing badge and the calculating placeholder, stays unavailable, no note", () => {
		const wrapper = renderHeadlines({ state: "preparing" });
		const cards = preparingCards(wrapper);
		expect(cards).toHaveLength(2);
		for (const card of cards) {
			expect(card.attributes("data-state")).toBe("unavailable");
			expect(card.get(".pcal2-headline-value").text()).toBe("");
			expect(card.get(".pcal2-headline-value .pcal2-skeleton-mark").exists()).toBe(true);
			expect(card.find(".pcal2-headline-note").exists()).toBe(false);
		}
		expect(wrapper.text()).not.toContain("Preparing outstanding amounts…");
		expect(wrapper.text()).not.toContain("Calculating outstanding amounts.");
	});
});

describe("Calendar page preparing state: phrase appears once (AC12)", () => {
	it("AC12: 'Preparing outstanding amounts…' appears exactly once, in the banner", () => {
		const overview = { state: "preparing", job: { queued: true } };
		const banners = renderBanners(overview);
		const headlines = renderHeadlines(overview);
		expect(countPhrase(banners.text(), "Preparing outstanding amounts…")).toBe(1);
		expect(countPhrase(headlines.text(), "Preparing outstanding amounts…")).toBe(0);
	});
});
