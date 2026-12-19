import { describe, it, expect } from "vitest";
import { canLines } from "./templateCan";

describe("canLines", () => {
	it("never lets a raw tool name through, and drops the plumbing tools", () => {
		const out = canLines({
			read: [
				"compute",
				"get_doc",
				"get_list",
				"get_report_filters",
				"get_schema",
				"get_stock_balance",
			],
			write: ["submit_doc", "send_email"],
			files: ["export_pdf"],
		});
		expect(out).toEqual([
			"Reads your records and reports",
			"Checks stock levels and value",
			"Makes drafts you approve before they save",
			"Sends messages you approve",
		]);
		expect(out.join(" ")).not.toMatch(/get_|compute|submit_doc|send_email|export_pdf/);
	});
	it("says it never changes a record when it has no write tools", () => {
		expect(canLines({ read: ["get_list"] })).toEqual([
			"Reads your records and reports",
			"Never creates or changes a record",
		]);
	});
});
