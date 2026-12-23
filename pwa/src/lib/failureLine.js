// A failed turn on one line (banner, notification): "title. reason. steps". When that is
// too long the reason goes, never the steps: the next step is what the reader acts on.
// Titles carry no full stop; reasons and steps do. A reason that quotes the sender stays
// off the line.
const SHORT_LINE = 140;
const closed = (s) => (!s || /[.!?\u2026)\]"\u201d]$/.test(s) ? s : `${s}.`);

export function failureLine({ headline, hint, card }) {
	const line = [closed(headline), closed(card?.quote ? "" : card?.reason || "")]
		.filter(Boolean)
		.join(" ");
	if (!hint) return line;
	const full = `${line} ${closed(hint)}`;
	return full.length <= SHORT_LINE ? full : `${closed(headline)} ${closed(hint)}`;
}
