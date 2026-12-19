import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// The Agents screen for a normal user: no tool names, no tool picker, no internal ids, no em or
// en dashes, never the runtime's product name. Reads the real files, so a later edit cannot slip one in.
// Built in two parts so this file does not itself carry the word it guards against.
const RUNTIME = "open" + "claw";
const dir = "src/pages/agents/components";
const files = [
	...fs
		.readdirSync(dir)
		.filter((f) => f.endsWith(".vue"))
		.map((f) => path.join(dir, f)),
	"src/pages/agents/AgentsHome.vue",
	"src/pages/agents/AgentThreadFrame.vue",
	"src/pages/agents/MyAgentsTab.vue",
	"src/components/chat/AgentGreeting.vue",
];
const template = (f) => {
	const src = fs.readFileSync(f, "utf8");
	return src.slice(0, src.indexOf("<script"));
};

describe("Agents screen copy", () => {
	it("no em or en dash and no runtime product name in any of its files", () => {
		for (const f of files) {
			const src = fs.readFileSync(f, "utf8");
			expect(src, f).not.toMatch(/[\u2013\u2014]/);
			expect(src.toLowerCase(), f).not.toContain(RUNTIME);
		}
	});

	it("no tool picker, tool search or tool list is imported or rendered", () => {
		for (const f of files) {
			const src = fs.readFileSync(f, "utf8");
			expect(src, f).not.toMatch(
				/ToolPicker|listPickableTools|ConnectorActions|SkillsForPick/
			);
		}
		expect(fs.existsSync("src/pages/agents/UserAgentToolPicker.vue")).toBe(false);
		expect(fs.existsSync("src/pages/agents/UserAgentDialog.vue")).toBe(false);
	});

	it("the word tool does not appear in anything a person reads", () => {
		for (const f of files) {
			const visible = template(f)
				.replace(/<!--[\s\S]*?-->/g, "")
				.replace(/<[^>]+>/g, (tag) =>
					/(label|title|placeholder|message)=/.test(tag) ? tag : ""
				);
			expect(visible.replace(/Tooltip|tooltip/g, ""), f).not.toMatch(/\btools?\b/i);
		}
	});

	it("no agent screen shows raw ids: the agent row is never a label", () => {
		for (const f of files) {
			const t = template(f);
			expect(t, f).not.toMatch(
				/\{\{\s*(agent\.name|a\.name|row\.name|agent\.agent_id)\s*\}\}/
			);
		}
	});
});
