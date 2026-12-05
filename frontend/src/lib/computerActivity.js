// Plain words for the person's own recent computer actions (list_computer_activity rows
// {at, kind, target, ok}). The kind is a word key from the server; an unknown kind reads as a
// generic line so a raw key never reaches the screen.
const WORDS = {
	browse: "Opened a page",
	act: "Used a page",
	look: "Looked at a page",
	login: "Signed in",
	shell: "Ran a command",
	save: "Saved a file",
	file: "Worked with a file",
	open: "Opened the computer",
	close: "Closed the computer",
	save_work: "Kept the work folder",
	restore_work: "Brought back the work folder",
};
// The server sends a target only for browse and login (the site). Show it for those only.
const SHOWS_TARGET = new Set(["browse", "login"]);

export function activityLine(row) {
	const word = WORDS[row && row.kind] || "Used the computer";
	const target = row && row.target && SHOWS_TARGET.has(row.kind) ? ` · ${row.target}` : "";
	return `${word}${target}${row && row.ok === false ? " · did not work" : ""}`;
}
