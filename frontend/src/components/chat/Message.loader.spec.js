import { afterEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { nextTick } from "vue";
import Message from "@/components/chat/Message.vue";

// C-20: loader and reply reveal.
const slots = {
	avatar: "<i class='t-av'>face</i>",
	"box-head": "<div class='t-head'>Worked 5s</div>",
	"above-body": "<div class='t-card'>approval card</div>",
};
const base = { variant: "row", boxed: true };

afterEach(() => {
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

function reducedMotion(on) {
	vi.stubGlobal("matchMedia", (q) => ({
		matches: on && q.includes("reduce"),
		addEventListener() {},
		removeEventListener() {},
	}));
}

describe("Message loader row", () => {
	// Break: the working turn paints dots, a step list or a Worked row beside the mark.
	it("shows exactly one row, the avatar and one word, and nothing else", () => {
		const w = mount(Message, { props: { ...base, working: true, word: "Thinking" }, slots });
		expect(w.findAll(".jv-live-row")).toHaveLength(1);
		expect(w.findAll(".t-av")).toHaveLength(1);
		expect(w.find(".jv-live-word").text()).toBe("Thinking");
		expect(w.find(".jv-steps-dots").exists()).toBe(false);
		expect(w.find(".jv-steps-row").exists()).toBe(false);
		expect(w.text()).not.toContain("Worked");
	});

	// Break: streamed tokens paint before run:end.
	it("paints no reply text while working, even when html is passed", () => {
		const w = mount(Message, {
			props: { ...base, working: true, html: "<p>partial words</p>" },
			slots,
		});
		expect(w.text()).not.toContain("partial words");
		expect(w.find(".jv-md-body").exists()).toBe(false);
	});

	// Break: a card that needs the user waits for run:end.
	it("renders an approval or ask card at once, mid-turn, under the loader row", () => {
		const w = mount(Message, { props: { ...base, working: true }, slots });
		expect(w.find(".t-card").exists()).toBe(true);
		expect(w.find(".jv-live-row").exists()).toBe(true);
	});

	// Break: the reply pops in over the loader, or the loader vanishes with no fade.
	it("fades the loader out for 0.14s, then the whole reply in with the reveal class", async () => {
		vi.useFakeTimers();
		const w = mount(Message, { props: { ...base, working: true, html: "" }, slots });
		await w.setProps({ working: false, html: "<p>the whole answer</p>" });
		await nextTick();
		expect(w.find(".jv-live-row").classes()).toContain("jv-live-out");
		expect(w.find(".jv-md-body").exists()).toBe(false);
		vi.advanceTimersByTime(140);
		await nextTick();
		expect(w.find(".jv-live-row").exists()).toBe(false);
		const body = w.find(".jv-md-body");
		expect(body.text()).toContain("the whole answer");
		expect(body.classes()).toContain("jv-reveal");
	});

	// Break: the copy and thumbs icons show before the text has finished appearing.
	it("holds the action icons until the reveal ends", async () => {
		vi.useFakeTimers();
		const w = mount(Message, { props: { ...base, working: true, html: "" }, slots });
		await w.setProps({ working: false, html: "<p>the whole answer</p>" });
		expect(w.find(".jv-amsg").classes()).toContain("jv-settling");
		vi.advanceTimersByTime(140);
		await nextTick();
		expect(w.find(".jv-amsg").classes()).toContain("jv-settling");
		await w.find(".jv-md-body").trigger("animationend", { animationName: "jv-reveal-abc" });
		expect(w.find(".jv-amsg").classes()).not.toContain("jv-settling");
	});

	// Break: the sweep mask stays on the reply after it played (selection and hover look wrong),
	// or an animation inside the reply ends the sweep early.
	it("drops the reveal class when its own sweep ends, not on a child's animation", async () => {
		vi.useFakeTimers();
		const w = mount(Message, { props: { ...base, working: true, html: "" }, slots });
		await w.setProps({
			working: false,
			html: "<p>the whole answer</p><span class='kid'>x</span>",
		});
		vi.advanceTimersByTime(300);
		await nextTick();
		const body = w.find(".jv-md-body");
		const kid = body.find(".kid").element;
		const childEnd = new Event("animationend", { bubbles: true });
		childEnd.animationName = "jv-reveal-abc123";
		kid.dispatchEvent(childEnd);
		await nextTick();
		expect(w.find(".jv-md-body").classes()).toContain("jv-reveal");
		const ownEnd = new Event("animationend", { bubbles: true });
		ownEnd.animationName = "jv-reveal-abc123";
		body.element.dispatchEvent(ownEnd);
		await nextTick();
		expect(w.find(".jv-md-body").classes()).not.toContain("jv-reveal");
	});

	// Break: a step word is swapped before it was readable, or the old word is removed
	// before the new one fades in (a slide or a gap instead of a cross-fade).
	it("keeps each word 2s, drops the words in between, and overlaps old and new", async () => {
		vi.useFakeTimers();
		const w = mount(Message, { props: { ...base, working: true, word: "Thinking" }, slots });
		await w.setProps({ word: "Reading" });
		await w.setProps({ word: "Checking totals" });
		expect(w.find(".jv-live-word").text()).toBe("Thinking");
		vi.advanceTimersByTime(2000);
		await nextTick();
		const words = w.findAll(".jv-live-word").map((x) => x.text());
		expect(words).toContain("Checking totals");
		expect(words).not.toContain("Reading");
	});

	// Break: opening an old chat fades every reply in.
	it("shows a reply that never worked with no animation", () => {
		const w = mount(Message, { props: { ...base, html: "<p>old reply</p>" }, slots });
		expect(w.find(".jv-md-body").classes()).not.toContain("jv-reveal");
	});

	// Break: a finished reply keeps an avatar and indents its text.
	it("shows no avatar next to a finished reply", () => {
		const w = mount(Message, { props: { ...base, html: "<p>done</p>" }, slots });
		expect(w.find(".t-av").exists()).toBe(false);
		expect(w.find(".jv-live-row").exists()).toBe(false);
	});

	// Break: motion survives prefers-reduced-motion.
	it("drops the shimmer and the reveal under reduced motion", async () => {
		reducedMotion(true);
		const w = mount(Message, { props: { ...base, working: true, word: "Thinking" }, slots });
		await nextTick();
		expect(w.find(".jv-live-shimmer").exists()).toBe(false);
		await w.setProps({ working: false, html: "<p>answer</p>" });
		await nextTick();
		// No fade-out wait either: the reply is there at once, without the reveal class.
		expect(w.find(".jv-live-row").exists()).toBe(false);
		expect(w.find(".jv-md-body").classes()).not.toContain("jv-reveal");
	});

	it("shimmers the word when motion is allowed", async () => {
		reducedMotion(false);
		const w = mount(Message, { props: { ...base, working: true, word: "Thinking" }, slots });
		await nextTick();
		expect(w.find(".jv-live-word").classes()).toContain("jv-live-shimmer");
	});
});
