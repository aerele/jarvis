import fs from "fs";
import path from "path";
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ReplySteps from "./ReplySteps.vue";

const items = [
	{ key: "n", kind: "note", text: "First I will read it." },
	{
		key: "t1",
		kind: "tool",
		label: "Looking up records",
		icon: "db",
		state: "ok",
		openable: true,
		open: false,
	},
	{
		key: "t2",
		kind: "tool",
		label: "GitHub could not push",
		icon: "git",
		state: "err",
		openable: true,
		open: true,
	},
];
const line = { text: "Worked 42 s \u00b7 6 steps", failed: 1, expandable: true };
const mountIt = (props) =>
	mount(ReplySteps, {
		props: { line, items, ...props },
		slots: { detail: "<i class='t-detail'>d</i>" },
	});

describe("ReplySteps", () => {
	// Break: the folded line shows no count or time, or the failed dot is lost.
	it("folded: one line with time, count and the failed dot, no rows", () => {
		const w = mountIt({ open: false });
		expect(w.text()).toContain("Worked 42 s \u00b7 6 steps");
		expect(w.find("[data-failed]").text()).toContain("1 failed");
		expect(w.find("[data-steps-list]").exists()).toBe(false);
		expect(w.find("button").attributes("aria-expanded")).toBe("false");
	});
	it("a click on the line asks the host to open it", async () => {
		const w = mountIt({ open: false });
		await w.find("button").trigger("click");
		expect(w.emitted("toggle")).toHaveLength(1);
	});
	// Break: opening shows no steps, or a closed step already holds its details.
	it("open: the steps in order, details only under the opened step", () => {
		const w = mountIt({ open: true });
		const text = w.find("[data-steps-list]").text();
		expect(text.indexOf("First I will read it.")).toBeLessThan(
			text.indexOf("Looking up records")
		);
		expect(w.findAll(".t-detail")).toHaveLength(1);
	});
	it("a step row asks the host to open its details", async () => {
		const w = mountIt({ open: true });
		await w.findAll(".jv-rs-row")[0].trigger("click");
		expect(w.emitted("toggle-item")[0][0].key).toBe("t1");
	});
	it("a line with no steps to open is plain text, not a button", () => {
		const w = mountIt({ line: { text: "Worked 3 s", failed: 0, expandable: false } });
		expect(w.find("button").exists()).toBe(false);
	});
});

describe("ChatView wiring (K9)", () => {
	const src = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
	// Break: the step list is built for every reply on every render, or its details load before a click.
	it("builds the list only while the line is open, and loads details through toggleTool", () => {
		expect(src).toContain("isActivityOpen(m.name) ? replyItemsFor(m) : []");
		expect(src).toContain('@toggle-item="toggleTool($event.key)"');
		expect(src).toContain("plainStepLabel(");
	});
});
