// What an agent may do, in two plain choices. The backend decides the real tool set from the
// choice (create_agent / update_agent `ability`); the screen never names a tool.
export const ABILITY_OPTIONS = [
	{
		value: "read",
		label: "Read only",
		text: "Reads records and runs reports.",
		lines: ["Reads records and runs reports"],
	},
	{
		value: "change",
		label: "Can make changes",
		text: "Also creates, updates, deletes, submits and cancels records.",
		lines: [
			"Reads records and runs reports",
			"Creates, updates, deletes, submits and cancels records",
			"Asks you before it changes anything",
		],
	},
];

export const DEFAULT_ABILITY = "read";

// The extras of a Read only or Can make changes agent: a switch each, saved with the agent.
// `key` is the field of update_agent and the AgentDTO; `on` is the default. A custom agent has none.
export const EXTRAS = [
	{
		key: "routines_enabled",
		label: "Routines",
		on: true,
		help: "It can set up routines for itself in its own chat.",
	},
	{
		key: "apps_enabled",
		label: "Connected apps",
		on: true,
		help: "It can use the apps you have connected.",
	},
	{
		key: "files_enabled",
		label: "Files and exports",
		on: false,
		help: "It can read uploaded files and make Excel and PDF files.",
	},
];

// The job sentences the create wizard offers. Each fills the textarea and stays editable.
export const JOB_STARTERS = [
	{
		label: "Follow up with customers",
		text: "Follow up with customers who have not replied or paid, and draft a short message for each one.",
	},
	{
		label: "Remind about overdue invoices",
		text: "Find overdue sales invoices every morning and remind me which customers to chase first.",
	},
	{
		label: "Watch stock levels",
		text: "Watch stock levels and tell me when an item runs low, with how much to reorder.",
	},
	{
		label: "Answer questions about my data",
		text: "Answer my questions about sales, purchases, stock and accounts using my ERP data.",
	},
];
