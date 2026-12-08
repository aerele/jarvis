// What every agent may do, in plain lines (one level: Amendments 21). The backend decides the real
// tool set; the screen never names a tool.
export const ABILITY_LINES = [
	"Reads records and runs reports",
	"Creates, updates, deletes, submits and cancels records",
	"Asks you before it changes anything",
];

// The extras of an agent: a switch each, saved with the agent.
// `key` is the field of update_agent and the AgentDTO; `on` is the default. A legacy custom agent has only the routines switch.
// Apps are not a switch: each agent has its own list of apps (AgentDTO.apps).
export const EXTRAS = [
	{
		key: "routines_enabled",
		label: "Routines",
		on: true,
		help: "It can set up routines for itself in its own chat.",
	},
	{
		key: "web_enabled",
		label: "Web search",
		on: true,
		help: "It can search the web and read public pages.",
		// shown only while the workspace offers it (agent.web_available)
		needs: "web_available",
	},
	{
		key: "email_enabled",
		label: "Email",
		on: false,
		help: "It can send emails. Each one asks you first.",
		// said under the switch while it is on and the server says no outgoing account can send
		// (agent.email_ready === false; an older server without the key says nothing)
		notReady: {
			key: "email_ready",
			text: "Email is not set up on this site yet, so emails cannot be sent. Ask an administrator to add an outgoing email account.",
		},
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
