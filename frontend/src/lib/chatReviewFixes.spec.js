import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { renderMarkdown } from "../markdown";
import { linkifyDocs } from "./docLinkify";
import { toolItem, userItem, skillItem, sectionAt } from "./mentionMenu";

const refs = { "SINV-0001": "Sales Invoice" };
const re = /(?<![\w&-])(SINV-0001)(?![\w-])/g;
const chat = (md) => linkifyDocs(renderMarkdown(md, { recordNames: true }), refs, re);
const css = (f) => readFileSync(new URL(f, import.meta.url), "utf8");

describe("R1 inline code names", () => {
	it("a known record in backticks becomes the record link, no code chip", () => {
		const h = chat("See `SINV-0001` now");
		expect(h).toContain('class="jv-doclink"');
		expect(h).toContain("/app/sales-invoice/SINV-0001");
		expect(h).not.toContain("<code");
	});
	it("an email or unknown party name in backticks is plain text", () => {
		const h = chat("Mail `a@b.com` about `Acme Traders`");
		expect(h).toContain("Mail a@b.com about Acme Traders");
		expect(h).not.toContain("<code");
		expect(h).not.toContain("jv-doclink");
	});
	it("code with = or () or a field path stays code", () => {
		for (const c of ["a = 1", "foo(x)", "doc.grand_total", "get_list", "a + b"]) {
			expect(chat("x `" + c + "` y")).toContain('<code class="jv-md-code">');
		}
	});
	it("fenced blocks are unchanged", () => {
		const md = "```\nSINV-0001\n```";
		expect(renderMarkdown(md, { recordNames: true })).toBe(renderMarkdown(md));
	});
	it("other pages (no recordNames) keep the code chip", () => {
		expect(renderMarkdown("`ls`")).toContain("<code");
	});
});

describe("R3 menus", () => {
	it("tool row: plain label, help line, same id, no TOOL tag", () => {
		const it = toolItem({ name: "add_comment", description: "On any record. More text." });
		expect(it).toMatchObject({
			value: "add_comment",
			label: "Adding a comment",
			help: "On any record",
		});
		expect(toolItem("get_list").label).toBe("Looking up records");
		expect(toolItem("zz_new_tool").label).toBe("Zz new tool");
	});
	it("server menu row: its label and help show, the inserted id stays the tool name", () => {
		const it = toolItem({
			name: "add_comment",
			label: "Add a comment",
			help: "On any record",
		});
		expect(it).toMatchObject({
			value: "add_comment",
			label: "Add a comment",
			help: "On any record",
		});
		// A row with no label (older endpoint shape) keeps today's wording.
		expect(toolItem({ name: "add_comment" }).label).toBe("Adding a comment");
	});
	it("headings appear once per kind, sentence case", () => {
		const items = [toolItem("a_b"), toolItem("c_d"), { sub: "doctype", value: "X" }];
		expect([0, 1, 2].map((i) => sectionAt(items, i))).toEqual(["Actions", "", "DocTypes"]);
	});
	it("skill label is humanised and id kept", () => {
		expect(skillItem({ skill_name: "month_end" })).toMatchObject({
			value: "month_end",
			label: "Month end",
		});
	});
	it("user row: name first, email second, value is the email", () => {
		expect(userItem({ value: "a@b.com", description: "Asha Rao" })).toMatchObject({
			value: "a@b.com",
			label: "Asha Rao",
			help: "a@b.com",
		});
		expect(userItem({ value: "a@b.com" }).help).toBe("");
	});
	it("template has no uppercase tag", () => {
		expect(css("../views/ChatView.vue")).not.toMatch(/\{\{ it\.sub \}\}/);
	});
});

describe("R4 placeholder", () => {
	const src = css("../views/ChatView.vue");
	it("Jarvis chat is just Ask <brand>; agent chat is Ask <name>…", () => {
		expect(src).toContain("`Ask ${brand.agentName}`");
		expect(src).toContain("`Ask ${agentThread.agentName}…`");
		expect(src).not.toContain("@ to mention a user");
	});
});

describe("R2 spacing", () => {
	const chatCss = css("../views/ChatView.vue");
	it("thread gap 16; whatever follows a reply with a hover row adds 16 (= 32 from its last line)", () => {
		expect(chatCss).toMatch(/flex-direction: column;\s*gap: 16px;/);
		expect(chatCss).toMatch(
			/> \.jv-amsg:has\(\.jv-metabar:not\(:empty\)\) \+ \* \{\s*margin-top: 16px;/
		);
	});
	it("the reply's hover row overlays under it (26px row fits inside the 32px) and is reachable by focus", () => {
		expect(chatCss).toMatch(
			/\.jv-metabar \{\s*position: absolute;\s*left: 0;\s*top: 100%;\s*margin-top: 0;[^}]*pointer-events: none;/
		);
		expect(chatCss).toMatch(/\.jv-amsg:focus-within \.jv-metabar \{\s*pointer-events: auto;/);
		expect(css("../components/chat/Message.vue")).toMatch(
			/\.jv-amsg \{\s*position: relative;/
		);
	});
	it("a user message's hover row overlays instead of taking height", () => {
		expect(css("../components/chat/Message.vue")).toMatch(
			/\.jv-umsg > \.jv-msgbar \{\s*position: absolute;\s*top: 100%;/
		);
	});
});

describe("R3 menu rows are left-aligned", () => {
	it("the row beats .jv-menuitem's centring and aligns start", () => {
		expect(css("../views/ChatView.vue")).toMatch(
			/\.jv-menuitem\.jv-mn-item \{\s*flex-direction: column;\s*align-items: flex-start;\s*justify-content: flex-start;\s*text-align: left;/
		);
	});
});

describe("R1 names with a company abbreviation", () => {
	it("known ones link, unknown ones are plain, arithmetic stays code", () => {
		const r = { "Cash - ATD": "Account" };
		const re2 = /(?<![\w&-])(Cash - ATD)(?![\w-])/g;
		const h = linkifyDocs(
			renderMarkdown("`Cash - ATD` and `Demo Bank Account - ATD` and `a - b`", {
				recordNames: true,
			}),
			r,
			re2
		);
		expect(h).toContain("/app/account/Cash%20-%20ATD");
		expect(h).toContain("and Demo Bank Account - ATD and");
		expect(h).toContain('<code class="jv-md-code">a - b</code>');
		expect(renderMarkdown("`Stores (Main) - ATD`", { recordNames: true })).not.toContain(
			"<code"
		);
		expect(renderMarkdown("`f(x) - Y`", { recordNames: true })).toContain("<code");
	});
});
