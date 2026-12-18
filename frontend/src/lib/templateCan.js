// "What it can do" for a template, in plain lines. The server sends the tool set grouped by kind
// (tool_groups: read, write, files, routines) with raw tool names. A person never sees those names:
// they are folded into a few plain lines here, and the plumbing tools are dropped.

const HIDDEN = new Set(["compute", "get_schema", "get_report_filters"]);
const STOCK = new Set(["get_stock_balance", "get_valuation_rate"]);
const MESSAGE = /mail|message|send|notify|whatsapp|telegram|sms/i;

export function canLines(groups, apps = []) {
	const g = groups || {};
	const read = (g.read || []).filter((t) => !HIDDEN.has(t));
	const write = g.write || [];
	const sends = write.filter((t) => MESSAGE.test(t));
	const drafts = write.filter((t) => !MESSAGE.test(t));
	const lines = [];
	if (read.some((t) => !STOCK.has(t))) lines.push("Reads your records and reports");
	if (read.some((t) => STOCK.has(t))) lines.push("Checks stock levels and value");
	if (drafts.length) lines.push("Makes drafts you approve before they save");
	if (sends.length) lines.push("Sends messages you approve");
	if ((g.files || []).length) lines.push("Makes PDF and Excel files");
	if (!write.length) lines.push("Never creates or changes a record");
	const named = (apps || []).map((a) => `Uses ${a.label || a.key}`);
	return [...lines, ...named].slice(0, 4);
}
