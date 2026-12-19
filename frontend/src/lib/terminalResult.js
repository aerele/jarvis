// The terminal block for a finished `computer_shell` row: the command, what it printed, and the
// exit code as a pill. The row's tool_result is a JSON string {ok, data: {exit_code, stdout, stderr}};
// a long history row arrives compact (no exit_code), so the caller loads the whole row first.

export const TERMINAL_COLLAPSE_OVER = 24; // more lines than this keep only the tail...
export const TERMINAL_TAIL = 15; // ...this many, the end of a log matters most

function parse(v) {
	if (typeof v !== "string") return v;
	try {
		return JSON.parse(v);
	} catch {
		return null;
	}
}

const lines = (s) =>
	typeof s === "string" && s ? s.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n") : [];

/**
 * {command, exit, rows: [{text, err}]} for a computer_shell row, or null for another tool.
 * exit is null when the row carries no exit_code (no pill then).
 */
export function terminalFromRow(row) {
	if (!row || String(row.tool_name || "").replace(/^jarvis__/, "") !== "computer_shell")
		return null;
	const args = parse(row.tool_args);
	const result = parse(row.tool_result);
	const data =
		result && typeof result.data === "object" && result.data ? result.data : result || {};
	const command = args && typeof args.command === "string" ? args.command : "";
	const code = Number(data.exit_code);
	const exit =
		data.exit_code === undefined || data.exit_code === null || Number.isNaN(code)
			? null
			: code;
	const rows = [
		...lines(data.stdout).map((text) => ({ text, err: false })),
		...lines(data.stderr).map((text) => ({ text, err: true })),
	];
	return { command, exit, rows };
}

/** The pill: "Exit 0" on green, "Exit N" on red; null without an exit code. */
export function exitPill(exit) {
	if (exit === null || exit === undefined) return null;
	return { text: `Exit ${exit}`, tone: exit === 0 ? "ok" : "bad" };
}

/** The rows to show: all, or the last 15 when there are more than 24 and not expanded. */
export function visibleRows(rows, expanded) {
	if (expanded || rows.length <= TERMINAL_COLLAPSE_OVER) return rows;
	return rows.slice(-TERMINAL_TAIL);
}

/** What Copy puts on the clipboard: the command (without "$ ") and all output. */
export function terminalCopyText(term) {
	return [term.command, ...term.rows.map((r) => r.text)].filter((l, i) => i > 0 || l).join("\n");
}
