// The loader row's step word stays on screen at least `minMs`. Words that arrive sooner
// wait; only the newest waiting one is kept, the ones in between are dropped.

/**
 * @param {(word: string) => void} show  paints a word
 * @param {{minMs?: number}} [opts]
 */
export function createWordGate(show, { minMs = 2000 } = {}) {
	let shownAt = 0;
	let current = null;
	let pending = null;
	let timer = null;

	function paint(word) {
		current = word;
		shownAt = Date.now();
		show(word);
	}
	function flush() {
		timer = null;
		const next = pending;
		pending = null;
		if (next != null && next !== current) paint(next);
	}
	return {
		push(word) {
			if (word == null || word === "") return;
			if (word === current) {
				pending = null; // back to the word on screen: nothing to swap to
				return;
			}
			const wait = shownAt + minMs - Date.now();
			if (current == null || wait <= 0) {
				pending = null;
				if (timer) clearTimeout(timer);
				timer = null;
				paint(word);
				return;
			}
			pending = word;
			if (!timer) timer = setTimeout(flush, wait);
		},
		reset() {
			if (timer) clearTimeout(timer);
			timer = null;
			pending = null;
			current = null;
			shownAt = 0;
		},
	};
}
