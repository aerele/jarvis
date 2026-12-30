import { onBeforeUnmount, reactive, shallowRef } from "vue";
import { getList } from "@/api/paymentCalendarV2";
import { canOpenList, SIDES } from "./figures";

export const PREVIEW_ROWS = 5;
const OPEN_DELAY_MS = 300;
// Long enough to move the pointer from the day onto the popup.
const CLOSE_DELAY_MS = 150;

// The invoice popup of a hovered day: which day it shows, and one short list read per side. An answer
// is kept until the pointer opens a day of other calendar figures.
// `onRefused` hears that the user may no longer see ledger figures, as from every other list read.
export function useDayPreview(onRefused) {
	const shown = shallowRef(null);
	const answers = reactive(new Map());
	let answersOf;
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
			window.addEventListener("scroll", closeOnScroll, true);
			window.addEventListener("resize", close);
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
		window.removeEventListener("scroll", closeOnScroll, true);
		window.removeEventListener("resize", close);
		shown.value = null;
	}

	function closeOnEscape(event) {
		if (event.key === "Escape") close();
	}

	// The page scrolled away from the day. A long popup scrolls itself.
	function closeOnScroll(event) {
		if (!event.target.closest?.(".pcal2-preview")) close();
	}

	function answerOf(side) {
		return shown.value && answers.get(keyOf(shown.value.book, shown.value.date, side));
	}

	async function read(book, date, side) {
		if (answersOf !== book) answers.clear();
		answersOf = book;
		const key = keyOf(book, date, side);
		const known = answers.get(key);
		if (known && !known.failed && !isPreparing(known.list)) return;
		// Rows whose outstanding amounts were not ready stay on screen while they are read again.
		if (!known?.list) answers.set(key, { loading: true });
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
		if (answersOf !== book) return;
		if (result.code === "ledger_scope") {
			close();
			return onRefused(result.code);
		}
		answers.set(key, result.ok && result.data.rows ? { list: result.data } : { failed: true });
	}
}

export function previewSides(date, day, book) {
	return SIDES.filter(
		(side) => day?.[side]?.count > 0 && canOpenList({ kind: "day", side }, book)
	);
}

function isPreparing(list) {
	return list?.open_state === "preparing";
}

function keyOf(book, date, side) {
	return [book.company, book.view, book.as_of?.at, date, side].join("|");
}
