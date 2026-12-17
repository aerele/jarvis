// How many replies in a row failed for the same question (chat errors redesign E1).
// A retry never edits the failed reply: the server adds a new reply under the same question, so
// "tried 3 times" is the run of failed replies that ends at `index`, back to the user message.
// `isFailure(row)` says whether a reply counts (a cancelled one does not).
export function failStreak(rows, index, isFailure) {
	let n = 0;
	for (let i = index; i >= 0; i--) {
		const row = rows[i];
		if (row.role === "user") break;
		if (row.role !== "assistant") continue;
		if (!isFailure(row)) break;
		n++;
	}
	return n;
}
