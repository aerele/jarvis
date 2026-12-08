// The fit guard of the phone month cells: a net figure that is wider than its cell shows its
// cap glyph (the `.cap` element) and hides the digits, so a figure is never cut. No CSS rule can
// promise that under a fallback font for the minus sign, the user's text spacing or a larger
// text size, so the widths are measured. Phone Month only.
import { onBeforeUnmount, onMounted, watch } from "vue";

// root: ref of the calendar section. active: () => boolean, true in the phone month view.
// sources: reactive sources that change what the cells draw (a run follows each render).
export function useFigureFit(root, active, sources = []) {
	let observer = null;
	let listening = false;

	// The class is set AND removed here (a figure that fits again shows its value again). A
	// figure with no cap (a dash) is never marked: there would be nothing to show. All widths are
	// read first (fractional, from getBoundingClientRect), then the classes are written, so a
	// font swap that flips many cells costs one layout, not one per cell.
	function run() {
		const section = root.value;
		if (!section || !active()) return;
		const figures = [...section.querySelectorAll(".net-short")];
		const wide = figures.map((figure) => {
			const value = figure.querySelector(".value");
			const cap = figure.querySelector(".cap");
			return (
				!!value &&
				!!cap?.textContent &&
				value.getBoundingClientRect().width > figure.getBoundingClientRect().width
			);
		});
		figures.forEach((figure, i) => figure.classList.toggle("too-wide", wide[i]));
	}

	// A hidden `.value` keeps its own width (it is position: absolute, not display: none), so
	// the test is stable and a run never changes the box another run measures.
	function observe() {
		observer?.disconnect();
		observer = null;
		const section = root.value;
		if (!section || !active() || typeof ResizeObserver === "undefined") return;
		observer = new ResizeObserver(run);
		const grid = section.querySelector(".grid");
		if (grid) observer.observe(grid);
		for (const value of section.querySelectorAll(".net-short .value")) observer.observe(value);
	}

	// The Inter web font swaps in after the first render and changes every width.
	const onFonts = () => run();
	function listen() {
		const fonts = typeof document === "undefined" ? null : document.fonts;
		if (!fonts || listening === active()) return;
		listening = active();
		if (listening) {
			fonts.addEventListener?.("loadingdone", onFonts);
			fonts.ready?.then(() => (listening ? run() : undefined));
		} else fonts.removeEventListener?.("loadingdone", onFonts);
	}
	function stop() {
		observer?.disconnect();
		observer = null;
		if (listening) {
			document.fonts?.removeEventListener?.("loadingdone", onFonts);
			listening = false;
		}
	}

	// Runs after a render (the watch is flush: "post") and once after mount.
	function refresh() {
		if (active()) {
			listen();
			observe();
			run();
		} else stop();
	}
	watch([active, ...sources], refresh, { flush: "post" });
	onMounted(refresh);
	onBeforeUnmount(stop);
	return { run };
}
