// A failed turn on one line (banner, notification): "title. reason", and the steps only
// while the whole line stays short. Titles carry no full stop; reasons and steps do. A
// reason that quotes the sender stays off the line.
const SHORT_LINE = 140;
const closed = (s) => (!s || /[.!?]$/.test(s) ? s : `${s}.`);

export function failureLine({ headline, hint, card }) {
	const line = [closed(headline), closed(card?.quote ? "" : card?.reason || "")]
		.filter(Boolean)
		.join(" ");
	const full = hint ? `${line} ${hint}` : line;
	return full.length <= SHORT_LINE ? full : line;
}
