// Fixture for the one-card specs: n realistic Task rows as the server stamps them (rowwise).
const TASKS = [
	["Chat reply finishes 90 s late on long tables", "#2898", "High", "Jarvis Chat"],
	["Copy reply pastes the code block header", "#2896", "Medium", "Jarvis Chat"],
	["Overdue list counts invoices with 0.01 left", "#2894", "High", "Money"],
];
export function taskCard(n = 47) {
	const records = Array.from({ length: n }, (_, i) => {
		const t = TASKS[i % TASKS.length];
		return {
			doctype: "Task",
			title: `${t[0]} ${i}`,
			rows: [
				{ label: "Subject", value: `${t[0]} ${i}` },
				{ label: "Issue", value: t[1] },
				{ label: "Priority", value: t[2] },
				{ label: "Project", value: t[3] },
				{ label: "Description", value: "Steps: ask, click, paste." },
			],
		};
	});
	return { kind: "batch_create", count: n, rows: [], records, rowwise: true };
}
