vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import TerminalResult from "./TerminalResult.vue";
import SharedToolActivity from "./SharedToolActivity.vue";
import { terminalCopyText, terminalFromRow } from "../../lib/terminalResult.js";

vi.mock("@/api/chatSharing", () => ({ getSharedToolDetail: vi.fn() }));
import { getSharedToolDetail } from "@/api/chatSharing";

const shell = (data, args = { command: "bench run-tests" }) => ({
	tool_name: "computer_shell",
	tool_args: JSON.stringify(args),
	tool_result: JSON.stringify({ ok: true, data }),
});
const many = (n) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join("\n");

describe("TerminalResult", () => {
	it("shows the exit pill, the command after a $, and stderr in the error colour", () => {
		const w = mount(TerminalResult, {
			props: { row: shell({ exit_code: 1, stdout: "ran 6", stderr: "FAIL: x" }) },
		});
		expect(w.find(".jv-tr-pill").text()).toBe("Exit 1");
		expect(w.find(".jv-tr-pill").attributes("data-tone")).toBe("bad");
		const lines = w.findAll(".jv-tr-line");
		expect(lines[0].text()).toBe("$ bench run-tests");
		expect(lines[1].classes()).not.toContain("jv-tr-err");
		expect(lines[2].classes()).toContain("jv-tr-err");
	});

	it("draws no pill without an exit code, and a green one for exit 0", () => {
		expect(
			mount(TerminalResult, { props: { row: shell({ stdout: "x" }) } })
				.find(".jv-tr-pill")
				.exists()
		).toBe(false);
		const ok = mount(TerminalResult, { props: { row: shell({ exit_code: 0, stdout: "x" }) } });
		expect(ok.find(".jv-tr-pill").attributes("data-tone")).toBe("ok");
	});

	it("keeps the last 15 lines of a long log until Show all", async () => {
		const w = mount(TerminalResult, {
			props: { row: shell({ exit_code: 0, stdout: many(30) }) },
		});
		const text = () => w.findAll(".jv-tr-line").map((l) => l.text());
		expect(text()).toHaveLength(16); // command + 15
		expect(text().at(-1)).toBe("line 30");
		expect(text()).not.toContain("line 1");
		await w
			.findAll("button")
			.find((b) => b.text().includes("Show all 30"))
			.trigger("click");
		expect(text()).toHaveLength(31);
	});

	it("copies the command without the $ prompt", () => {
		const term = terminalFromRow(shell({ exit_code: 0, stdout: "ok" }));
		expect(terminalCopyText(term)).toBe("bench run-tests\nok");
	});
});

describe("a shared computer_shell row", () => {
	beforeEach(() => getSharedToolDetail.mockReset());
	it("loads the whole row on expand and then shows the terminal block", async () => {
		getSharedToolDetail.mockResolvedValue({
			tool_args: JSON.stringify({ command: "ls" }),
			tool_result: JSON.stringify({ ok: true, data: { exit_code: 0, stdout: "a" } }),
		});
		const w = mount(SharedToolActivity, {
			props: {
				message: { name: "m1", tool_name: "computer_shell", tool_result_compact: 1 },
			},
		});
		await w.find("button").trigger("click");
		await flushPromises();
		expect(getSharedToolDetail).toHaveBeenCalledWith("m1");
		expect(w.find(".jv-tr-pill").text()).toBe("Exit 0");
	});
});
