import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import Message from "@/components/chat/Message.vue";

// A reply a restart cut off shows what it wrote, then its error card (#notice). The steps box
// (#above-body) stays above the body either way.
describe("Message notice slot", () => {
	const order = (noticeAfterBody) => {
		const w = mount(Message, {
			props: { variant: "row", html: "<p>partial answer</p>", noticeAfterBody },
			slots: {
				"above-body": "<div>steps box</div>",
				notice: "<div>error card</div>",
			},
		});
		const text = w.text();
		const at = (s) => text.indexOf(s);
		expect(w.findAll(".jv-md-body")).toHaveLength(1);
		expect(text.split("error card")).toHaveLength(2);
		const out = ["steps box", "partial answer", "error card"].sort((a, b) => at(a) - at(b));
		w.unmount();
		return out;
	};

	it("shows the notice above the body by default", () => {
		expect(order(false)).toEqual(["steps box", "error card", "partial answer"]);
	});

	it("shows the notice after the body when asked, steps box still first", () => {
		expect(order(true)).toEqual(["steps box", "partial answer", "error card"]);
	});
});
