// The server answers some reads from its cache and fetches newer values in a background job.
// This asks again after each of `waitsMs`, then stops. The caller decides when to ask again
// and must call `clear` when the page is left.
export function useReread(waitsMs, read) {
	let used = 0;
	let timer = null;

	function clear() {
		clearTimeout(timer);
		timer = null;
	}
	return {
		clear,
		// Call at the start of every read. Any read but a re-read starts the count over.
		begin(isReread) {
			clear();
			used = isReread ? used + 1 : 0;
		},
		// Plans the next read; false when all the waits are used up.
		again() {
			if (used >= waitsMs.length) return false;
			timer = setTimeout(read, waitsMs[used]);
			return true;
		},
		isWaiting: () => timer !== null,
	};
}
