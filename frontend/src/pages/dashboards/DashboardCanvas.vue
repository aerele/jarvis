<template>
	<div class="relative flex h-full min-h-0 w-full flex-col">
		<!-- §3.8 empty state - builder: "ask in chat"; view: "this is empty" -->
		<div
			v-if="!html"
			class="flex flex-1 flex-col items-center justify-center gap-3 px-8 text-center"
		>
			<FeatherIcon name="bar-chart-2" class="size-7.5 text-ink-gray-5" />
			<div class="flex flex-col items-center gap-1">
				<span class="text-lg font-medium text-ink-gray-8">
					{{
						mode === "builder"
							? "Nothing on the canvas yet"
							: "This dashboard is empty"
					}}
				</span>
				<span class="text-p-base text-ink-gray-6">
					{{
						mode === "builder"
							? "Ask for a dashboard in the chat below."
							: "It has no saved content to show."
					}}
				</span>
			</div>
		</div>

		<!-- §3.8 error + retry (srcdoc assembly / echarts chunk load failed) -->
		<div
			v-else-if="buildError"
			class="flex flex-1 flex-col items-center justify-center gap-3 px-8 text-center"
		>
			<ErrorMessage :message="buildError" />
			<Button label="Retry" :loading="building" @click="rebuild" />
		</div>

		<template v-else>
			<!-- A page error never hides the tiles that did render: banner only. -->
			<div v-if="pageError" class="flex items-center gap-3 px-4 py-2">
				<!-- Text, never ErrorMessage: it renders v-html and this text comes from the sandboxed page. -->
				<div role="alert" class="whitespace-pre-line text-sm text-ink-red-4">
					Part of this dashboard stopped working. Ask {{ brand.agentName }} to fix it.
					Detail: {{ pageError }}
				</div>
				<Button label="Retry" size="sm" :loading="building" @click="rebuild" />
			</div>
			<!-- sandbox: allow-scripts ONLY (no allow-same-origin, no allow-popups) -
			     paired with the srcdoc CSP (no network, inline-only) the dashboard
			     runs fully isolated; all data arrives over postMessage, and link
			     clicks are relayed to onMessage, which opens allowlisted ones. -->
			<!-- v-if="doc": render only once the real document exists, so the frame
			     never mounts on an empty srcdoc it would have to navigate away from
			     (that empty-first-navigation is intermittently dropped on a cold load,
			     stranding the frame blank). Paired with :key="frameKey", each element
			     boots exactly one document in its lifetime. -->
			<iframe
				v-if="doc"
				ref="frame"
				:key="frameKey"
				:data-key="frameKey"
				:srcdoc="doc"
				sandbox="allow-scripts"
				class="w-full border-0"
				:class="mode === 'view' ? '' : 'min-h-0 flex-1'"
				:style="mode === 'view' ? { height: frameH + 'px' } : null"
				title="Dashboard canvas"
			/>
			<div
				v-if="loading"
				class="absolute inset-0 flex items-center justify-center bg-surface-white/60"
			>
				<JvSpinner :size="48" />
			</div>
		</template>
	</div>
</template>

<script setup>
// DashboardCanvas - the sandboxed dashboard surface, shared by the builder
// (mode="builder": fixed pane, sources executed ad-hoc via preview_dashboard_source
// from the spec the HTML itself declares) and the saved view page (mode="view":
// iframe grows to its content, sources executed by name via run_dashboard_source -
// the SERVER-stored spec is authoritative and the frame's spec is ignored).
// The srcdoc is assembled by lib/dashboardSrcdoc (CSP + bridge runtime); the
// echarts source only loads (dynamic ?raw import, its own chunk) when the
// html actually references echarts. The named dashboard theme (--jd-* vars)
// owns the canvas look; switching it rebuilds the document.
import { ref, watch, onBeforeUnmount } from "vue";
import { Button, ErrorMessage, FeatherIcon } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import { buildSrcdoc, parseSourcesBlock, parseFiltersBlock } from "@/lib/dashboardSrcdoc";
import { openDeskLink } from "@/lib/dashboardLinks";
import { loadEchartsSource } from "@/lib/dashboardEcharts";
import { THEMES, DEFAULT_THEME, themeKey } from "@/lib/dashboardThemes";
import { loadCaptureLib, downloadPng, downloadPdf } from "@/lib/dashboardExport";
import { runDashboardSource, previewDashboardSource } from "@/api/dashboards";
import {
	appliedFilterValues,
	defsKey,
	scrubDefs,
	scrubHtml,
	specFilterNames,
} from "@/lib/dashboardFilterDefaults";
import { LOOKUP_TIMEOUT_MS } from "@/composables/useFilterSnapshot";
import { errMessage as errMsg, errHtml } from "@/lib/errors";
import { brand } from "@/branding";

const props = defineProps({
	mode: { type: String, default: "builder" }, // "builder" | "view"
	html: { type: String, default: "" },
	dashboard: { type: Object, default: null }, // view mode: {name} at minimum
	caps: { type: Object, default: () => ({}) },
	// Named render theme (lib/dashboardThemes key or DocType label). The canvas
	// look belongs to the dashboard, not the app shell - app dark mode does not
	// restyle it, the picker does.
	theme: { type: String, default: DEFAULT_THEME },
	filters: { type: Object, default: () => ({}) }, // {fieldname: value} from the filter bar
	// {fieldname: {value, label}}: the bar's display labels of picked Link values,
	// served to the frame through jarvis.filters(). A value with none shows raw.
	filterLabels: { type: Object, default: () => ({}) },
	// Filter snapshot gate. The host settles `$user_default` lookups before the
	// frame may build: `filtersFor` is the defsKey of the filter set its values
	// were resolved for ("" while a lookup runs). Absent = no gate (static host).
	filtersFor: { type: String, default: undefined },
	// Fieldnames whose default lookup failed and nobody has resolved yet. Sources
	// that bind one never run; they tell the tile to choose a value instead.
	filtersFailed: { type: Array, default: () => [] },
	// view mode: the detail's stored source rows [{source_name, tool, spec: JSON}]
	storedSources: { type: Array, default: () => [] },
});

// sources: the parsed #jarvis-sources list (save-dialog preview + payload);
// filters: the parsed #jarvis-filters list (filter bar definitions);
// state: "empty" | "loading" | "ready" | "error" for hosts that care.
const emit = defineEmits(["sources", "filters", "state", "filter-error"]);
let filterDefs = [];

const frame = ref(null);
const doc = ref("");
const loading = ref(false);
const building = ref(false);
const buildError = ref("");
// First uncaught error from the page script. Shown as a banner, never replaces the frame.
const pageError = ref("");
const frameH = ref(480); // view mode: grown by the iframe's height frames
// Bumped on every (re)build so the iframe REMOUNTS, not just re-`srcdoc`s. A
// re-drive (e.g. returning to a builder tab that ran hidden at 0x0) often
// rebuilds a byte-identical document; assigning the same string to :srcdoc is a
// no-op in Vue and would not reload the frame, leaving the 0x0 charts blank. A
// changing :key forces a fresh element that boots against the now-visible size.
const frameKey = ref(0);

function postToFrame(msg) {
	const fw = frame.value && frame.value.contentWindow;
	if (fw) fw.postMessage({ jarvis: 1, ...msg }, "*");
}

// ── srcdoc assembly ──────────────────────────────────────────────────────────
// rebuild() is async (it awaits the echarts chunk) and fires from three racing
// triggers: the html watcher, the theme watcher, and the builder page's
// tab-visibility re-drive. Without ordering, a SLOWER earlier rebuild can
// resolve last and reassign `doc` after a newer one already booted its iframe -
// re-navigating the frame to a stale document, which is the intermittent blank
// canvas. `rebuildSeq` is that ordering: each call takes a ticket and a call
// that has been superseded across its await bails instead of clobbering.
let readyTimer = null;
let rebuildSeq = 0;
// True while rebuild() found the filter snapshot unsettled and built nothing.
let held = false;
let holdTimer = null;
const HOLD_LIMIT_MS = LOOKUP_TIMEOUT_MS + 2000;
// Data-phase loading (the spinner): live dashboards keep spinning past the
// iframe's DOM-parse `ready` until their first data batch resolves; static
// dashboards (no declared sources) have nothing more to wait for.
let readyFired = false;
let firstDataSettled = false;
let hasSources = false;
let pendingData = 0;

function stopLoading() {
	loading.value = false;
	clearTimeout(readyTimer);
}

async function rebuild() {
	if (!props.html) {
		held = false;
		clearTimeout(holdTimer);
		doc.value = "";
		emit("state", "empty");
		return;
	}
	const gen = ++rebuildSeq;
	building.value = true;
	buildError.value = "";
	pageError.value = "";
	loading.value = true;
	readyFired = false;
	firstDataSettled = false;
	pendingData = 0;
	hasSources = parseSourcesBlock(props.html).length > 0;
	emit("state", "loading");
	if (!snapshotReady()) return hold();
	held = false;
	clearTimeout(holdTimer);
	try {
		const echartsSource = await loadEchartsSource(props.html);
		// A newer rebuild started while we awaited - drop this stale result so it
		// can't re-navigate the frame out from under the current document.
		if (gen !== rebuildSeq) return;
		// The snapshot may have been unsettled again while the chunk loaded.
		if (!snapshotReady()) return hold();
		doc.value = buildSrcdoc(scrubHtml(props.html, props.filters), {
			echartsSource,
			theme: THEMES[themeKey(props.theme)],
			// from the resolved snapshot only, so the frame never sees the token
			filters: appliedFilterValues(filterDefs, props.filters, props.filterLabels),
		});
		// Force a fresh iframe even if `doc` is unchanged (see frameKey) - this is
		// what makes a re-drive actually reload a frame that booted blank at 0x0.
		frameKey.value++;
		// Safety valve covers both "frame never posts ready" and "a live source
		// never resolves" - don't spin forever either way.
		clearTimeout(readyTimer);
		readyTimer = setTimeout(stopLoading, 8000);
	} catch (e) {
		if (gen !== rebuildSeq) return;
		buildError.value = errHtml(e, "The dashboard did not load.");
		stopLoading();
		emit("state", "error");
	} finally {
		if (gen === rebuildSeq) building.value = false;
	}
}

// No frame and no request until the host has resolved the filters for THIS html.
// Removing the frame (not keeping the old one) stops a booted frame from asking
// for data with values that belong to another filter set.
// A hold is bounded: the host's lookup times out by itself, so a snapshot that is
// still not settled a little after that has been lost - say so, offer Retry.
function hold() {
	held = true;
	building.value = false;
	doc.value = "";
	clearTimeout(readyTimer);
	clearTimeout(holdTimer);
	holdTimer = setTimeout(() => {
		if (!held) return;
		buildError.value = "The filters for this dashboard took too long to load. Select Retry.";
		stopLoading();
		emit("state", "error");
	}, HOLD_LIMIT_MS);
}

function snapshotReady() {
	return props.filtersFor === undefined || props.filtersFor === defsKey(filterDefs);
}

// ORDER IS LOAD-BEARING: Vue runs watchers in the order they are created. This
// one must stay first - it refreshes `filterDefs`, which snapshotReady() reads
// in the filters/filtersFor watchers below. When html and filtersFor change in
// the same tick (a new filter set), this one rebuilds once against the new
// defs; moved after them, they would compare a stale key and hold the frame for
// a tick (teardown plus a spinner flash).
watch(
	() => props.html,
	(h) => {
		emit("sources", parseSourcesBlock(h));
		filterDefs = parseFiltersBlock(h);
		emit("filters", filterDefs);
		rebuild();
	},
	{ immediate: true }
);

// Theme switches rebuild the document (charts re-init against the new
// palette) - a full reload is simpler and more reliable than live restyling.
watch(
	() => props.theme,
	() => rebuild()
);

// Filter value changes re-run the (already built) document's sources against
// the new values - not immediate, so the initial mount does not double-build.
// A change in the failed set re-runs them too: a paused source asks again.
// jarvis.filters() is fixed at boot, so a dashboard that declares filters
// remounts on a change even without sources.
watch(
	() => JSON.stringify([props.filters || {}, props.filtersFailed]),
	() => {
		if (!hasSources && !filterDefs.length) return; // static: nothing to re-fetch
		rebuild();
	}
);

// The host settled the snapshot a held build was waiting for.
watch(
	() => props.filtersFor,
	() => {
		if (held && snapshotReady()) rebuild();
	}
);

// ── data bridge ──────────────────────────────────────────────────────────────
// run_report results cross as {columns, rows}; the iframe runtime turns them
// into the rows array carrying .rows/.columns. query/get_list results are the
// plain rows array (documented in RUNTIME_JS). postMessage drops non-index array
// props, so `complete` rides on the message and the runtime re-attaches it. An
// old server omits it: send nothing, never a guessed true.
function dataPayload(data) {
	return { rows: rowsOf(data), ...completeOf(data) };
}

function rowsOf(data) {
	if (data && typeof data === "object" && !Array.isArray(data)) {
		if (data.columns) return { columns: data.columns, rows: data.rows || [] };
		if (Array.isArray(data.rows)) return data.rows;
	}
	return data;
}

function completeOf(data) {
	return data && typeof data.complete === "boolean" ? { complete: data.complete } : {};
}

async function handleData(d) {
	// Never send from a snapshot that is not settled for this html.
	if (!snapshotReady()) return;
	const gen = rebuildSeq;
	pendingData++;
	const reply = pausedReply(d) || (await fetchReply(d));
	// A refresh may have replaced the frame while this request was in flight.
	// Never send an old response (or clear the new spinner) in the new frame.
	if (gen !== rebuildSeq) return;
	// Data failures render per-widget INSIDE the iframe (jarvis.renderError) -
	// never a toast out here.
	postToFrame({ type: "data:result", id: d.id, ...reply });
	// First drained data batch after `ready` clears the spinner. Only the initial
	// load shows it - later ad-hoc data calls don't re-raise it (no flicker).
	pendingData = Math.max(0, pendingData - 1);
	if (readyFired && !firstDataSettled && pendingData === 0) {
		firstDataSettled = true;
		stopLoading();
	}
}

async function fetchReply(d) {
	try {
		const env =
			props.mode === "view"
				? await runDashboardSource(
						props.dashboard && props.dashboard.name,
						d.name,
						props.filters || {}
				  )
				: await previewDashboardSource(
						d.tool,
						d.spec,
						scrubDefs(filterDefs, props.filters),
						props.filters || {}
				  );
		if (env && env.ok) return { ok: true, ...dataPayload(env.data) };
		const err = (env && env.error) || {};
		// FilterRequired names the empty field so the bar can highlight it
		// (the tile itself already shows the message, via renderError).
		if (err.code === "FilterRequired" && err.fieldname) emit("filter-error", err.fieldname);
		return {
			ok: false,
			error: {
				code: err.code || "InternalError",
				message: err.message || "Couldn't load this data",
			},
		};
	} catch (e) {
		// Thrown (non-envelope) server error - map onto the bridge's codes.
		const code =
			e && (e.status === 403 || e.exc_type === "PermissionError")
				? "PermissionError"
				: e && (e.status === 404 || e.exc_type === "DoesNotExistError")
				? "NotFound"
				: "InternalError";
		return { ok: false, error: { code, message: errMsg(e) } };
	}
}

// A source that binds a filter whose default could not be loaded makes no
// request: with the value empty the server would answer for "all", which is not
// what the viewer asked for. Its tile says what to do instead.
function pausedReply(d) {
	const paused = pausedFilters(d);
	if (!paused.length) return null;
	for (const f of paused) emit("filter-error", f.fieldname);
	const f = paused[0];
	return {
		ok: false,
		error: {
			code: "FilterRequired",
			message: f.reqd
				? `Pick a value for ${f.label} above to load this data.`
				: `Couldn't load your default ${f.label}. Pick one above, or use Clear default, to load this data.`,
		},
	};
}

function pausedFilters(d) {
	if (!props.filtersFailed.length) return [];
	const spec = props.mode === "view" ? declaredSpec(d.name) : d.spec;
	const used = spec == null ? null : specFilterNames(spec); // unknown source: assume it binds all
	return filterDefs.filter(
		(f) => props.filtersFailed.includes(f.fieldname) && (!used || used.has(f.fieldname))
	);
}

// The server runs the STORED spec, so a saved view reads which filters a source
// binds from the stored rows; the html's own declaration is only a fallback for
// a detail that carries none. null = unknown source or unreadable spec.
function declaredSpec(name) {
	if (props.storedSources.length) {
		const row = props.storedSources.find((s) => s.source_name === name);
		return row ? parseStoredSpec(row.spec) : null;
	}
	const row = parseSourcesBlock(props.html).find((s) => s.source_name === name);
	return row ? row.spec : null;
}

function parseStoredSpec(spec) {
	if (typeof spec !== "string") return spec == null ? null : spec;
	try {
		return JSON.parse(spec);
	} catch (e) {
		return null;
	}
}

// ── export (lib injection + downloads live in lib/dashboardExport) ───────────
const pendingExports = {};
let exportSeq = 0;

async function exportAs(format, title) {
	const lib = await loadCaptureLib();
	const id = "x" + ++exportSeq;
	// The watchdog fires only after this long with NO capture progress - so a big
	// multi-slide dashboard that keeps producing slides is never killed by a fixed
	// total cap, while a genuinely stuck capture still gives up. It is re-armed on
	// each export:progress heartbeat (see onMessage).
	const NO_PROGRESS_MS = 120000;
	const result = new Promise((resolve, reject) => {
		const arm = () =>
			setTimeout(() => {
				delete pendingExports[id];
				reject(new Error("Export timed out"));
			}, NO_PROGRESS_MS);
		pendingExports[id] = { resolve, reject, arm, timer: arm() };
	});
	// pdf = the slide deck path (section.slide per page); png = one full-body shot
	postToFrame({
		type: "export",
		id,
		format: format === "pdf" ? "slides" : "png",
		lib,
		pixelRatio: 2,
	});
	const images = await result;
	if (format === "pdf") await downloadPdf(images, title);
	else downloadPng(images, title);
}
// rebuild() is exposed for hosts that hide this component with `v-show`: the
// iframe keeps loading while `display:none`, so charts initialise against a
// 0x0 container and ECharts does not self-heal when it reappears. The builder
// page re-drives it when the canvas becomes visible again.
defineExpose({ exportAs, rebuild, loading });

// ── frame messages (validated: our iframe's window + the jarvis:1 stamp) ─────
function onMessage(e) {
	const fw = frame.value && frame.value.contentWindow;
	if (!fw || e.source !== fw) return;
	const d = e.data;
	if (!d || d.jarvis !== 1) return;
	if (d.type === "ready") {
		readyFired = true;
		emit("state", "ready");
		// Static dashboards are done at DOM parse; live ones keep the spinner
		// until handleData drains their first data batch (or the 8s valve fires).
		if (!hasSources) {
			firstDataSettled = true;
			stopLoading();
		}
	} else if (d.type === "page-error") {
		// The page's own script threw. Keep the frame: tiles that rendered stay
		// visible, and `ready` may still follow, so never emit an error state.
		// Keep the spinner while live data is pending; handleData or the 8s valve ends it.
		if (!pageError.value) pageError.value = String(d.message || "").slice(0, 300);
		if (!hasSources || firstDataSettled) stopLoading();
	} else if (d.type === "height") {
		if (props.mode === "view") frameH.value = Math.max(480, Math.ceil(d.height || 0));
	} else if (d.type === "data") {
		handleData(d);
	} else if (d.type === "link") {
		openDeskLink(d.href);
	} else if (d.type === "export:progress") {
		// Each captured slide re-arms the watchdog: steady progress => keep waiting.
		const p = pendingExports[d.id];
		if (!p) return;
		clearTimeout(p.timer);
		p.timer = p.arm();
	} else if (d.type === "export:result") {
		const p = pendingExports[d.id];
		if (!p) return;
		delete pendingExports[d.id];
		clearTimeout(p.timer);
		if (d.ok) p.resolve(d.images || []);
		else {
			const err = new Error(
				(d.error && d.error.message) ||
					"The dashboard was not captured. Try the export again."
			);
			err.code = (d.error && d.error.code) || "CaptureFailed";
			p.reject(err);
		}
	}
}

// Attach synchronously, NOT in onMounted: when the echarts chunk is already
// cached, rebuild() resolves its await in a microtask and assigns `doc` (booting
// the iframe) before onMounted would run - so the iframe's one-shot `ready` could
// fire before the listener existed, leaving the spinner stuck until the 8s valve.
// Registering here, during setup, guarantees the listener is in place first.
window.addEventListener("message", onMessage);
onBeforeUnmount(() => {
	window.removeEventListener("message", onMessage);
	clearTimeout(readyTimer);
	clearTimeout(holdTimer);
	for (const id of Object.keys(pendingExports)) {
		clearTimeout(pendingExports[id].timer);
		delete pendingExports[id];
	}
});
</script>
