import { describe, it, expect } from "vitest";
import { highlightLines } from "@/lib/codeHighlight";

describe("highlightLines", () => {
	it("keeps markup inside code as text, in strings, comments and plain code", () => {
		const html = highlightLines(
			'x = "<script>alert(1)</script>"  # <img src=x onerror=1>\n<b>y</b> & z',
			"python"
		).join("\n");
		expect(html).not.toMatch(/<script|<img|<b>/);
		expect(html).toContain("&lt;script&gt;");
		expect(html).toContain("&lt;img src=x onerror=1&gt;");
		// the only tags are our own spans
		expect(html.replace(/<\/?span( class="jv-tk-(kw|str|com|fn)")?>/g, "")).not.toContain("<");
	});

	it("gives an unknown language escaped plain text, one entry per line", () => {
		expect(highlightLines("a <b>\nc", "cobol")).toEqual(["a &lt;b&gt;", "c"]);
	});

	it("colours keyword, string, comment and the name after def", () => {
		const [line] = highlightLines('def total(x):  # sum', "python");
		expect(line).toContain('<span class="jv-tk-kw">def</span>');
		expect(line).toContain('<span class="jv-tk-fn">total</span>');
		expect(line).toContain('<span class="jv-tk-com"># sum</span>');
	});

	it("keeps a triple-quoted string running across lines, closed per line", () => {
		const lines = highlightLines('s = """one\ntwo"""\nreturn s', "python");
		expect(lines).toHaveLength(3);
		expect(lines[0]).toContain('<span class="jv-tk-str">&quot;&quot;&quot;one</span>');
		expect(lines[1]).toBe('<span class="jv-tk-str">two&quot;&quot;&quot;</span>');
		expect(lines[2]).toContain('<span class="jv-tk-kw">return</span>');
	});

	it("does not read a # inside a string as a comment", () => {
		const [line] = highlightLines('url = "a#b"', "python");
		expect(line).not.toContain("jv-tk-com");
	});
});
