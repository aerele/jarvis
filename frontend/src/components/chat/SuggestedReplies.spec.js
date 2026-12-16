// The user's likely next messages under the latest reply (jarvis.chat.suggest_replies).
import { afterEach, describe, expect, test, vi } from "vitest";
import { mount } from "@vue/test-utils";
import fs from "fs";
import path from "path";
import SuggestedReplies from "./SuggestedReplies.vue";

const replies = ["Show the missing dates", "Create the timesheets", "Only the last 30 days"];
const sfc = fs.readFileSync(path.resolve(__dirname, "SuggestedReplies.vue"), "utf8");

describe("SuggestedReplies", () => {
	afterEach(() => {
		vi.useRealTimers();
		delete window.matchMedia;
	});

	// Break: a tap only ticks the chip (the old two-step) or sends other text than the chip's.
	test("one tap sends that chip's exact text, with no pick state or Send button", async () => {
		const w = mount(SuggestedReplies, { props: { replies } });
		const chips = w.findAll(".jv-followup");
		expect(chips.map((c) => c.text())).toEqual(replies);
		expect(w.find(".jv-followup-send").exists()).toBe(false);
		await chips[1].trigger("click");
		expect(w.emitted("send")).toEqual([["Create the timesheets"]]);
		expect(w.emitted("pick")).toBeUndefined();
		for (const c of chips) {
			expect(c.attributes("role")).toBeUndefined();
			expect(c.attributes("aria-checked")).toBeUndefined();
			expect(c.classes()).not.toContain("on");
		}
	});

	// Break: a screen reader hears the bare text and not that the chip sends it.
	test("each chip is named Send: <text>", () => {
		const w = mount(SuggestedReplies, { props: { replies } });
		expect(w.findAll(".jv-followup").map((c) => c.attributes("aria-label"))).toEqual(
			replies.map((r) => "Send: " + r)
		);
	});

	// Break: a chip is tappable while the chat is busy, sending a second turn.
	test("nothing is sent while disabled", async () => {
		const w = mount(SuggestedReplies, { props: { replies, disabled: true } });
		await w.findAll(".jv-followup")[0].trigger("click");
		expect(w.emitted("send")).toBeUndefined();
	});

	// Break: the chips arrive under a finger that was going elsewhere and send by accident.
	test("on a touch screen a tap in the first 400ms is ignored", async () => {
		vi.useFakeTimers();
		window.matchMedia = () => ({ matches: true });
		const w = mount(SuggestedReplies, { props: { replies } });
		await w.findAll(".jv-followup")[0].trigger("click");
		expect(w.emitted("send")).toBeUndefined();
		vi.advanceTimersByTime(450);
		await w.findAll(".jv-followup")[0].trigger("click");
		expect(w.emitted("send")).toEqual([["Show the missing dates"]]);
	});

	// Break: the fade slides, runs the wrong length, or ignores prefers-reduced-motion.
	test("fades in 0.6s with opacity and blur only, and not at all under reduced motion", () => {
		expect(sfc).toMatch(/animation: jv-followup-in 0\.6s cubic-bezier\(0\.2, 0\.6, 0\.2, 1\)/);
		const kf = sfc.match(/@keyframes jv-followup-in \{[\s\S]*?\n\}/)[0];
		expect(kf).toContain("filter: blur(4px)");
		expect(kf).not.toContain("translate");
		expect(sfc).toMatch(
			/@media \(prefers-reduced-motion: reduce\) \{\s*\.jv-followup-wrap \{\s*animation: none;/
		);
	});

	// Break: the up-arrow is always on, or hover and focus differ.
	test("the arrow shows on hover and keyboard focus only", () => {
		expect(sfc).toMatch(/\.jv-followup-arrow \{\s*display: none;/);
		expect(sfc).toMatch(
			/\.jv-followup:hover:not\(:disabled\) \.jv-followup-arrow,\s*\.jv-followup:focus-visible \.jv-followup-arrow \{\s*display: block;/
		);
	});
});

describe("ChatView placement", () => {
	const chat = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
	// Break: the chips sit between the reply text and its actions, or lock the composer again.
	test("chips render after the reply action row, and the composer is never locked by them", () => {
		expect(chat.indexOf("<ReplyActionRow")).toBeGreaterThan(0);
		expect(chat.indexOf("<SuggestedReplies")).toBeGreaterThan(chat.indexOf("<ReplyActionRow"));
		expect(chat).not.toContain("chosenSuggestion");
		expect(chat).not.toContain('@pick="chosenSuggestion');
	});
});
