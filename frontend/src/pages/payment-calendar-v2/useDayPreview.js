import { onBeforeUnmount, reactive, shallowRef } from "vue";
import { getList } from "@/api/paymentCalendarV2";
import { canOpenList, SIDES } from "./figures";

export const PREVIEW_ROWS = 5;
const OPEN_DELAY_MS = 300;
// Long enough to move the pointer from the day onto the popup.
const CLOSE_DELAY_MS = 150;

// The invoice popup of a hovered day: which day it shows, and one short list read per side. An answer
// is kept until the calendar figures it belongs to are refreshed.
export function useDayPreview() {
	const shown = shallowRef(null);
	const answers = reactive(new Map());
	let timer;

	onBeforeUnmount(close);

	return { shown, answerOf, enter, keep, leave, close };

	function enter(event, date, day, book) {
		if (event.pointerType !== "mouse") return;
		clearTimeout(timer);
		const anchor = event.currentTarget;
		const sides = previewSides(date, day, book);
		if (!sides.length) return leave();
		timer = setTimeout(() => {
			window.addEventListener("keydown", closeOnEscape);
			window.addEventListener("scroll", close, true);
			shown.value = { date, day, book, anchor, sides };
			sides.forEach((side) => read(book, date, side));
		}, OPEN_DELAY_MS);
	}

	function keep() {
		clearTimeout(timer);
	}

	function leave() {
		clearTimeout(timer);
		timer = setTimeout(close, CLOSE_DELAY_MS);
	}

	function close() {
		clearTimeout(timer);
		window.removeEventListener("keydown", closeOnEscape);
		window.removeEventListener("scroll", close, true);
		shown.value = null;
	}

	function closeOnEscape(event) {
		if (event.key === "Escape") close();
	}

	function answerOf(side) {
		return shown.value && answers.get(keyOf(shown.value.book, shown.value.date, side));
	}

	async function read(book, date, side) {
		const key = keyOf(book, date, side);
		if (answers.has(key) && !answers.get(key).failed) return;
		answers.set(key, { loading: true });
		const { company, view } = book;
		const result = await getList({
			company,
			kind: "day",
			side,
			view,
			date,
			page_size: PREVIEW_ROWS,
		});
		// A list that is still being calculated has no rows. The day's dialog waits for it; a popup does not.
		answers.set(key, result.ok && result.data.rows ? { list: result.data } : { failed: true });
	}
}

export function previewSides(date, day, book) {
	return SIDES.filter(
		(side) => day?.[side]?.count > 0 && canOpenList({ kind: "day", side }, book)
	);
}

function keyOf(book, date, side) {
	return [book.company, book.view, book.as_of?.at, date, side].join("|");
}
