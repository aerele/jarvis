import { describe, it, expect } from "vitest";
import {
	STATUS_BADGE,
	STATUSES,
	STATUS_OPTIONS,
	statusBadge,
	resultLink,
	isLive,
	canRerun,
	bulkRerunToast,
} from "./fileboxStatus";

describe("fileboxStatus", () => {
	it("labels every ladder status", () => {
		expect(STATUSES.map((s) => STATUS_BADGE[s].label)).toEqual([
			"Processing",
			"Needs approval",
			"Applying",
			"Draft created",
			"Duplicate",
			"No draft",
			"Failed",
		]);
		expect(STATUS_BADGE.failed.theme).toBe("red");
		expect(STATUS_BADGE.draft_created.theme).toBe("green");
	});

	it("reads a sheet being applied as Applying, live like processing", () => {
		expect(statusBadge({ status: "applying" })).toEqual({ label: "Applying", theme: "blue" });
		expect(isLive({ status: "applying" })).toBe(true);
		expect(isLive({ status: "processing" })).toBe(true);
		expect(isLive({ status: "needs_approval" })).toBe(false);
		expect(isLive(null)).toBe(false);
	});

	it("offers All + every status as filter options", () => {
		expect(STATUS_OPTIONS.map((o) => o.value)).toEqual(["", ...STATUSES]);
	});

	it("still renders the legacy done / error values", () => {
		expect(statusBadge({ status: "done" }).label).toBe("Done");
		expect(statusBadge({ status: "error" })).toEqual({ label: "Failed", theme: "red" });
	});

	it("shows a queued-behind-chat processing row as waiting", () => {
		expect(statusBadge({ status: "processing", behind_chat: 1 }).label).toBe(
			"Waiting (behind chat)"
		);
		expect(statusBadge({ status: "failed", behind_chat: 1 }).label).toBe("Failed");
	});

	it("falls back to a gray raw label for an unknown status", () => {
		expect(statusBadge({ status: "weird" })).toEqual({ label: "weird", theme: "gray" });
		expect(statusBadge(null)).toEqual({ label: "", theme: "gray" });
	});

	it("links a draft to Desk and an approval in-app", () => {
		expect(resultLink({ result_link: "/app/purchase-invoice/PI-1" })).toEqual({
			kind: "desk",
			href: "/app/purchase-invoice/PI-1",
		});
		expect(resultLink({ result_link: "/approvals/ab12" })).toEqual({
			kind: "route",
			href: "/approvals/ab12",
		});
		// a held File Box write opens in the board's held lane
		expect(resultLink({ result_link: "/approvals?held=pa12" })).toEqual({
			kind: "route",
			href: "/approvals?held=pa12",
		});
	});

	it("never links anything else", () => {
		for (const href of [
			null,
			undefined,
			"",
			"https://evil.example",
			"//evil.example/app/x",
			"javascript:alert(1)",
			"/c/abc",
			"/approvalsx",
		]) {
			expect(resultLink({ result_link: href })).toBeNull();
		}
		expect(resultLink(null)).toBeNull();
	});

	it("labels a duplicate and a draft whose state moved on (#618, #619)", () => {
		expect(statusBadge({ status: "duplicate" })).toEqual({
			label: "Duplicate",
			theme: "orange",
		});
		expect(STATUSES).toContain("duplicate");
		expect(statusBadge({ status: "draft_created", result_state: "" }).label).toBe(
			"Draft created"
		);
		expect(statusBadge({ status: "draft_created", result_state: "submitted" }).label).toBe(
			"Submitted"
		);
		expect(statusBadge({ status: "draft_created", result_state: "cancelled" }).label).toBe(
			"Cancelled"
		);
		expect(statusBadge({ status: "draft_created", result_state: "deleted" }).label).toBe(
			"Draft deleted"
		);
		// result_state only reads on a drafted row
		expect(statusBadge({ status: "no_draft", result_state: "submitted" }).label).toBe(
			"No draft"
		);
	});

	it("never shows green for a drafted run that failed (#2788)", () => {
		expect(statusBadge({ status: "draft_created", run_failed: 1 })).toEqual({
			label: "Drafted, run failed",
			theme: "orange",
		});
		// the flag reads only on a drafted row, and a moved-on draft keeps its own badge
		expect(statusBadge({ status: "failed", run_failed: 1 }).label).toBe("Failed");
		const submitted = { status: "draft_created", run_failed: 1, result_state: "submitted" };
		expect(statusBadge(submitted).label).toBe("Submitted");
	});

	it("offers Re-run only for failed / no_draft / duplicate (AC8)", () => {
		expect(canRerun({ status: "failed", is_owner: true })).toBe(true);
		expect(canRerun({ status: "no_draft", is_owner: true })).toBe(true);
		expect(canRerun({ status: "duplicate", is_owner: true })).toBe(true);
		for (const status of [
			"processing",
			"needs_approval",
			"draft_created",
			"done",
			"error",
			"weird",
		]) {
			expect(canRerun({ status, is_owner: true })).toBe(false);
		}
		expect(canRerun(null)).toBe(false);
	});

	it("offers Re-run only on the viewer's own rows", () => {
		expect(canRerun({ status: "failed", is_owner: false })).toBe(false);
		expect(canRerun({ status: "failed" })).toBe(false);
	});

	it("words the bulk Re-run toast and escapes the server's skip reasons", () => {
		expect(bulkRerunToast({ sent: 2, skipped: [] }, 2)).toEqual({
			type: "success",
			message: "2 files re-running",
		});
		const t = bulkRerunToast(
			{
				sent: 1,
				skipped: [
					{ conversation: "a", reason: "<img src=x onerror=alert(1)>" },
					{ conversation: "b", reason: "not permitted" },
				],
			},
			3
		);
		expect(t.type).toBe("info");
		expect(t.message).toContain("1 re-running · 2 skipped");
		expect(t.message).toContain("&lt;img src=x onerror=alert(1)&gt;");
		expect(t.message).not.toContain("<img");
	});

	it("counts a re-run waiting on a skill question apart from the sent ones", () => {
		expect(bulkRerunToast({ sent: 1, needs_choice: 2, skipped: [] }, 3)).toEqual({
			type: "info",
			message: "1 re-running · 2 waiting for your choice on the Approval Board",
		});
		const t = bulkRerunToast(
			{ sent: 0, needs_choice: 1, skipped: [{ conversation: "a", reason: "not found" }] },
			2
		);
		expect(t.message).toBe(
			"0 re-running · 1 waiting for your choice on the Approval Board · 1 skipped (not found)"
		);
		// an older server without the count still words the sent / skipped split
		expect(bulkRerunToast({ skipped: [] }, 2).message).toBe("2 files re-running");
	});
});
