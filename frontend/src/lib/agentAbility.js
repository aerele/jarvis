// What an agent may do, in two plain choices. The backend decides the real tool set from the
// choice (create_agent / update_agent `ability`); the screen never names a tool.
export const ABILITY_OPTIONS = [
	{
		value: "read",
		label: "Read only",
		text: "It reads your ERP data and answers.",
		lines: ["Reads your ERP data", "Answers your questions"],
	},
	{
		value: "change",
		label: "Can make changes",
		text: "It can also add comments, create and update records and send email. It asks you first.",
		lines: [
			"Reads your ERP data",
			"Adds comments and tags",
			"Creates and updates records",
			"Sends email",
			"Asks you before it changes or sends anything",
		],
	},
];

export const DEFAULT_ABILITY = "read";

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
