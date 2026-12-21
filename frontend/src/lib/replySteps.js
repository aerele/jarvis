// The quiet "Worked 42 s · 6 steps" line over a finished reply and the rows it opens into (K9).
// Pure helpers: the line text, a plain label that can never be a tool id, and the plain
// fields of a read. ChatView owns the data; ReplySteps.vue and StepDetail.vue draw it.
import { GENERIC_STEP, bareToolName, recordNameText, recordTypeOf } from "./toolLabels.js";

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

const isScalar = (v) => v == null || ["string", "number", "boolean"].includes(typeof v);

/**
 * The request of a step as plain "key: value" lines when every argument is a scalar or a short
 * list of scalars; null when anything nests (the host then shows pretty JSON instead).
 */
export function requestLines(rawArgs) {
	const args = parse(rawArgs);
	if (!args || typeof args !== "object" || Array.isArray(args)) return null;
	const out = [];
	for (const [key, value] of Object.entries(args)) {
		if (value == null || value === "") continue;
		if (Array.isArray(value)) {
			if (!value.every(isScalar)) return null;
			if (value.length) out.push([key, value.join(", ")]);
		} else if (isScalar(value)) out.push([key, String(value)]);
		else return null;
	}
	return out.length ? out : null;
}

/** Pretty JSON of a stored value (a JSON string or an object); the text as it is when not JSON. */
export function prettyJson(v) {
	if (v == null || v === "") return "";
	if (typeof v !== "string") return JSON.stringify(v, null, 2);
	try {
		return JSON.stringify(JSON.parse(v), null, 2);
	} catch {
		return v;
	}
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
	if (id === "get_list" || id === "query") {
		const type = recordTypeOf(id, a);
		if (type) return `Looked up ${type}`;
	}
	if (id === "get_doc") {
		const type = recordTypeOf(id, a);
		const name = recordNameText(a.name);
		if (type) return `Opened ${name ? `${type} ${name}` : type}`;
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

// ---- The row count on the right of a record-reading step: "12 rows", "1 row", "No rows". ----

const COUNT_TOOLS = new Set([
	"get_list",
	"query",
	"query_report",
	"run_report",
	"get_linked_docs",
	"get_comments",
]);
const LIST_KEYS = ["rows", "result", "data", "message"];

function listLength(cand, compact) {
	if (Array.isArray(cand)) return compact ? null : cand.length;
	if (!cand || typeof cand !== "object") return null;
	const returned = cand.coverage && cand.coverage.returned;
	const hasReturned = Number.isInteger(returned) && returned >= 0;
	// A history page sends a big result compact: its row lists keep only rows that have a name,
	// so their length is not the count. The coverage block survives whole and says it.
	if (compact) return hasReturned ? returned : null;
	for (const key of LIST_KEYS) if (Array.isArray(cand[key])) return cand[key].length;
	return hasReturned ? returned : null;
}

/**
 * How many rows a record-reading step brought back, read off its stored result; null when the
 * step is not a list read, failed, or the result cannot say (never a guessed 0). `compact` is
 * the history page's trimmed result, which only counts through its coverage block.
 */
export function stepRowCount(row, compact = !!(row && row.tool_result_compact)) {
	if (!row || !COUNT_TOOLS.has(bare(row.tool_name))) return null;
	const result = parse(row.tool_result);
	if (!result || typeof result !== "object" || result.error || result.ok === false) return null;
	for (const cand of [result, result.data, result.message]) {
		const n = listLength(cand, compact);
		if (n != null) return n;
	}
	return null;
}

/** "12 rows", "1 row", "No rows"; "" when the count is unknown. */
export function stepRowsMeta(row, compact) {
	const n = stepRowCount(row, compact);
	if (n == null) return "";
	return n === 0 ? "No rows" : n === 1 ? "1 row" : `${n} rows`;
}

// ---- The small grey code tag on the right of a step row: the tool's own short name. ----

const TAG_HIDDEN = new Set(["toolsearch", "read"]);

/** "get_list" for a bare Jarvis tool; "" for a runtime id (mcp__*), ToolSearch, read or anything odd. */
export function stepTag(row) {
	const raw = String((row && row.tool_name) || "");
	if (!raw || /^mcp__/.test(raw)) return "";
	const id = bareToolName(raw);
	if (TAG_HIDDEN.has(id.toLowerCase()) || !/^[a-z][a-z0-9_]*$/.test(id)) return "";
	return id;
}
