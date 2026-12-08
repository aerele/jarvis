import { ref } from "vue";
import { resolveFilterDefaults } from "@/api/dashboards";
import { planFilterDefaults } from "@/lib/dashboardFilterDefaults";
import { debouncedFilterValues } from "@/lib/debouncedFilterValues";

export const LOOKUP_TIMEOUT_MS = 10000;

/**
 * useFilterSnapshot - the resolved filter values a dashboard canvas may build
 * from, shared by the builder page and the saved view.
 *
 * A `$user_default` filter is not a value yet: it starts empty and is looked up
 * on the server. Until that settles `settledKey` stays "" and the canvas holds
 * its frame. A failed lookup is not "no default": the field lands in `failed`,
 * and the canvas pauses the sources that bind it until the viewer retries,
 * picks a value or clears it. A late reply never overwrites a pick made while
 * it was in flight, and a reply for a superseded filter set is dropped.
 *
 * A value is either a pick (the viewer chose or cleared it) or comes from the
 * declaration (static default, resolved `$user_default`, URL). `revise()` moves
 * to a new declared set: declared values are recomputed when their declaration
 * changed; a pick is kept only while the field still points at the same DocType.
 *
 *   values   bar model, updated at once      applied  canvas copy, debounced
 *   failed   {fieldname: true} unresolved    settledKey  key the snapshot is for
 *   labels   {fieldname: {value, label}} the bar's display labels of picked values
 *   reasons  {fieldname: message} the server's reason for a failed lookup, if any
 *   retryFailed  {fieldname: true} a Retry failed again
 *   loading  {fieldname: true} a lookup is in flight
 * onResolved(names) fires when a lookup resolved those fields, so a host can
 * drop their error flags.
 */
export function useFilterSnapshot({
	onApply,
	onResolved,
	resolve = resolveFilterDefaults,
	timeoutMs = LOOKUP_TIMEOUT_MS,
} = {}) {
	const values = ref({});
	const applied = ref({});
	const failed = ref({});
	const settledKey = ref("");
	const retrying = ref(false);
	const labels = ref({});
	const reasons = ref({});
	const retryFailed = ref({});
	const loading = ref({});

	let seq = 0; // bumped by every init/reset: older replies are dropped
	let rows = {}; // token rows to send for a lookup or a retry
	let picked = new Set(); // fields the user touched while a lookup ran
	let dirty = false; // a debounced pick has not been applied yet
	let pending = new Set(); // fields with a lookup in flight
	let declared = {}; // {fieldname: {options, default}} of the set now held
	const timers = new Set(); // lookup timeouts, cleared on cancel

	const debounce = debouncedFilterValues(values, applied, (v) => {
		dirty = false;
		dropFailedWithValue(v);
		apply(v);
	});

	// onApply(values, touched): `touched` = fields the viewer picked or cleared
	function apply(v) {
		if (onApply) onApply(v, new Set(picked));
	}

	function init(defs, { key = "", seed = {}, picks = [] } = {}) {
		debounce.cancel();
		dirty = false;
		const mine = ++seq;
		const plan = planFilterDefaults(defs, seed);
		rows = plan.rows;
		picked = new Set(picks);
		pending = new Set(plan.lookup);
		declared = declaredOf(defs);
		retrying.value = false;
		reasons.value = {};
		retryFailed.value = {};
		loading.value = flags(plan.lookup);
		values.value = plan.values;
		applied.value = { ...plan.values };
		labels.value = labelsStillHeld(labels.value, plan.values);
		failed.value = flags(plan.failed);
		if (!plan.lookup.length) {
			settledKey.value = key;
			return;
		}
		settledKey.value = "";
		lookup(plan.lookup).then((reply) => {
			if (mine !== seq) return;
			settle(plan.lookup, reply);
			settledKey.value = key;
		});
	}

	// Move to a new declared set (the builder's html changed), keeping what is
	// still valid: a pick while the field keeps its DocType, a declared value while
	// its declaration is unchanged and it has really resolved. Everything else is
	// recomputed from the new declaration, with a lookup where it needs one.
	function revise(defs, { key = "" } = {}) {
		const seed = {};
		const picks = [];
		for (const d of defs || []) {
			const name = d.fieldname;
			const was = declared[name];
			if (!was || was.options !== d.options || !(name in values.value)) continue;
			if (picked.has(name)) {
				seed[name] = values.value[name];
				picks.push(name);
			} else if (was.default === d.default && !pending.has(name) && !failed.value[name]) {
				seed[name] = values.value[name];
			}
		}
		init(defs, { key, seed, picks });
	}

	async function retry() {
		const names = Object.keys(failed.value);
		if (!names.length || retrying.value) return;
		const mine = seq;
		// Only the retried fields start a fresh pick window; picks elsewhere stay.
		for (const name of names) picked.delete(name);
		retrying.value = true;
		loading.value = { ...loading.value, ...flags(names) };
		const reply = await lookup(names);
		if (mine !== seq) return;
		retrying.value = false;
		settle(names, reply, { retried: true });
	}

	function setLabels(next) {
		labels.value = next || {};
	}

	function onChange(next) {
		for (const name of Object.keys(next)) {
			if (next[name] !== values.value[name]) picked.add(name);
		}
		dirty = true;
		debounce.onChange(next);
	}

	// "Continue without a default": explicit and immediate, so the paused
	// sources run unfiltered only because the viewer asked for it.
	function clearDefault(name) {
		picked.add(name);
		const { [name]: _gone, ...rest } = failed.value;
		failed.value = rest;
		debounce.cancel();
		dirty = false;
		applied.value = { ...values.value };
		apply(values.value);
	}

	function reset() {
		cancel();
		rows = {};
		picked = new Set();
		pending = new Set();
		values.value = {};
		applied.value = {};
		failed.value = {};
		labels.value = {};
		reasons.value = {};
		retryFailed.value = {};
		loading.value = {};
		declared = {};
		settledKey.value = "";
		retrying.value = false;
	}

	function cancel() {
		debounce.cancel();
		timers.forEach(clearTimeout);
		timers.clear();
		dirty = false;
		seq++;
	}

	// -> {results: {fieldname: {status, value}}, message}; any trouble is an empty
	// result map (all failed), with the server's message when it sent one
	async function lookup(names) {
		try {
			const reply = await withTimeout(resolve(names.map((n) => rows[n])), timeoutMs, timers);
			if (reply && reply.ok !== false) return { results: reply, message: "" };
			return { results: {}, message: String(reply?.error?.message || "") };
		} catch (e) {
			return { results: {}, message: "" };
		}
	}

	function settle(names, { results, message }, { retried = false } = {}) {
		const nextValues = { ...values.value };
		const nextFailed = { ...failed.value };
		const nextReasons = { ...reasons.value };
		const nextRetryFailed = { ...retryFailed.value };
		const nextLoading = { ...loading.value };
		const resolved = [];
		const lost = [];
		for (const name of names) {
			pending.delete(name);
			delete nextLoading[name];
			delete nextReasons[name];
			delete nextRetryFailed[name];
			const res = results[name];
			if (picked.has(name)) delete nextFailed[name];
			else if (res && res.status === "ok") {
				nextValues[name] = String(res.value || "");
				delete nextFailed[name];
				resolved.push(name);
			} else {
				nextFailed[name] = true;
				if (message) nextReasons[name] = message;
				if (retried) nextRetryFailed[name] = true;
				lost.push(name);
			}
		}
		values.value = nextValues;
		applied.value = { ...nextValues };
		failed.value = nextFailed;
		reasons.value = nextReasons;
		retryFailed.value = nextRetryFailed;
		loading.value = nextLoading;
		if (lost.length) {
			console.warn("[dashboards] default lookup failed", { fields: lost, message });
		}
		if (resolved.length && onResolved) onResolved(resolved);
		// A pending debounce holds a stale copy of the bar; drop it, keep its effect.
		debounce.cancel();
		if (dirty) {
			dirty = false;
			apply(values.value);
		}
	}

	function dropFailedWithValue(v) {
		const keep = {};
		for (const name of Object.keys(failed.value)) if (!v[name]) keep[name] = true;
		failed.value = keep;
	}

	return {
		values,
		applied,
		failed,
		settledKey,
		retrying,
		labels,
		reasons,
		retryFailed,
		loading,
		init,
		revise,
		setLabels,
		onChange,
		retry,
		clearDefault,
		reset,
		cancel,
	};
}

// A label belongs to the value it was picked with; a new filter set keeps only
// the ones whose value it carries.
function labelsStillHeld(labels, values) {
	return Object.fromEntries(
		Object.entries(labels).filter(([name, l]) => l && l.value === values[name])
	);
}

function declaredOf(defs) {
	return Object.fromEntries(
		(defs || []).map((d) => [d.fieldname, { options: d.options, default: d.default }])
	);
}

function flags(names) {
	return Object.fromEntries(names.map((n) => [n, true]));
}

function withTimeout(promise, ms, timers) {
	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => reject(new Error("lookup timed out")), ms);
		timers.add(timer);
		const done = () => (clearTimeout(timer), timers.delete(timer));
		promise.then(
			(v) => (done(), resolve(v)),
			(e) => (done(), reject(e))
		);
	});
}
