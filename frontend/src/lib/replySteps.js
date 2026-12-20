// The quiet "Worked 42 s · 6 steps" line over a finished reply and the rows it opens into (K9).
// Pure helpers: the line text, a plain label that can never be a tool id, and the plain
// fields of a read. ChatView owns the data; ReplySteps.vue and StepDetail.vue draw it.
import { GENERIC_STEP, bareToolName } from "./toolLabels.js";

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

// ---- Finished rows read in the past tense ("Read the file"), live rows keep toolLabels.js. ----

const DONE_LABELS = {
	read: "Read a file",
	read_file: "Read the file",
	query_file: "Read the file",
	read_wiki: "Read the notes",
	read_app_source: "Read reference material",
	get_list: "Looked up records",
	get_doc: "Opened a record",
	get_schema: "Checked the structure",
	get_linked_docs: "Found linked records",
	get_comments: "Read the comments",
	get_file_pages: "Read the document",
	get_skill: "Read a guide",
	query: "Queried the database",
	query_report: "Ran the report",
	run_report: "Ran the report",
	summarize_dataset: "Summarized the data",
	resolve_links: "Found the records",
	create_doc: "Drafted a record",
	update_doc: "Updated a record",
	submit_doc: "Submitted a record",
	cancel_doc: "Cancelled a record",
	delete_doc: "Deleted a record",
	computer_shell: "Ran a command on the computer",
	computer_open: "Opened the computer",
	computer_browse: "Opened a web page",
	computer_look: "Looked at the page",
	computer_screenshot: "Took a picture of the screen",
	computer_save: "Saved a file from the computer",
	computer_close: "Closed the computer",
};

// Present-tense first words of the other plain labels and what they read as once done.
const PAST_VERB = {
	Looking: "Looked",
	Reading: "Read",
	Checking: "Checked",
	Opening: "Opened",
	Running: "Ran",
	Finding: "Found",
	Saving: "Saved",
	Updating: "Updated",
	Preparing: "Prepared",
	Previewing: "Previewed",
	Adding: "Added",
	Removing: "Removed",
	Changing: "Changed",
	Sending: "Sent",
	Building: "Built",
	Drafting: "Drafted",
	Submitting: "Submitted",
	Cancelling: "Cancelled",
	Deleting: "Deleted",
	Amending: "Amended",
	Applying: "Applied",
	Importing: "Imported",
	Summarizing: "Summarized",
	Asking: "Asked",
	Using: "Used",
	Sharing: "Shared",
	Attaching: "Attached",
	Scheduling: "Scheduled",
	Assigning: "Assigned",
	Following: "Followed",
	Unfollowing: "Unfollowed",
	Stopping: "Stopped",
	Taking: "Took",
	Fetching: "Fetched",
	Tagging: "Tagged",
	Untagging: "Untagged",
	Clicking: "Clicked",
	Typing: "Typed",
	Signing: "Signed",
	Choosing: "Chose",
	Pressing: "Pressed",
	Working: "Worked",
	Querying: "Queried",
	Browsing: "Browsed",
	Generating: "Generated",
};

const plainText = (v) => {
	const t = typeof v === "string" ? v.replace(/\s+/g, " ").trim() : "";
	return t && t.length <= 60 && !t.includes("__") ? t : "";
};
const baseName = (path) =>
	String(path || "")
		.split("/")
		.filter(Boolean)
		.pop() || "";

/**
 * The words of a FINISHED step. `label` is the live-style label of the row (already plain); a
 * known tool gets its past-tense words, using only what the row already holds (a file name, a
 * record type and count). Anything else turns the label's first verb to the past, else
 * "Used a tool". Never a tool id.
 */
export function doneStepLabel(row, label) {
	const id = bareToolName(row && row.tool_name);
	const args = parse(row && row.tool_args);
	const a = args && typeof args === "object" ? args : {};
	if (id === "computer_file") {
		const name = plainText(baseName(a.path || (fileFromRow(row) || {}).path));
		const op = String(a.op || "");
		if (op === "write") return name ? `Wrote ${name}` : "Wrote a file on the computer";
		if (op === "read" || op === "")
			return name ? `Read ${name}` : "Read a file on the computer";
		return name ? `Worked on ${name}` : "Worked with a file on the computer";
	}
	if (
		(id === "read_file" || id === "read" || id === "query_file") &&
		plainText(baseName(a.path))
	)
		return `Read ${plainText(baseName(a.path))}`;
	if (id === "get_list") {
		const type = plainText(a.doctype);
		const n = rowCount(parse(row.tool_result));
		if (type && n !== null) return `Looked up ${n} ${type} record${n === 1 ? "" : "s"}`;
		if (type) return `Looked up ${type} records`;
	}
	if (id === "computer_act" || id === "computer_browse") {
		const words = plainStepLabel(label);
		const first = words.split(" ")[0];
		if (PAST_VERB[first]) return `${PAST_VERB[first]}${words.slice(first.length)}`;
		return words;
	}
	if (Object.prototype.hasOwnProperty.call(DONE_LABELS, id)) return DONE_LABELS[id];
	const words = plainStepLabel(label);
	if (words === USED_A_TOOL) return words;
	const first = words.split(" ")[0];
	return PAST_VERB[first] ? `${PAST_VERB[first]}${words.slice(first.length)}` : words;
}
