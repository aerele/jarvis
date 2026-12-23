// The rows of a many-records card as a save would leave them (tax, totals), read from the server a
// few at a time, plus where the side preview docks. The server tries each row and rolls it back
// (about 0.1 s a row), so one request runs at a time and a row is asked for once.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as api from "@/api";

export const BATCH = 5; // the server's limit for one call
export const DOCK_ID = "jv-record-dock";
// Beside the chat only when both sides stay readable: 1100 / 2.618 = 420 for the preview, 680 for the chat.
export const MIN_HOST = 1100;
export const sideWidth = (host) => Math.round(host / 2.618);

export function useRowPreviews(props, listEl) {
	const previews = ref({});
	const dock = ref(null);
	const dockWidth = ref(0);
	const totals = computed(() =>
		Object.fromEntries(Object.entries(previews.value).map(([i, p]) => [i, p.total]))
	);
	let queue = []; // the opened row goes first
	let busy = false;
	let asked = []; // the rows of the call in flight
	let gone = false;

	async function pump() {
		if (busy || gone || !queue.length) return;
		busy = true;
		const token = props.token;
		const rows = queue.splice(0, BATCH);
		asked = rows;
		try {
			const r = await api.rowsPreview(token, props.conversation, rows);
			const got = (r && r.ok && r.data && r.data.previews) || {};
			// a reply for a card this one replaced is dropped
			if (token === props.token) {
				const failed = Object.fromEntries(rows.map((i) => [i, { failed: true }]));
				previews.value = { ...previews.value, ...failed, ...got };
			}
		} catch (e) {
			if (token === props.token)
				previews.value = {
					...previews.value,
					...Object.fromEntries(rows.map((i) => [i, { failed: true }])),
				};
		} finally {
			busy = false;
			asked = [];
			pump();
		}
	}
	function load(i) {
		const has = previews.value[i];
		// a row read during a run was not tried: opening it again asks again
		if ((has && (has.checked || has.error)) || asked.includes(i)) return;
		queue = [i, ...queue.filter((x) => x !== i)];
		pump();
	}
	// The rows in view that have no total yet; rows scrolled past are dropped from the queue.
	function loadTotals() {
		const list = listEl.value;
		if (!list) return;
		const top = list.scrollTop;
		const end = top + list.clientHeight;
		const base = list.offsetTop;
		queue = [...list.querySelectorAll("[data-row]")]
			.filter((el) => {
				const y = el.offsetTop - base;
				return y + el.offsetHeight > top && y < end;
			})
			.map((el) => Number(el.dataset.row))
			.filter((i) => !previews.value[i] && !asked.includes(i));
		pump();
	}

	function measure() {
		const el = document.getElementById(DOCK_ID);
		const host = el && el.parentElement ? el.parentElement.clientWidth : 0;
		dock.value = host >= MIN_HOST ? el : null;
		dockWidth.value = dock.value ? sideWidth(host) : 0;
	}
	let watcher = null;
	onMounted(() => {
		measure();
		const el = document.getElementById(DOCK_ID);
		if (el && el.parentElement && typeof ResizeObserver !== "undefined") {
			watcher = new ResizeObserver(measure);
			watcher.observe(el.parentElement);
		}
	});
	onBeforeUnmount(() => {
		gone = true;
		if (watcher) watcher.disconnect();
	});
	watch(
		() => props.token,
		() => {
			previews.value = {};
			queue = [];
		}
	);
	return { previews, totals, dock, dockWidth, load, loadTotals };
}
