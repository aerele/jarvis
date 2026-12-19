// The "pull request opened" / "issue opened" card for a confirmed write on the GitHub connector.
// A confirmed write is a receipt: its row keeps the raw MCP result (content[].text and/or
// structuredContent), so the number and link are read from it.
import { reportToolsByAssistant } from "./reportScope.js";

const DONE_OUTCOMES = ["confirmed", "auto_applied"];
const KIND_OF = { create_pull_request: "pr", create_issue: "issue", issue_write: "issue" };
const URL_RE = /https:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/(pull|issues)\/(\d+)/;

function parse(v) {
	if (typeof v !== "string") return v;
	try {
		return JSON.parse(v);
	} catch {
		return null;
	}
}
const str = (v) => (typeof v === "string" ? v.trim() : "");

// Everything the MCP result says, as one string to search for the link.
function resultText(mcp) {
	if (typeof mcp === "string") return mcp;
	if (!mcp || typeof mcp !== "object") return "";
	const parts = [];
	for (const item of Array.isArray(mcp.content) ? mcp.content : [])
		if (item && typeof item.text === "string") parts.push(item.text);
	if (mcp.structuredContent !== undefined) parts.push(JSON.stringify(mcp.structuredContent));
	return parts.join("\n");
}

/**
 * {kind: "pr"|"issue", title, repo, number, url, head, base} for a confirmed GitHub
 * create_pull_request / create_issue row whose call went through; else null. With no link in
 * the result the card still shows (number and url empty).
 */
export function githubResultFromRow(row) {
	if (!row || row.role !== "tool" || !DONE_OUTCOMES.includes(row.action_outcome)) return null;
	if (str(row.tool_name).replace(/^jarvis__/, "") !== "call_connector") return null;
	const call = parse(row.tool_args);
	if (!call || str(call.connector).toLowerCase() !== "github") return null;
	const kind = KIND_OF[str(call.action)];
	if (!kind) return null;
	const result = parse(row.tool_result);
	const env = result && result.data && typeof result.data === "object" ? result.data : result;
	if (!env || env.ok !== true) return null;
	const args = call.args && typeof call.args === "object" ? call.args : {};
	const hit = URL_RE.exec(resultText(env.result));
	const wanted = kind === "pr" ? "pull" : "issues";
	const found = hit && hit[3] === wanted ? hit : null;
	const repo = found
		? `${found[1]}/${found[2]}`
		: str(args.owner) && str(args.repo)
		? `${str(args.owner)}/${str(args.repo)}`
		: "";
	return {
		kind,
		title: str(args.title) || (kind === "pr" ? "Pull request" : "Issue"),
		repo,
		number: found ? found[4] : "",
		url: found ? found[0] : "",
		head: kind === "pr" ? str(args.head) : "",
		base: kind === "pr" ? str(args.base) : "",
	};
}

/** Cards per assistant message name, from the thread's tool rows (same grouping as the report cards). */
export function githubCardsByAssistant(messages) {
	const out = {};
	for (const [owner, rows] of Object.entries(reportToolsByAssistant(messages))) {
		const cards = rows.map(githubResultFromRow).filter(Boolean);
		if (cards.length) out[owner] = cards;
	}
	return out;
}
