import { describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import ConnectorWriteCard from "./ConnectorWriteCard.vue";
import { pendingCardOf } from "../../lib/actionSummary.js";
import { approvalViewOf } from "../../lib/approvalCardView.js";

const DIFF =
	"--- a/app/overdue.py\n+++ b/app/overdue.py\n@@ -5,3 +5,3 @@\n def total(items):\n-    return sum(items)\n+    return sum(i.amount for i in items)\n \n";
const file = (over = {}) => ({
	path: "app/overdue.py",
	status: "modified",
	additions: 1,
	deletions: 1,
	size: 93,
	diff: DIFF,
	diff_truncated: false,
	diff_available: true,
	diff_reason: null,
	...over,
});
const push = (files, over = {}) => ({
	kind: "connector_write",
	action: "push_files",
	title: "Push files",
	confirm_label: "Push",
	commit_message: "Fix overdue total",
	target: { owner: "aerele", repo: "jarvis", branch: "fix/overdue", base: null, number: null },
	files,
	files_total: files.length,
	files_shown: files.length,
	additions: 3,
	deletions: 2,
	...over,
});
const mountCard = (card) => mount(ConnectorWriteCard, { props: { card } });

describe("connector_write card", () => {
	// Break: the kind is missing from CARD_KINDS, so pendingCardOf drops it and the card is a bare summary.
	it("passes the card gate, and the button and title come from the card", () => {
		const card = push([file()]);
		expect(pendingCardOf({ preview: { card } })).toBe(card);
		const view = approvalViewOf(card);
		expect(view.title).toBe("Push files");
		expect(view.primary).toBe("Push");
		expect(approvalViewOf({ kind: "connector_write", title: "T" }).primary).toBe("Confirm");
	});

	// Break: file rows lose their status tag or counts, or the first file does not open with numbered lines.
	it("a push lists files with status tags and counts, first file open with old and new numbers", () => {
		const w = mountCard(
			push([
				file(),
				file({
					path: "app/notes.md",
					status: "added",
					additions: 1,
					deletions: null,
					diff: "--- /dev/null\n+++ b/app/notes.md\n@@ -0,0 +1 @@\n+# Notes",
				}),
			])
		);
		expect(w.find("[data-cwc-commit]").text()).toBe("Fix overdue total");
		expect(w.find("[data-cwc-branch]").text()).toBe("fix/overdue");
		const rows = w.findAll("[data-cwc-file]");
		expect(rows).toHaveLength(2);
		expect(rows[0].find("[data-cwc-status]").text()).toBe("Modified");
		expect(rows[1].find("[data-cwc-status]").attributes("data-theme")).toBe("green");
		expect(rows[1].text()).toContain("+1");
		expect(rows[1].text()).not.toContain("\u2212");
		expect(w.find("[data-cwc-totals]").text()).toContain("+3");
		expect(rows[0].find("[data-cwc-diff]").exists()).toBe(true);
		expect(rows[1].find("[data-cwc-diff]").exists()).toBe(false);
		// numbers come from the @@ header: old 5, new 5
		const first = rows[0].find(".jv-df-del .jv-dn");
		expect(first.attributes("data-n")).toBe("6");
	});

	// Break: a long push opens every diff and buries the buttons.
	it("with more than 3 files all start collapsed; a click opens one", async () => {
		const files = Array.from({ length: 4 }, (_, i) => file({ path: `a/f${i}.py` }));
		const w = mountCard(push(files, { files_total: 6 }));
		expect(w.findAll("[data-cwc-panel]")).toHaveLength(0);
		expect(w.find("[data-cwc-more]").text()).toBe("and 2 more files");
		await w.findAll(".cwc-row")[1].trigger("click");
		expect(w.findAll("[data-cwc-panel]")).toHaveLength(1);
	});

	// Break: a file with no diff shows an empty panel, or the wrong reason.
	it.each([
		["too_large", { size: 409600 }, "Too large to show (400 KB)"],
		["binary", {}, "Binary file"],
		["fetch_failed", {}, "Could not read the current file"],
		["timeout", {}, "Could not read the current file"],
		["not_fetched", {}, "Not shown, too many changes"],
		["card_limit", {}, "Not shown, too many changes"],
	])("no diff, reason %s", (reason, extra, text) => {
		const w = mountCard(
			push([
				file({
					diff: null,
					diff_available: false,
					diff_reason: reason,
					additions: null,
					deletions: null,
					...extra,
				}),
			])
		);
		expect(w.find("[data-cwc-nodiff]").text()).toBe(text);
	});

	it("says when the diff was cut and when secrets were hidden", () => {
		const w = mountCard(push([file({ diff_truncated: true, diff_redacted: true })]));
		expect(w.find("[data-cwc-cut]").text()).toBe("Diff cut at 400 lines");
		expect(w.find("[data-cwc-redacted]").text()).toBe("Secrets hidden");
	});

	// Break: a status the server adds later throws or paints green/red.
	it("an unknown status is a neutral tag with its own word", () => {
		const w = mountCard(push([file({ status: "renamed" })]));
		const tag = w.find("[data-cwc-status]");
		expect(tag.text()).toBe("Renamed");
		expect(tag.attributes("data-theme")).toBe("gray");
		const unavailable = mountCard(push([file({ status: "unavailable" })]));
		expect(unavailable.find("[data-cwc-status]").attributes("data-theme")).toBe("gray");
	});

	// Break: the PR card drops head to base, or the draft tag.
	it("a pull request shows head, base, the draft tag and a clamped body", async () => {
		const body = "line\n".repeat(8);
		const w = mountCard({
			kind: "connector_write",
			action: "create_pull_request",
			target: {
				owner: "aerele",
				repo: "jarvis",
				branch: "fix/overdue",
				base: "develop",
				number: null,
			},
			pull_request: {
				title: "Fix overdue total",
				body,
				head: "fix/overdue",
				base: "develop",
				draft: true,
			},
		});
		expect(w.find("[data-cwc-head]").text()).toBe("fix/overdue");
		expect(w.find("[data-cwc-base]").text()).toBe("develop");
		expect(w.find("[data-cwc-draft]").text()).toBe("Draft");
		expect(w.find("[data-cwc-branch]").exists()).toBe(false);
		expect(w.find("[data-cwc-body]").classes()).toContain("is-clamped");
		await w.find("[data-cwc-toggle]").trigger("click");
		expect(w.find("[data-cwc-body]").classes()).not.toContain("is-clamped");
	});

	// Break: merge checks from the backend security round are ignored, or a failure reads as grey.
	it("a merge shows number and method, and checks only when sent (bare list form too)", async () => {
		const base = {
			kind: "connector_write",
			action: "merge_pull_request",
			target: { owner: "aerele", repo: "jarvis", branch: null, base: null, number: 12 },
			merge: { method: "squash", commit_title: "Fix it" },
		};
		const plain = mountCard(base);
		expect(plain.find("[data-cwc-target]").text()).toContain("#12");
		expect(plain.find("[data-cwc-method]").text()).toBe("squash");
		expect(plain.find("[data-cwc-group]").exists()).toBe(false);
		const w = mountCard({
			...base,
			checks: [
				{ name: "lint", state: "success" },
				{ name: "tests", state: "failure" },
				{ name: "docs", state: "pending" },
			],
		});
		await w.find('[data-cwc-group="checks"] button').trigger("click");
		const tags = w
			.findAll('[data-cwc-items="checks"] .fui-badge')
			.map((t) => [t.text(), t.attributes("data-theme")]);
		expect(tags).toEqual([
			["Passed", "green"],
			["Failed", "red"],
			["Pending", "gray"],
		]);
	});

	// Break: a non-GitHub app card shows nothing because it has no files or PR.
	it("rows render as label and value, with the 'and N more' line", () => {
		const w = mountCard({
			kind: "connector_write",
			target: null,
			rows: [
				{ label: "To", value: "a@b.in" },
				{ label: "Subject", value: "Hi" },
			],
			rows_more: 3,
		});
		expect(w.findAll("dt").map((x) => x.text())).toEqual(["To", "Subject"]);
		expect(w.findAll("dd").map((x) => x.text())).toEqual(["a@b.in", "Hi"]);
		expect(w.find("[data-cwc-rows-more]").text()).toBe("and 3 more");
	});

	// Break: an unreadable base shows as a new file, or hides why there is no diff.
	it("status unknown with fetch_failed reads 'Status unknown, no diff'", async () => {
		const w = mountCard(
			push([
				file({
					status: "unknown",
					diff: null,
					diff_available: false,
					diff_reason: "fetch_failed",
					additions: null,
					deletions: null,
				}),
			])
		);
		expect(w.find("[data-cwc-status]").text()).toBe("Unknown");
		expect(w.find("[data-cwc-nodiff]").text()).toBe("Status unknown, no diff");
		expect(w.text()).not.toContain("Added");
	});

	// Break: an argument the layout has no place for (sha, maintainer_can_modify) is hidden on a GitHub card.
	it("rows show on a GitHub card next to its own layout", () => {
		const w = mountCard({
			kind: "connector_write",
			action: "create_pull_request",
			target: {
				owner: "aerele",
				repo: "jarvis",
				branch: "a",
				base: "develop",
				number: null,
			},
			pull_request: { title: "T", body: "", head: "a", base: "develop", draft: false },
			rows: [{ label: "maintainer_can_modify", value: "true" }],
			rows_more: 1,
		});
		expect(w.find("[data-cwc-pr]").exists()).toBe(true);
		expect(w.find("[data-cwc-rows] dt").text()).toBe("maintainer_can_modify");
		expect(w.find("[data-cwc-rows-more]").text()).toBe("and 1 more");
	});

	// Break: the merge facts from the server are not shown, or a failed check does not turn the button.
	it("merge checks and reviews: a one-line summary, items collapsed, not-available line, Merge anyway", async () => {
		const card = {
			kind: "connector_write",
			action: "merge_pull_request",
			confirm_label: "Merge",
			target: { owner: "aerele", repo: "jarvis", branch: null, base: null, number: 7 },
			merge: {
				method: "squash",
				checks: {
					available: true,
					total: 7,
					passed: 5,
					failed: 1,
					pending: 1,
					items: [{ name: "lint", status: "completed", conclusion: "failure" }],
				},
				reviews: {
					available: true,
					approved: 1,
					changes_requested: 1,
					items: [{ user: "sowmya", state: "approved" }],
				},
			},
		};
		const w = mountCard(card);
		expect(w.find('[data-cwc-group="checks"]').text()).toContain(
			"Checks: 5 passed, 1 failed, 1 pending"
		);
		expect(w.find('[data-cwc-group="reviews"]').text()).toContain(
			"Reviews: 1 approved, 1 changes requested"
		);
		expect(w.find('[data-cwc-group="checks"] .cwc-sumtext').classes()).toContain("is-red");
		expect(w.find("[data-cwc-items]").exists()).toBe(false);
		await w.find('[data-cwc-group="checks"] button').trigger("click");
		expect(w.find('[data-cwc-items="checks"] .fui-badge').attributes("data-theme")).toBe(
			"red"
		);
		expect(approvalViewOf(card).primary).toBe("Merge anyway");
		const off = mountCard({
			...card,
			merge: {
				method: "squash",
				checks: { available: false },
				reviews: { available: false },
			},
		});
		expect(off.text()).toContain("Checks not available");
		expect(
			approvalViewOf({ ...card, merge: { checks: { available: true, failed: 0 } } }).primary
		).toBe("Merge");
	});

	it("issue_write shows its exact method", () => {
		const w = mountCard({
			kind: "connector_write",
			action: "issue_write",
			target: null,
			issue: { method: "update", title: "Bug", body: "", state: "open" },
		});
		expect(w.find("[data-cwc-issue-method]").text()).toBe("Update issue");
	});
});
