import { describe, expect, it } from "vitest";
import { githubCardsByAssistant, githubResultFromRow } from "./githubResult.js";

const prRow = (result, over = {}) => ({
	role: "tool",
	tool_name: "call_connector",
	tool_call_id: "t1",
	action_outcome: "confirmed",
	tool_args: JSON.stringify({
		connector: "github",
		action: "create_pull_request",
		args: {
			owner: "aerele",
			repo: "jarvis",
			title: "Skip zero-balance invoices",
			head: "fix/zero",
			base: "develop",
		},
	}),
	tool_result: JSON.stringify({ ok: true, data: { ok: true, result } }),
	...over,
});

describe("githubResultFromRow", () => {
	it("reads the number and link from the MCP result text", () => {
		const text = JSON.stringify({
			id: "2987654",
			url: "https://github.com/aerele/jarvis/pull/2871",
		});
		const card = githubResultFromRow(prRow({ content: [{ type: "text", text }] }));
		expect(card).toMatchObject({
			kind: "pr",
			title: "Skip zero-balance invoices",
			repo: "aerele/jarvis",
			number: "2871",
			url: "https://github.com/aerele/jarvis/pull/2871",
			head: "fix/zero",
			base: "develop",
		});
	});

	it("reads it from structuredContent when the text has no link", () => {
		const card = githubResultFromRow(
			prRow({
				content: [{ type: "text", text: "ok" }],
				structuredContent: { html_url: "https://github.com/aerele/jarvis/pull/9" },
			})
		);
		expect(card.number).toBe("9");
	});

	it("still gives a card without number or link when the result names none", () => {
		const card = githubResultFromRow(prRow({ content: [{ type: "text", text: "created" }] }));
		expect(card).toMatchObject({ number: "", url: "", repo: "aerele/jarvis" });
	});

	it("takes an issue link for an issue and ignores unconfirmed rows, failures and other actions", () => {
		const issue = prRow(
			{ content: [{ type: "text", text: "https://github.com/a/b/issues/5" }] },
			{
				tool_args: JSON.stringify({
					connector: "github",
					action: "create_issue",
					args: { title: "Bug" },
				}),
			}
		);
		expect(githubResultFromRow(issue)).toMatchObject({
			kind: "issue",
			number: "5",
			repo: "a/b",
			head: "",
		});
		expect(githubResultFromRow({ ...issue, action_outcome: "" })).toBeNull();
		expect(
			githubResultFromRow({
				...issue,
				tool_result: JSON.stringify({ ok: true, data: { ok: false } }),
			})
		).toBeNull();
		expect(
			githubResultFromRow({
				...issue,
				tool_args: JSON.stringify({ connector: "github", action: "list_issues" }),
			})
		).toBeNull();
	});

	it("groups cards under the assistant turn that made the call", () => {
		const rows = [
			{ role: "assistant", name: "a1", tool_call_ids: JSON.stringify(["t1"]) },
			prRow({
				content: [{ type: "text", text: "https://github.com/aerele/jarvis/pull/3" }],
			}),
		];
		expect(githubCardsByAssistant(rows).a1).toHaveLength(1);
	});
});
