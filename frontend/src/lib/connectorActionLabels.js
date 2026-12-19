// Plain words for a connected-app call (the one `call_connector` tool). The row's tool_args are
// {connector: "github", action: "create_pull_request", args: {...}}; the person reads
// "Opened a pull request in aerele/jarvis", never the action name.

const BRAND = {
	github: "GitHub",
	gitlab: "GitLab",
	gmail: "Gmail",
	google_drive: "Google Drive",
	slack: "Slack",
	notion: "Notion",
	linear: "Linear",
	jira: "Jira",
};

const text = (v) => (typeof v === "string" || typeof v === "number" ? String(v).trim() : "");

/** "list_tags" -> "List tags". */
export function humanizeAction(action) {
	const words = text(action).replace(/[_-]+/g, " ").trim();
	return words ? words.charAt(0).toUpperCase() + words.slice(1) : "";
}

/** The app's name: the loaded connector's label, else the key in its usual case ("github" -> "GitHub"). */
export function connectorName(key, known) {
	const label = known && text(known.label);
	if (label) return label;
	const k = text(key);
	const brand = BRAND[k.toLowerCase()];
	if (brand) return brand;
	return k
		.replace(/[_-]+/g, " ")
		.trim()
		.replace(/\b\w/g, (c) => c.toUpperCase());
}

const repoOf = (a) => (text(a.owner) && text(a.repo) ? `${text(a.owner)}/${text(a.repo)}` : "");
const num = (a, ...keys) => {
	for (const k of keys) if (text(a[k])) return text(a[k]);
	return "";
};
const inRepo = (a) => (repoOf(a) ? ` in ${repoOf(a)}` : "");
const plural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;

// action -> [past, present]; each gets the call's args and returns the phrase.
const GITHUB = {
	create_pull_request: [
		(a) => `Opened a pull request${inRepo(a)}`,
		(a) => `Open a pull request${inRepo(a)}`,
	],
	create_issue: [(a) => `Opened an issue${inRepo(a)}`, (a) => `Open an issue${inRepo(a)}`],
	issue_write: [(a) => `Opened an issue${inRepo(a)}`, (a) => `Open an issue${inRepo(a)}`],
	add_issue_comment: [
		(a) =>
			num(a, "issue_number")
				? `Commented on #${num(a, "issue_number")}${inRepo(a)}`
				: `Commented on an issue${inRepo(a)}`,
		(a) =>
			num(a, "issue_number")
				? `Comment on #${num(a, "issue_number")}${inRepo(a)}`
				: `Comment on an issue${inRepo(a)}`,
	],
	create_or_update_file: [
		(a) => (text(a.path) ? `Changed ${text(a.path)}` : `Changed a file${inRepo(a)}`),
		(a) => (text(a.path) ? `Change ${text(a.path)}${inRepo(a)}` : `Change a file${inRepo(a)}`),
	],
	push_files: [(a) => pushPhrase("Pushed", a), (a) => pushPhrase("Push", a)],
	create_branch: [
		(a) =>
			text(a.branch) ? `Created branch ${text(a.branch)}` : `Created a branch${inRepo(a)}`,
		(a) =>
			text(a.branch)
				? `Create branch ${text(a.branch)}${inRepo(a)}`
				: `Create a branch${inRepo(a)}`,
	],
	merge_pull_request: [
		(a) =>
			num(a, "pullNumber", "pull_number")
				? `Merged #${num(a, "pullNumber", "pull_number")}${inRepo(a)}`
				: `Merged a pull request${inRepo(a)}`,
		(a) =>
			num(a, "pullNumber", "pull_number")
				? `Merge #${num(a, "pullNumber", "pull_number")}${inRepo(a)}`
				: `Merge a pull request${inRepo(a)}`,
	],
	get_file_contents: [
		(a) => (text(a.path) ? `Read ${text(a.path)}` : `Read a file${inRepo(a)}`),
		(a) => (text(a.path) ? `Read ${text(a.path)}` : `Read a file${inRepo(a)}`),
	],
	search_code: [() => "Searched code", () => "Search code"],
	list_pull_requests: [
		(a) => `Listed pull requests${inRepo(a)}`,
		(a) => `List pull requests${inRepo(a)}`,
	],
	pull_request_read: [
		(a) =>
			num(a, "pullNumber", "pull_number")
				? `Read pull request #${num(a, "pullNumber", "pull_number")}`
				: `Read a pull request${inRepo(a)}`,
		(a) =>
			num(a, "pullNumber", "pull_number")
				? `Read pull request #${num(a, "pullNumber", "pull_number")}`
				: `Read a pull request${inRepo(a)}`,
	],
	issue_read: [
		(a) =>
			num(a, "issue_number")
				? `Read issue #${num(a, "issue_number")}`
				: `Read an issue${inRepo(a)}`,
		(a) =>
			num(a, "issue_number")
				? `Read issue #${num(a, "issue_number")}`
				: `Read an issue${inRepo(a)}`,
	],
	list_issues: [(a) => `Listed issues${inRepo(a)}`, (a) => `List issues${inRepo(a)}`],
	search_issues: [() => "Searched issues", () => "Search issues"],
};

function pushPhrase(verb, a) {
	const n = Array.isArray(a.files) ? a.files.length : 0;
	const what = n ? plural(n, "file") : "files";
	return `${verb} ${what}${text(a.branch) ? ` to ${text(a.branch)}` : inRepo(a)}`;
}

const TABLE = { github: GITHUB };

/**
 * The plain phrase for one action. tense: "past" (a finished row) or "present" (a card
 * asking first). An action the table does not know is humanized, in either tense.
 */
export function connectorActionPhrase(connector, action, args, tense = "past") {
	const a = args && typeof args === "object" ? args : {};
	const entry = TABLE[text(connector).toLowerCase()]?.[text(action)];
	if (entry) return entry[tense === "present" ? 1 : 0](a);
	return humanizeAction(action);
}

/** "GitHub: Opened a pull request in aerele/jarvis" from a call_connector row's tool_args. */
export function connectorRowLabel(toolArgs, { tense = "past", known = null } = {}) {
	const t = toolArgs && typeof toolArgs === "object" ? toolArgs : {};
	const name = connectorName(t.connector, known);
	const phrase = connectorActionPhrase(t.connector, t.action, t.args, tense);
	if (!phrase) return name;
	return name ? `${name}: ${phrase}` : phrase;
}

/**
 * Title for a connector call that failed: "GitHub could not open a pull request in
 * aerele/jarvis". Built from the present phrase, so it never reads "Opened ... didn't run".
 */
export function connectorFailedTitle(toolArgs, { known = null } = {}) {
	const t = toolArgs && typeof toolArgs === "object" ? toolArgs : {};
	const name = connectorName(t.connector, known) || "The app";
	const phrase = connectorActionPhrase(t.connector, t.action, t.args, "present");
	if (!phrase) return `${name} did not answer`;
	return `${name} could not ${phrase.charAt(0).toLowerCase()}${phrase.slice(1)}`;
}

/**
 * The connector key and action out of a parked call's backend summary
 * ("call_connector connector=github action=create_issue"), or null for any other text.
 */
export function parsePendingConnectorSummary(summary) {
	const s = String(summary || "");
	if (!/^(jarvis__)?call_connector\b/.test(s)) return null;
	const connector = /\bconnector=([\w.-]+)/.exec(s);
	const action = /\baction=([\w.-]+)/.exec(s);
	if (!connector && !action) return null;
	return { connector: connector ? connector[1] : "", action: action ? action[1] : "" };
}
