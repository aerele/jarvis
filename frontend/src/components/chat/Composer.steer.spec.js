import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import Composer from "@/components/chat/Composer.vue";

describe("Composer while a reply runs", () => {
	it("shows Stop alone when the box is empty", () => {
		const w = mount(Composer, { props: { modelValue: "", busy: true, canSteer: false } });
		expect(w.find(".jv-stopbtn").exists()).toBe(true);
		expect(w.find(".jv-sendbtn").exists()).toBe(false);
	});

	it("shows Send next to Stop once there is text, and Send submits", async () => {
		const w = mount(Composer, { props: { modelValue: "more", busy: true, canSteer: true } });
		expect(w.find(".jv-stopbtn").exists()).toBe(true);
		const send = w.get(".jv-sendbtn");
		expect(send.attributes("disabled")).toBeUndefined();
		await send.trigger("click");
		expect(w.emitted("submit")).toHaveLength(1);
		await w.get(".jv-stopbtn").trigger("click");
		expect(w.emitted("stop")).toHaveLength(1);
	});
});
