import { describe, it, expect } from "vitest";
import { renderMarkdown } from "@/markdown";

const dom = (html) => {
	const box = document.createElement("div");
	box.innerHTML = html;
	return box;
};
const render = (src) => dom(renderMarkdown(src, { copyCode: true }));

describe("fence info string", () => {
	it("reads a path after the language and shows it in the header", () => {
		const block = render("```python jarvis/money/overdue.py\nx = 1\ny = 2\n```").querySelector(
			".jv-md-codeblock"
		);
		expect(block).not.toBeNull();
		expect(block.querySelector(".jv-code-dir").textContent).toBe("jarvis/money/");
		expect(block.querySelector(".jv-code-file").textContent).toBe("overdue.py");
		expect(block.querySelector(".jv-code-lang").textContent).toBe("python");
		expect(block.dataset.numbered).toBe("1");
	});

	it('reads title="path"; inline triple-backtick code is still not a fence', () => {
		const a = render('```js title="src/a-b.js"\nlet x\n```');
		expect(a.querySelector(".jv-code-file").textContent).toBe("a-b.js");
		const inline = render("```js code```");
		expect(inline.querySelector(".jv-md-codeblock")).toBeNull();
	});

	it("a one-line block has no line numbers; a snippet with no path shows its language on the left", () => {
		const block = render("```bash\nls -la\n```").querySelector(".jv-md-codeblock");
		expect(block.dataset.numbered).toBeUndefined();
		expect(block.querySelector(".jv-code-left .jv-code-lang").textContent).toBe("bash");
		expect(block.querySelector(".jv-code-copy")).not.toBeNull();
	});
});

describe("diff and terminal blocks", () => {
	const diff = [
		"```diff",
		"--- a/app/x.py",
		"+++ b/app/x.py",
		"@@ -5,3 +5,4 @@ def f():",
		" keep",
		"-old",
		"+new one",
		"+new two",
		" tail",
		"```",
	].join("\n");

	it("numbers old and new columns from the @@ header and takes the path from +++", () => {
		const block = render(diff).querySelector(".jv-md-codeblock");
		expect(block.querySelector(".jv-code-file").textContent).toBe("x.py");
		const rows = [...block.querySelectorAll(".jv-l")].filter(
			(r) => !r.classList.contains("jv-df-meta") && !r.classList.contains("jv-df-hunk")
		);
		const nums = rows.map((r) => [...r.querySelectorAll(".jv-dn")].map((n) => n.dataset.n));
		expect(nums).toEqual([
			["5", "5"], // context
			["6", ""], // removed
			["", "6"], // added
			["", "7"], // added
			["7", "8"], // context
		]);
		expect(rows[1].classList.contains("jv-df-del")).toBe(true);
		expect(rows[2].classList.contains("jv-df-add")).toBe(true);
	});

	it("keeps the whole patch in the block text, so Copy gives a valid diff", () => {
		const text = render(diff).querySelector("pre code").textContent;
		expect(text).toBe(diff.split("\n").slice(1, -1).join("\n"));
	});

	it("a console block gets a Terminal header and wraps each $ prompt", () => {
		const block = render("```console\n$ bench migrate\nDone\n```").querySelector(
			".jv-md-codeblock"
		);
		expect(block.querySelector(".jv-code-term").textContent).toContain("Terminal");
		expect(block.querySelector(".jv-code-lang")).toBeNull();
		expect(block.querySelectorAll(".jv-tp")).toHaveLength(1);
		expect(block.dataset.numbered).toBeUndefined();
	});
});

describe("collapse and streaming markers", () => {
	const long = (n) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join("\n");
	it("marks a block for collapse only above 24 lines; terminal keeps the tail", () => {
		expect(render("```\n" + long(24) + "\n```").querySelector("[data-collapse]")).toBeNull();
		expect(
			render("```\n" + long(25) + "\n```").querySelector(".jv-md-codeblock").dataset.collapse
		).toBe("head");
		expect(
			render("```console\n" + long(30) + "\n```").querySelector(".jv-md-codeblock").dataset
				.collapse
		).toBe("tail");
	});

	it("an unclosed fence is an open block with a caret and a disabled Copy", () => {
		const block = render("```python\nx = 1").querySelector(".jv-md-codeblock");
		expect(block.dataset.open).toBe("1");
		expect(block.querySelector(".jv-code-caret")).not.toBeNull();
		expect(block.querySelector(".jv-code-copy").getAttribute("aria-disabled")).toBe("true");
		const closed = render("```python\nx = 1\n```").querySelector(".jv-md-codeblock");
		expect(closed.dataset.open).toBeUndefined();
		expect(closed.querySelector(".jv-code-copy").getAttribute("aria-disabled")).toBeNull();
	});

	it("only offers Wrap when a line is long", () => {
		expect(render("```\nshort\n```").querySelector(".jv-code-wrap")).toBeNull();
		expect(
			render("```\n" + "x".repeat(90) + "\n```").querySelector(".jv-code-wrap")
		).not.toBeNull();
	});
});

describe("file and GitHub chips", () => {
	const html = (src) => renderMarkdown(src, { copyCode: true, recordNames: true });

	it("a file name with a line number becomes a chip; a field name stays plain code", () => {
		const box = dom(html("See `overdue.py:12`, `src/lib/x.js` and `outstanding_amount`."));
		const chips = [...box.querySelectorAll(".jv-fchip")];
		expect(chips.map((c) => c.textContent)).toEqual(["overdue.py:12", "x.js"]);
		expect(chips[0].querySelector(".jv-fchip-line").textContent).toBe(":12");
		expect(chips[1].getAttribute("title")).toBe("src/lib/x.js");
		const plain = box.querySelector("code:not(.jv-fchip), .jv-md-name");
		expect(plain.textContent).toBe("outstanding_amount");
	});

	it("chips are off where the view does not handle code blocks", () => {
		expect(renderMarkdown("`overdue.py:12`")).not.toContain("jv-fchip");
	});

	it("a GitHub pull request link, markdown or bare, shows as 'owner/repo #n' and keeps its href", () => {
		const url = "https://github.com/aerele/jarvis/pull/2871";
		for (const src of [`[the fix](${url})`, `Opened ${url}.`]) {
			const a = dom(html(src)).querySelector("a.jv-ghchip");
			expect(a.textContent).toBe("aerele/jarvis #2871");
			expect(a.getAttribute("href")).toBe(url);
			expect(a.getAttribute("target")).toBe("_blank");
			expect(a.getAttribute("rel")).toBe("noopener");
		}
	});

	it("a GitHub blob link becomes a file chip with the line", () => {
		const url = "https://github.com/aerele/jarvis/blob/develop/jarvis/money/overdue.py#L12";
		const a = dom(html(`[code](${url})`)).querySelector("a.jv-fchip");
		expect(a.textContent).toBe("overdue.py:12");
		expect(a.getAttribute("href")).toBe(url);
	});

	it("any other link is left alone", () => {
		const box = dom(
			html("[docs](https://github.com/aerele/jarvis) and [x](https://example.com/pull/1)")
		);
		expect(box.querySelector(".jv-ghchip, .jv-fchip")).toBeNull();
		expect(box.querySelectorAll("a.jv-md-link")).toHaveLength(2);
	});
});
