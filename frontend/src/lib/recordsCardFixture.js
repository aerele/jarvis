// Fixture for the one-card specs: n realistic Task rows as the server stamps them (rowwise).
const TASKS = [
	["Chat reply finishes 90 s late on long tables", "#2898", "High", "Jarvis Chat"],
	["Copy reply pastes the code block header", "#2896", "Medium", "Jarvis Chat"],
	["Overdue list counts invoices with 0.01 left", "#2894", "High", "Money"],
	["Stock ledger report times out on 50k rows", "#2891", "Urgent", "Stock"],
	["Payment entry draft loses the cost center", "#2889", "Medium", "Money"],
	["Approval card shows the old amount after edit", "#2887", "High", "Approvals"],
	["Agent panel flashes empty on reload", "#2884", "Low", "Agents"],
	["Sales order print leaves out the tax rows", "#2882", "Medium", "Selling"],
	["Search box ignores the underscore in item codes", "#2880", "Low", "Stock"],
];
// What the server adds to a card: the background limit and how many rows it test-saved first.
export const BACKGROUND_OVER = 20;
const WHERE = [
	"",
	" on mobile",
	" in dark mode",
	" after reload",
	" in the PWA",
	" for new sites",
	" on slow links",
	" with two tabs open",
	" after a deploy",
	" in Safari",
	" on the Pro plan",
	" for guests",
];
const titleOf = (t, i) => {
	const cycle = Math.floor(i / TASKS.length);
	return t[0] + WHERE[cycle % WHERE.length] + (cycle >= WHERE.length ? ` (${cycle})` : "");
};
export function taskCard(n = 47, extra = {}) {
	const records = Array.from({ length: n }, (_, i) => {
		const t = TASKS[i % TASKS.length];
		return {
			doctype: "Task",
			title: titleOf(t, i),
			rows: [
				{ label: "Subject", value: titleOf(t, i) },
				{ label: "Issue", value: t[1] },
				{ label: "Priority", value: t[2] },
				{ label: "Project", value: t[3] },
				{ label: "Description", value: "Steps: ask, click, paste." },
			],
		};
	});
	return { kind: "batch_create", count: n, rows: [], records, rowwise: true, ...extra };
}
