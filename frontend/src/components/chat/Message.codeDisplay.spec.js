import { describe, it, expect, vi, afterEach } from "vitest";
import { nextTick } from "vue";
import { mount } from "@vue/test-utils";
import Message from "@/components/chat/Message.vue";
import { renderMarkdown } from "@/markdown";

const render = (src) => renderMarkdown(src, { copyCode: true });
const lines = (n) => Array.from({ length: n }, (_, i) => `row ${i + 1}`).join("\n");
const mountRow = (html, props = {}) =>
	mount(Message, { props: { variant: "row", html, ...props }, attachTo: document.body });

describe("code block collapse", () => {
	afterEach(() => vi.unstubAllGlobals());

	it("collapses a settled block of more than 24 lines, and never while the turn is running", async () => {
		const html = render("```\n" + lines(30) + "\n```");
		const settled = mountRow(html);
		const block = settled.get(".jv-md-codeblock");
		expect(block.attributes("data-collapsed")).toBe("head");
		expect(settled.get(".jv-code-more-label").text()).toBe("Show all 30 lines");
		expect(settled.get(".jv-code-morebar").element.hidden).toBe(false);
		settled.unmount();

		const running = mountRow(html, { working: true });
		// the loader row owns the turn; the body only exists once it ends
		expect(running.find('[data-collapsed]').exists()).toBe(false);
		await running.setProps({ working: false });
		await nextTick();
		expect(running.get(".jv-md-codeblock").attributes("data-collapsed")).toBe("head");
		running.unmount();

		const short = mountRow(render("```\n" + lines(24) + "\n```"));
		expect(short.find("[data-collapsed]").exists()).toBe(false);
		short.unmount();
	});

	it("leaves an unfinished block uncollapsed", () => {
		const w = mountRow(render("```\n" + lines(40)));
		expect(w.get(".jv-md-codeblock").attributes("data-collapsed")).toBeUndefined();
		expect(w.get(".jv-code-morebar").element.hidden).toBe(true);
		w.unmount();
	});

	it("expanded and wrap survive the body being replaced by new streamed text", async () => {
		const first = "```python a.py\n" + lines(30) + "\n```\n\n```\n" + "x".repeat(95) + "\n```";
		const w = mountRow(render(first));
		await w.get(".jv-code-more").trigger("click");
		await w.findAll(".jv-code-wrap").at(-1).trigger("click");
		const [a, b] = w.findAll(".jv-md-codeblock");
		expect(a.attributes("data-collapsed")).toBeUndefined();
		expect(a.get(".jv-code-more-label").text()).toBe("Show less");
		expect(b.attributes("data-wrap")).toBe("1");

		// more text arrives: v-html swaps every node
		await w.setProps({ html: render(first + "\n\nAnd one more paragraph.") });
		await nextTick();
		const [a2, b2] = w.findAll(".jv-md-codeblock");
		expect(a2.element).not.toBe(a.element);
		expect(a2.attributes("data-collapsed")).toBeUndefined();
		expect(a2.get(".jv-code-more-label").text()).toBe("Show less");
		expect(b2.attributes("data-wrap")).toBe("1");
		expect(b2.get(".jv-code-wrap").attributes("aria-pressed")).toBe("true");
		w.unmount();
	});
});

describe("code block Copy", () => {
	function stubClipboard() {
		const writeText = vi.fn().mockResolvedValue(undefined);
		vi.stubGlobal("navigator", { clipboard: { writeText } });
		vi.stubGlobal("isSecureContext", true);
		return writeText;
	}
	afterEach(() => vi.unstubAllGlobals());

	it("copies all lines of a collapsed block", async () => {
		const writeText = stubClipboard();
		const src = lines(30);
		const w = mountRow(render("```text\n" + src + "\n```"));
		expect(w.get(".jv-md-codeblock").attributes("data-collapsed")).toBe("head");
		await w.get(".jv-code-copy").trigger("click");
		await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith(src));
		w.unmount();
	});

	it("leaves the $ prompt of a terminal block out", async () => {
		const writeText = stubClipboard();
		const w = mountRow(render("```console\n$ bench migrate\nMigrating...\n$ echo $HOME\n```"));
		await w.get(".jv-code-copy").trigger("click");
		await vi.waitFor(() =>
			expect(writeText).toHaveBeenCalledWith("bench migrate\nMigrating...\necho $HOME")
		);
		w.unmount();
	});

	it("does nothing on a block whose fence has not closed yet", async () => {
		const writeText = stubClipboard();
		const w = mountRow(render("```python\nx = 1"));
		await w.get(".jv-code-copy").trigger("click");
		expect(writeText).not.toHaveBeenCalled();
		expect(w.emitted("code-copy")).toBeUndefined();
		w.unmount();
	});
});
