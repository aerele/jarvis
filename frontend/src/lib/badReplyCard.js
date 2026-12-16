// Which reply shows the "What went wrong?" card after a thumbs tap. `current` is the reply that
// has it open now (or ""), `name` the reply tapped, `next` its new reaction ("good" | "bad" | "").
// Bad opens it; Good or clearing closes it for that reply; other replies keep theirs.
export function badCardAfterTap(current, name, next) {
	if (next === "bad") return name;
	return current === name ? "" : current;
}
