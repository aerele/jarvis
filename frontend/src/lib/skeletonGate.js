// When a loading skeleton may show. Fast loads show nothing at all (no flicker); a skeleton that
// did show stays at least `minShowMs`, so it never blinks. A page's first load shows it at once,
// because the boot splash has just left and a blank column would follow it.
import { computed, onBeforeUnmount, ref, watch } from "vue";

export const SKELETON_DELAY_MS = 150;
export const SKELETON_MIN_SHOW_MS = 300;

// `loading` is a getter. `hold: true` keeps the skeleton up for the minimum after loading ends
// (only for a skeleton that is an overlay: it never delays what is underneath it).
export function useSkeletonGate(loading, { delay = SKELETON_DELAY_MS, hold = false } = {}) {
	const shown = ref(false);
	let shownAt = 0;
	let timer = null;
	const clear = () => {
		clearTimeout(timer);
		timer = null;
	};
	const show = () => {
		clear();
		shown.value = true;
		shownAt = Date.now();
	};
	watch(
		loading,
		(on) => {
			clear();
			if (on) {
				if (shown.value) return;
				if (delay <= 0) show();
				else timer = setTimeout(show, delay);
			} else if (!shown.value) {
				return;
			} else if (!hold) {
				shown.value = false;
			} else {
				const left = SKELETON_MIN_SHOW_MS - (Date.now() - shownAt);
				if (left <= 0) shown.value = false;
				else timer = setTimeout(() => (shown.value = false), left);
			}
		},
		{ immediate: true }
	);
	onBeforeUnmount(clear);
	// `visible`: draw the bars. With `hold`, also true while the minimum runs out.
	return { visible: computed(() => shown.value) };
}
