// The ONE place a tool name becomes words for a person: the live step line, the expanded
// list of a finished turn, the chat card headline and the shared-chat tool row all read it.
// A tool with no entry reads "Working", so a tool name (or a name with underscores) can
// never reach the screen. Static wording only: the live line adds the record type itself
// ("Fetching Sales Invoice records") on top of the templates in ChatView.
import { COMPUTER_STEP_LABELS } from "./computerSteps.js";

export const GENERIC_STEP = "Working";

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
	const id = String(tool || "").replace(/^jarvis__/, "");
	return Object.prototype.hasOwnProperty.call(STEP_LABELS, id) ? STEP_LABELS[id] : GENERIC_STEP;
}

// The label of a finished tool row, which may read its arguments: a computer_act row with
// action "login" is the sign-in step. Every other row keeps its table label.
export function stepLabelFor(tool, args) {
	const id = String(tool || "").replace(/^jarvis__/, "");
	if (id === "computer_act" && args && typeof args === "object" && args.action === "login") {
		return "Signing in";
	}
	return stepLabel(tool);
}
