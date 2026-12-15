import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import Composer from "@/components/chat/Composer.vue";

describe("Composer colours", () => {
	it("Stop is the theme red, never the agent colour, even in an accent composer", () => {
		const w = mount(Composer, { props: { modelValue: "", busy: true, accent: true } });
		const style = w.get(".jv-stopbtn").attributes("style");
		expect(style).toContain("var(--red)");
		expect(style).not.toContain("agent");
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
