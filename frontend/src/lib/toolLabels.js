// The ONE place a tool name becomes words for a person: the live step line, the expanded
// list of a finished turn, the chat card headline and the shared-chat tool row all read it.
// A tool with no entry reads "Working", so a tool name (or a name with underscores) can
// never reach the screen. The live line (workingLine, below) adds the record type
// ("Looking up Sales Invoice") to the same words.
import { COMPUTER_STEP_LABELS } from "./computerSteps.js";

export const GENERIC_STEP = "Working";

// What comes before a tool's own name: the agent runtime's "mcp__<runtime>__" and the
// "jarvis__" of our tools. Both are dropped before any lookup, and a name that is not in
// the table reads "Working", so a runtime tool id can never reach the screen.
export const TOOL_PREFIX = /^(?:mcp__[^_]+__)?(?:jarvis__)?/;
export const bareToolName = (tool) => String(tool || "").replace(TOOL_PREFIX, "");
// A tool name that is safe to print: the plain words for any runtime id, else the name as given.
export const printableTool = (tool) =>
	/^mcp__/.test(String(tool || "")) ? stepLabel(tool) : String(tool || "");

// The memory pair (wording of the agent's own memory in the persona).
export const MEMORY_STEP_LABELS = {
	recall: "Checking what I remember",
	remember: "Saving a note to memory",
};

const OTHER_STEP_LABELS = {
	get_list: "Looking up records",
	get_doc: "Opening a record",
	get_schema: "Checking the structure",
	get_linked_docs: "Finding linked records",
	get_submitted_linked_docs: "Finding linked records",
	get_comments: "Reading the comments",
	get_creation_context: "Checking what a new record needs",
	get_my_access: "Checking what you can do",
	get_naming_series_preview: "Checking the numbering",
	get_workflow_transitions: "Checking the next steps",
	get_report_filters: "Checking report filters",
	get_stock_balance: "Checking stock balance",
	get_balance_on: "Checking account balance",
	get_customer_outstanding: "Checking outstanding",
	get_valuation_rate: "Checking the value rate",
	get_exchange_rate: "Checking the exchange rate",
	get_fiscal_year: "Checking the fiscal year",
	get_employee_shift: "Checking a shift",
	get_holidays_for_employee: "Checking holidays",
	get_leave_balance_on: "Checking leave balance",
	get_leave_details: "Checking leave details",
	get_leaves_for_period: "Checking leave",
	get_itemised_tax_breakup: "Checking the tax breakup",
	get_gstr1_summary: "Checking the tax summary",
	get_party_dashboard_info: "Checking the account summary",
	get_engagement_config: "Checking the settings",
	get_file_pages: "Reading the document",
	get_skill: "Reading a guide",
	read: "Reading a file",
	read_file: "Reading the file",
	read_wiki: "Reading the notes",
	read_app_source: "Reading reference material",
	query: "Querying the database",
	query_file: "Reading the file",
	query_report: "Running the report",
	run_report: "Running the report",
	summarize_dataset: "Summarizing the data",
	resolve_links: "Finding the records",
	find_skills: "Looking for a guide",
	list_app_modules: "Looking at the app",
	list_connector_actions: "Checking connected apps",
	call_connector: "Using a connected app",
	describe_customizations: "Checking the customizations",
	scan_barcode: "Reading a barcode",
	preview_doc: "Previewing the draft",
	preview_import: "Previewing the import",
	preview_landed_cost_voucher: "Previewing the voucher",
	add_comment: "Adding a comment",
	update_comment: "Changing a comment",
	add_tag: "Adding a tag",
	remove_tag: "Removing a tag",
	assign_to: "Assigning to someone",
	unassign_from: "Taking someone off",
	share_doc: "Sharing a record",
	unshare_doc: "Stopping sharing",
	follow_document: "Following a record",
	unfollow_document: "Unfollowing a record",
	attach_to_doc: "Attaching the file",
	create_doc: "Drafting a record",
	update_doc: "Updating a record",
	submit_doc: "Submitting a record",
	cancel_doc: "Cancelling a record",
	delete_doc: "Deleting a record",
	amend_doc: "Amending a record",
	apply_workflow_action: "Applying a workflow step",
	run_import: "Importing records",
	run_method: "Running the operation",
	send_email: "Sending the email",
	send_whatsapp: "Sending on WhatsApp",
	get_conversation_history: "Looking back through this chat",
	schedule_run: "Scheduling a run",
	export_excel: "Preparing your spreadsheet",
	export_document: "Preparing your document",
	export_query: "Preparing your export",
	download_pdf: "Preparing your PDF",
	report_pdf: "Preparing your PDF",
	download_vcard: "Preparing the contact card",
	create_custom_skill: "Saving a guide",
	create_dashboard: "Building a dashboard",
	create_dashboard_chart: "Adding a chart",
	save_dashboard: "Saving the dashboard",
	save_agent_dashboard: "Saving the dashboard",
	propose_agent: "Drafting an agent",
	save_agent: "Saving the agent",
	propose_routine: "Checking the routines",
	save_routine: "Working on a routine",
	my_settings: "Working on my settings",
	ask_agent: "Asking a teammate",
	update_wiki: "Updating the notes",
	validate_script: "Checking a script",
};

export const STEP_LABELS = {
	...OTHER_STEP_LABELS,
	...MEMORY_STEP_LABELS,
	...COMPUTER_STEP_LABELS,
};

// The plain words of a tool, with or without the "jarvis__" prefix; "Working" when there are none.
export function stepLabel(tool) {
	const id = String(tool || "").replace(TOOL_PREFIX, "");
	return Object.prototype.hasOwnProperty.call(STEP_LABELS, id) ? STEP_LABELS[id] : GENERIC_STEP;
}

// The host of a browse call, from args.host or the hostname of args.url; "" when neither is there.
function browseHost(args) {
	if (typeof args.host === "string" && args.host.trim()) return args.host.trim();
	if (typeof args.url !== "string" || !args.url.trim()) return "";
	try {
		return new URL(
			/^[a-z][a-z0-9+.-]*:\/\//i.test(args.url) ? args.url : `https://${args.url}`
		).hostname;
	} catch (e) {
		return "";
	}
}

// Press words: a key name that is plain letters or digits only, so nothing typed leaks in.
function pressPhrase(key) {
	return typeof key === "string" && /^[A-Za-z][A-Za-z0-9]{0,14}$/.test(key.trim())
		? `Pressing ${key.trim()}`
		: "Pressing a key";
}

const ACT_PHRASES = {
	click: "Clicking on the page",
	type: "Typing in a field",
	login: "Signing in",
	upload: "Attaching a file",
	select: "Choosing an option",
};

// The specific step of a computer tool, read from its arguments. Never shows a ref or typed text.
// "" for a tool that has no specific phrase.
export function computerStepPhrase(tool, args) {
	const id = String(tool || "").replace(TOOL_PREFIX, "");
	const a = args && typeof args === "object" ? args : {};
	if (id === "computer_browse") {
		const host = browseHost(a);
		return host ? `Opening ${host}` : "Opening a web page";
	}
	if (id === "computer_look") return "Reading the page";
	if (id === "computer_screenshot") return "Checking the screen";
	if (id === "computer_act") {
		if (a.action === "press") return pressPhrase(a.key);
		return ACT_PHRASES[a.action] || "Using the page";
	}
	return "";
}

// The label of a finished tool row, which may read its arguments: a computer tool says its
// real step. Every other row keeps its table label.
export function stepLabelFor(tool, args) {
	return computerStepPhrase(tool, args) || stepLabel(tool);
}

// The live "working" line (BASE-3 moment 1): ONE line of words made by code, never model text.
// A tool that works on a record type says which ("Looking up Sales Invoice"); {d} is that
// record type (or the report name). With none known the line is the plain word of STEP_LABELS
// ("Looking up records"), never a sentence with a hole in it.
const RECORD_PHRASES = {
	get_list: "Looking up {d}",
	query: "Looking up {d}",
	get_doc: "Opening {d}",
	get_schema: "Checking the {d} structure",
	run_report: "Running the {d} report",
	add_tag: "Tagging {d}",
	remove_tag: "Untagging {d}",
	assign_to: "Assigning {d}",
	share_doc: "Sharing {d}",
	create_doc: "Drafting a {d}",
	update_doc: "Updating {d}",
	submit_doc: "Submitting {d}",
	cancel_doc: "Cancelling {d}",
	delete_doc: "Deleting {d}",
	amend_doc: "Amending {d}",
};
// Tools that only the live line words (the agent's own tools, never a jarvis__ tool).
const LIVE_ONLY_LABELS = {
	compute: "Working out the numbers",
	bash: "Reading reference material",
	exec: "Reading reference material",
	browser: "Browsing the web",
	canvas: "Drawing the canvas",
	image_generate: "Generating your image",
	video_generate: "Generating your video",
	music_generate: "Generating your music",
};
// The argument that names the record type, by tool kind: a report tool carries a report name.
const TYPE_KEYS = ["doctype", "reference_doctype", "ref_doctype", "dt"];
const REPORT_KEYS = ["report_name", "report"];
const REPORT_TOOLS = new Set(["run_report", "query_report"]);
const SLOT_MAX = 60;

// One DocType-like name (letters, digits and spaces, at most SLOT_MAX characters), or "": the
// working line is trusted text, so a value that is a sentence, has punctuation, or reads like
// data is not a record type.
const SLOT_NAME = /^[\p{L}\p{N} ]+$/u;
function slotText(value) {
	if (typeof value !== "string") return "";
	const text = value.replace(/\s+/g, " ").trim();
	if (!text || text.length > SLOT_MAX || !SLOT_NAME.test(text)) return "";
	return text;
}

// A record's own name ("ITEM-0042", "SINV-2026-0007"): letters, digits, spaces and . _ / - only.
const RECORD_NAME = /^[\p{L}\p{N} ._/-]+$/u;
export function recordNameText(value) {
	if (typeof value !== "string") return "";
	const text = value.replace(/\s+/g, " ").trim();
	return text && text.length <= SLOT_MAX && RECORD_NAME.test(text) ? text : "";
}

// The record type (or report name) a tool works on. The arguments win when they carry one
// (a doctype, also inside a "doc" or "values" object); else what follows the tool name in the
// agent's own title of the call ("get_list Sales Invoice").
export function recordTypeOf(tool, args, title) {
	const id = String(tool || "").replace(TOOL_PREFIX, "");
	const a = args && typeof args === "object" ? args : null;
	if (a) {
		// A database query names its table in spec.from.
		if (id === "query" && a.spec && typeof a.spec === "object") {
			const hit = slotText(a.spec.from);
			if (hit) return hit;
		}
		const keys = REPORT_TOOLS.has(id) ? REPORT_KEYS : TYPE_KEYS;
		for (const key of keys) {
			const hit = slotText(a[key]);
			if (hit) return hit;
		}
		if (!REPORT_TOOLS.has(id)) {
			for (const inner of [a.doc, a.values]) {
				const hit = inner && typeof inner === "object" ? slotText(inner.doctype) : "";
				if (hit) return hit;
			}
		}
	}
	return titleDetail(tool, title);
}

function titleDetail(tool, title) {
	if (!title) return "";
	const raw = String(tool || "");
	const base = raw.replace(TOOL_PREFIX, "");
	const text = String(title);
	const rest = text.startsWith(raw)
		? text.slice(raw.length)
		: text.startsWith(base)
		? text.slice(base.length)
		: "";
	return slotText(rest);
}

// The words of a tool with its record type, no ending; "" when the tool has no record
// template or no record type is known. A finished row reads its real arguments here.
export function recordLine(tool, args, title) {
	const id = String(tool || "").replace(TOOL_PREFIX, "");
	const template = RECORD_PHRASES[id];
	const type = template ? recordTypeOf(tool, args, title) : "";
	if (!type) return "";
	// An opened record reads "Opening Item ITEM-0042" when its name is known.
	const name =
		id === "get_doc" && args && typeof args === "object" ? recordNameText(args.name) : "";
	return template.replace("{d}", () => (name ? `${type} ${name}` : type));
}

// The whole live line for a running tool, with its trailing ellipsis. `args` is optional: the
// live start event carries only the agent's title, a finished row carries its real arguments.
export function workingLine(tool, { args, title } = {}) {
	const id = String(tool || "").replace(TOOL_PREFIX, "");
	if (!id) return "";
	const words = recordLine(tool, args, title) || LIVE_ONLY_LABELS[id] || stepLabelFor(id, args);
	return `${words}\u2026`;
}
