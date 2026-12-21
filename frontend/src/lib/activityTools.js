import { STEP_LABELS, bareToolName } from "./toolLabels.js";

// Count only customer-facing (jarvis__*) tools, not the agent's internal built-ins
// (read/exec/…), in both the live counter and the settled accordion so they never disagree.
// tool_name differs by source: live events keep the jarvis__ prefix; persisted rows strip it
// (call_tool), so there we key off I/O — a jarvis tool has args+result, a built-in doesn't.

// Some runtimes (the Claude CLI one) name Jarvis's own tools bare ("get_list", "recall"),
// without the jarvis__ prefix. Those read as customer-facing too, by the known label table.
// The runtime's own helpers stay out: ToolSearch is not in the table, and "read" (the
// runtime's file reader, saved without I/O) is left out so live and settled tallies agree.
const RUNTIME_ONLY = new Set(["read"]);

export function isCustomerFacingTool(toolName) {
	const name = String(toolName || "");
	if (name.startsWith("jarvis__")) return true;
	if (name.startsWith("mcp__")) return false;
	const bare = bareToolName(name);
	return !RUNTIME_ONLY.has(bare) && Object.prototype.hasOwnProperty.call(STEP_LABELS, bare);
}

export function shouldHideActivityTool(m) {
	if (!m || m.role !== "tool") return false;
	const hasArgs = m.tool_args != null && m.tool_args !== "";
	const hasResult = m.tool_result != null && m.tool_result !== "";
	return !hasArgs && !hasResult;
}
