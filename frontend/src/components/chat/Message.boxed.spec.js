import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import Message from "@/components/chat/Message.vue";

// Chat option C: the steps line and the text share one grey box; a card, an error or the metabar
// that the reply slots in must sit outside it, or it would be grey on grey inside the reply.
describe("Message boxed reply", () => {
	const slots = {
		"box-head": "<div class='t-head'>Worked 5s</div>",
		notice: "<div class='t-notice'>error card</div>",
		"above-body": "<div class='t-above'>export card</div>",
		"below-body": "<div class='t-below'>draft card</div>",
	};

	// C-20 changed this on purpose: a finished reply has no steps line, so the box holds only the
	// text; a card, an error or the metabar still sit outside it.
	it("keeps the text in the box, no steps line, and every card outside it", () => {
		const w = mount(Message, {
			props: { variant: "row", boxed: true, html: "<p>answer</p>" },
			slots,
		});
		const box = w.find(".jv-reply-box");
		expect(box.find(".t-head").exists()).toBe(false);
		expect(box.text()).toContain("answer");
		for (const cls of [".t-notice", ".t-above", ".t-below"]) {
			expect(w.find(cls).exists()).toBe(true);
			expect(box.find(cls).exists()).toBe(false);
		}
	});

	it("draws no box for a reply with neither text nor a steps line", () => {
		const w = mount(Message, {
			props: { variant: "row", boxed: true, html: "" },
			slots,
		});
		expect(w.find(".jv-reply-box").exists()).toBe(false);
		expect(w.find(".t-notice").exists()).toBe(true);
	});

	it("a settled reply with steps but no text shows the steps line plain, with no box", () => {
		const w = mount(Message, {
			props: { variant: "row", boxed: true, boxHead: true, plainHead: true, html: "" },
			slots,
		});
		expect(w.find(".jv-reply-box").exists()).toBe(false);
		expect(w.find(".jv-reply-plain .t-head").exists()).toBe(true);
	});

	it("is unchanged for the support row (not boxed)", () => {
		const w = mount(Message, { props: { variant: "row", html: "<p>hi</p>" }, slots });
		expect(w.find(".jv-reply-box").exists()).toBe(false);
	});
});
