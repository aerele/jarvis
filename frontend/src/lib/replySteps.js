// The quiet "Worked 42 s · 6 steps" line over a finished reply and the rows it opens into (K9).
// Pure helpers: the line text, a plain label that can never be a tool id, and the plain
// fields of a read. ChatView owns the data; ReplySteps.vue and StepDetail.vue draw it.
import { GENERIC_STEP } from "./toolLabels.js";

export const USED_A_TOOL = "Used a tool";

/** "42 s", "3 min 12 s", "4 min"; "" when there is no time. */
export function workedTime(seconds) {
	const s = Number(seconds);
	if (!Number.isFinite(s) || s <= 0) return "";
	if (s < 60) return `${Math.max(1, Math.round(s))} s`;
	const total = Math.round(s);
	const mm = Math.floor(total / 60);
	const ss = total % 60;
	return ss ? `${mm} min ${ss} s` : `${mm} min`;
}

/**
 * The line: {text, failed, count}. `tone` is the folded head's tone (done, stopped, failed).
 * With the activity detail pref off there is no count. Null when there is nothing to say.
 */
export function replyStepsLine({
	seconds,
	steps = 0,
	failed = 0,
	tone = "done",
	showDetail = true,
}) {
	const time = workedTime(seconds);
	const verb = tone === "stopped" ? "Stopped" : tone === "failed" ? "Failed" : "Worked";
	const head = time ? (tone === "done" ? `${verb} ${time}` : `${verb} after ${time}`) : verb;
	const count = showDetail && steps ? `${steps} step${steps === 1 ? "" : "s"}` : "";
	if (!time && !count) return null;
	return {
		text: count ? `${head} \u00b7 ${count}` : head,
		failed: showDetail ? failed : 0,
		expandable: !!showDetail && steps > 0,
	};
}

// A tool id in any dress: jarvis__x, mcp__runtime__read, snake_case, no spaces.
const TOOL_ID = /^[a-z0-9]+(?:[_.:-]+[a-z0-9]+)*$/;

/** A label a person can read: never empty, never the generic "Working", never a tool id. */
export function plainStepLabel(label) {
	const text = String(label || "").trim();
	if (!text || text === GENERIC_STEP) return USED_A_TOOL;
	if (text.includes("__") || (TOOL_ID.test(text) && text.includes("_"))) return USED_A_TOOL;
	return text;
}

function parse(v) {
	if (typeof v !== "string") return v;
	try {
		return JSON.parse(v);
	} catch {
		return null;
	}
}
const bare = (name) => String(name || "").replace(/^jarvis__/, "");

const READ_TOOLS = new Set([
	"get_list",
	"get_doc",
	"get_linked_docs",
	"get_comments",
	"query",
	"query_report",
	"run_report",
	"summarize_dataset",
	"resolve_links",
	"get_schema",
]);

/** What kind of details a tool row opens into: shell, file, read or other. */
export function detailKind(row) {
	const id = bare(row && row.tool_name);
	if (id === "computer_shell") return "shell";
	if (id === "computer_file") return "file";
	if (READ_TOOLS.has(id)) return "read";
	return "other";
}

/** The small icon of a row: term, file, db, git, search or tool. */
export function toolIcon(row) {
	const id = bare(row && row.tool_name);
	if (id === "computer_shell") return "term";
	if (id === "computer_file") return "file";
	if (READ_TOOLS.has(id) || id === "update_doc" || id === "create_doc") return "db";
	if (id === "call_connector") {
		const args = parse(row.tool_args);
		return args && String(args.connector || "").toLowerCase() === "github" ? "git" : "tool";
	}
	if (id.includes("search") || id === "find_skills") return "search";
	return "tool";
}

const cap = (s, n = 80) => (s.length > n ? `${s.slice(0, n - 1).trimEnd()}\u2026` : s);

function filterText(filters) {
	if (!filters) return "";
	if (typeof filters === "string") return cap(filters);
	const pairs = Array.isArray(filters)
		? filters.map((f) =>
				Array.isArray(f)
					? f.slice(-3).join(" ")
					: f && typeof f === "object"
					? ""
					: String(f)
		  )
		: Object.entries(filters).map(([k, v]) =>
				Array.isArray(v) ? `${k} ${v.join(" ")}` : `${k} = ${v}`
		  );
	return cap(pairs.filter(Boolean).join(", "));
}

function rowCount(result) {
	const data = result && typeof result === "object" && "data" in result ? result.data : result;
	if (Array.isArray(data)) return data.length;
	if (data && typeof data === "object") {
		for (const key of ["rows", "data", "result", "items"])
			if (Array.isArray(data[key])) return data[key].length;
	}
	return null;
}

/** Plain [label, value] fields of a read: DocType, Filters, Rows, Fields. Empty ones are left out. */
export function readFields(row) {
	const args = parse(row && row.tool_args);
	const result = parse(row && row.tool_result);
	const a = args && typeof args === "object" ? args : {};
	const out = [];
	const doctype = a.doctype || a.reference_doctype || a.report_name || a.report;
	if (typeof doctype === "string" && doctype)
		out.push([a.report_name || a.report ? "Report" : "DocType", doctype]);
	if (typeof a.name === "string" && a.name) out.push(["Record", a.name]);
	const filters = filterText(a.filters);
	if (filters) out.push(["Filters", filters]);
	const n = rowCount(result);
	if (n !== null) out.push(["Rows", String(n)]);
	if (Array.isArray(a.fields) && a.fields.length) out.push(["Fields", cap(a.fields.join(", "))]);
	return out;
}

/** {path, dir, name, op, text} of a computer_file row, or null. */
export function fileFromRow(row) {
	if (detailKind(row) !== "file") return null;
	const args = parse(row.tool_args) || {};
	const result = parse(row.tool_result);
	const data =
		result && typeof result.data === "object" && result.data ? result.data : result || {};
	const path = String(args.path || data.path || "");
	const op = String(args.op || "");
	const text =
		op === "write"
			? typeof args.content === "string"
				? args.content
				: ""
			: String(data.text || "");
	const cut = path.lastIndexOf("/");
	return {
		path,
		op,
		text,
		dir: cut >= 0 ? path.slice(0, cut + 1) : "",
		name: path.slice(cut + 1),
	};
}
