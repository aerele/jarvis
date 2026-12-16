import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import Composer from "@/components/chat/Composer.vue";

describe("Composer colours", () => {
	it("Stop is a calm text-colour square the size of Send, never red or the agent colour (C-17 A)", () => {
		const w = mount(Composer, { props: { modelValue: "", busy: true, accent: true } });
		const stop = w.get(".jv-stopbtn");
		const style = stop.attributes("style");
		expect(style).toContain("var(--text)");
		expect(style).toContain("width: 32px");
		expect(style).not.toContain("var(--red)");
		expect(style).not.toContain("agent");
		expect(stop.text()).toBe("");
		expect(stop.attributes("aria-label")).toBe("Stop generating");
	});

	it("an accent composer takes its border and Send from the --agent-* tokens", () => {
		const w = mount(Composer, { props: { modelValue: "hi", accent: true } });
		const box = w.get(".jv-composer");
		expect(box.classes()).toContain("jv-composer--accent");
		expect(box.attributes("style")).toContain("var(--agent-line, var(--border))");
		const send = w.get(".jv-sendbtn");
		expect(send.attributes("style")).toContain("var(--agent-accent, var(--cta))");
		expect(send.get("svg").attributes("stroke")).toBe("var(--agent-on-accent, var(--cta-fg))");
	});

	it("without the tokens the Send keeps its neutral fallback (the support page)", () => {
		const w = mount(Composer, { props: { modelValue: "hi" } });
		expect(w.get(".jv-composer").classes()).not.toContain("jv-composer--accent");
	});
});
