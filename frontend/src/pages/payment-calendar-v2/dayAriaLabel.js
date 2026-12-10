import { __ } from "@/lib/i18n";
import { basisMasked, basisTitle, emptyDay, openFigure, SIDES } from "./figures";

export function dayAriaLabel(date, day, book, basis, format) {
	const label = format.date(date, { weekday: "long", month: "long", day: "numeric" });
	if (!day) return label;
	if (SIDES.every((side) => basisMasked(book, side))) {
		return book.view === "due"
			? __("{0}. Hidden: you do not have permission to view Due Date.", [label])
			: __("{0}. Hidden: you do not have permission to view Posting Date.", [label]);
	}
	if (emptyDay(day, book?.access)) return __("{0}. No invoices.", [label]);
	const full = (side) => (day[side]?.count === 0 ? __("none") : format.money(day[side]?.grand));
	const open = (side) =>
		day[side]?.count === 0 && day[side]?.outstanding != null
			? __("none")
			: openFigure(day[side], book, side, format).text;
	return __(
		"{0}. Grand Total: Pay {1}, Receive {2}. Outstanding: Pay {3}, Receive {4}. Net ({5}): {6}.",
		[
			label,
			full("payable"),
			full("receivable"),
			open("payable"),
			open("receivable"),
			basisTitle(basis),
			format.money(day.difference[basis], { signed: true }),
		]
	);
}
