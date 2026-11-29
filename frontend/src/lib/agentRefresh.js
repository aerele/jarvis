// Keeps an Agents screen fresh: a quiet re-read every 60 s and
// whenever the page comes back into view. Call it from setup; it stops with the component.
import { onBeforeUnmount } from "vue";

export function useAgentRefresh(refresh, { intervalMs = 60000 } = {}) {
	const tick = () => !document.hidden && refresh();
	const timer = setInterval(tick, intervalMs);
	document.addEventListener("visibilitychange", tick);
	window.addEventListener("focus", tick);
	onBeforeUnmount(() => {
		clearInterval(timer);
		document.removeEventListener("visibilitychange", tick);
		window.removeEventListener("focus", tick);
	});
}
