<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: `How ${routine ? routine.title : ''} starts`, size: 'md' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div v-if="loadError" class="flex items-center gap-3 text-sm text-ink-red-4">
				{{ loadError }}
				<Button label="Try again" @click="load" />
			</div>
			<div v-else-if="!data" class="text-sm text-ink-gray-7">Loading…</div>
			<div v-else class="flex flex-col gap-4" data-start-form>
				<div>
					<label class="mb-1.5 block text-xs text-ink-gray-5">Starts</label>
					<Select
						data-start-kind
						:modelValue="kind"
						:options="KINDS"
						@update:modelValue="pickKind"
					/>
				</div>

				<StartSchedule
					v-if="kind === 'schedule'"
					:model="sched"
					:custom="customSchedule"
					:zone="zone"
					@update:model="(m) => (sched = m)"
				/>

				<template v-if="isRecord">
					<div>
						<label class="mb-1.5 block text-xs text-ink-gray-5">Record type</label>
						<Combobox
							data-start-doctype
							:options="doctypeSearch.options.value"
							:loading="doctypeSearch.loading.value"
							:modelValue="doctype || null"
							placeholder="Pick a record type"
							open-on-focus
							open-on-click
							@focus="selectText"
							@update:query="doctypeSearch.onQuery"
							@update:modelValue="(v) => (doctype = v ? String(v) : '')"
						/>
					</div>
					<div v-if="kind === 'document_event'">
						<label class="mb-1.5 block text-xs text-ink-gray-5">Event</label>
						<Select data-start-event v-model="event" :options="eventOptions" />
					</div>
					<div v-if="doctype">
						<label class="mb-1.5 block text-xs text-ink-gray-5">Only when</label>
						<StartConditionRows
							:fields="fields"
							:error="fieldsError"
							:startKind="kind"
							:rows="entry ? entry.rows : []"
							:custom="entry ? entry.custom : null"
							@update:rows="setRows"
							@replace="replaceCondition"
						/>
						<p
							v-if="kind === 'state_reached' && stateEvery"
							class="mt-2 text-p-sm text-ink-gray-5"
							data-state-every
						>
							Jarvis checks every {{ stateEvery }} minutes. Records already in this
							state when you switch it on do not count.
						</p>
					</div>
				</template>

				<template v-if="kind === 'app_event'">
					<StartApp
						v-if="apps.length || appModel.app"
						:model="appModel"
						:apps="apps"
						:everyMinutes="everyMinutes"
						@update:model="(m) => (appModel = m)"
					/>
					<div v-if="!apps.length" data-start-no-apps>
						<Button
							variant="ghost"
							label="Connect an app first."
							iconRight="chevron-right"
							data-connect-app
							@click="connectApp"
						/>
					</div>
				</template>

				<template v-if="kind === 'webhook'">
					<div v-if="data.kind !== 'webhook'" class="text-p-base text-ink-gray-7">
						Save first. Then you can make a secret.
					</div>
					<template v-else>
						<div v-if="address" data-start-address>
							<label class="mb-1.5 block text-xs text-ink-gray-5">Web address</label>
							<div class="flex items-center gap-2">
								<span class="min-w-0 flex-1 break-all text-p-base text-ink-gray-9">
									{{ address }}
								</span>
								<Button label="Copy" data-copy-address @click="copy(address)" />
							</div>
						</div>
						<div v-if="data.webhook.header" class="text-p-base text-ink-gray-7">
							Send the secret in {{ data.webhook.header }}
						</div>
						<div v-if="secret" data-start-secret class="flex flex-col gap-1.5">
							<label class="block text-xs text-ink-gray-5">Secret</label>
							<div class="flex items-center gap-2">
								<span class="min-w-0 flex-1 break-all text-p-base text-ink-gray-9">
									{{ secret }}
								</span>
								<Button label="Copy" data-copy-secret @click="copy(secret)" />
							</div>
							<p class="text-p-sm text-ink-gray-7">
								Copy it now. It is not shown again.
							</p>
						</div>
						<div v-if="askNew" class="flex flex-col gap-2" data-start-confirm>
							<p class="text-p-base text-ink-gray-7">
								The old secret stops working at once.
							</p>
							<div class="flex gap-2">
								<Button label="Cancel" @click="askNew = false" />
								<Button
									variant="solid"
									label="Make a new secret"
									data-confirm-secret
									:loading="making"
									@click="makeSecret"
								/>
							</div>
						</div>
						<div v-else>
							<Button
								data-make-secret
								:label="
									data.webhook.has_secret ? 'Make a new secret' : 'Make a secret'
								"
								:loading="making"
								@click="data.webhook.has_secret ? (askNew = true) : makeSecret()"
							/>
						</div>
					</template>
					<p v-if="fieldsText" data-start-fields class="text-p-base text-ink-gray-7">
						Reads: {{ fieldsText }}
					</p>
				</template>

				<p v-if="note" data-start-note class="text-p-base text-ink-gray-7">{{ note }}</p>
				<ErrorMessage :message="saveError" />
				<p v-if="keptRefused" data-start-kept class="text-p-sm text-ink-gray-5">
					Set a new condition to go on.
				</p>
			</div>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Close" @click="emit('update:modelValue', false)" />
				<Button
					variant="solid"
					label="Save"
					data-save
					:disabled="!canSave"
					:loading="saving"
					@click="save"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// "How this routine starts" (U11): one Select for the kind, then only that kind's controls. A
// record start sets its condition as rows, a schedule is Repeat / Time, an app event is the app,
// what to watch and its arguments. The server owns the rules (agents-framework-contract SC1 to
// SC11); a value the controls cannot say is shown as the server's words and kept as stored. A
// save switches the routine off (the server does that). The secret of a web address is held in
// this component only, shown once, and dropped on close.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Button, Combobox, Dialog, ErrorMessage, Select, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { searchLink } from "@/api";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { errMessage } from "@/lib/errors";
import {
	APP_ADVANCED,
	argsComplete,
	argsFromServer,
	argsToServer,
	rowComplete,
	rowFromServer,
	rowsToServer,
	scheduleComplete,
	scheduleFromServer,
	scheduleToServer,
} from "@/lib/startControls";
import { useShellStore } from "@/stores/shell";
import StartApp from "./StartApp.vue";
import StartConditionRows from "./StartConditionRows.vue";
import StartSchedule from "./StartSchedule.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	routine: { type: Object, default: null },
	// a kind the person picked before the dialog opened (the routine page)
	wanted: { type: String, default: "" },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const KINDS = [
	{ value: "manual", label: "When I run it" },
	{ value: "schedule", label: "On a schedule" },
	{ value: "document_event", label: "When a record changes" },
	{ value: "state_reached", label: "When a record reaches a state" },
	{ value: "app_event", label: "When a connected app sends something" },
	{ value: "webhook", label: "When a web address is called" },
];
// The words people read, the names the server takes.
const EVENTS = [
	{ value: "after_insert", label: "Created" },
	{ value: "on_update", label: "Saved" },
	{ value: "on_submit", label: "Submitted" },
	{ value: "on_cancel", label: "Cancelled" },
];
const SAVED = "Saved. It is switched off. Test it, then switch it on.";
const RECORD = ["document_event", "state_reached"];

const data = ref(null);
const loadError = ref("");
const saveError = ref("");
const saving = ref(false);
const kind = ref("manual");
// What the person picked for each kind, kept while the dialog is open: switching the Starts
// choice away and back finds the values again.
const picked = ref({
	document_event: { doctype: "", event: "after_insert" },
	state_reached: { doctype: "" },
});
const doctype = computed({
	get: () => (picked.value[kind.value] || {}).doctype || "",
	set: (v) => {
		if (picked.value[kind.value]) picked.value[kind.value].doctype = v;
	},
});
const event = computed({
	get: () => picked.value.document_event.event,
	set: (v) => (picked.value.document_event.event = v),
});
const isRecord = computed(() => RECORD.includes(kind.value));
// Submitted and Cancelled only for a record type that can be submitted. A stored event that is no
// longer offered stays in the list until it is changed.
const eventOptions = computed(() => {
	const can = !!(fields.value && fields.value.submittable);
	return EVENTS.filter(
		(o) => can || !["on_submit", "on_cancel"].includes(o.value) || o.value === event.value
	);
});
const stateEvery = computed(
	() => (data.value && data.value.state && data.value.state.every_minutes) || 0
);
const sched = ref(scheduleFromServer(null));
const appModel = ref({ app: "", action: "", args: {} });
const apps = ref([]);
const everyMinutes = ref(5);
// Per record kind: {doctype, rows, custom}. The rows belong to one record type.
const rowsFor = ref({});
const fieldsBy = ref({});
const fieldsErr = ref({});
const baseline = ref({});
const secret = ref("");
const madeUrl = ref("");
const askNew = ref(false);
const making = ref(false);

// The record type is a Combobox, not an Autocomplete: the Autocomplete puts its search box in a
// popover teleported to <body>, outside this Dialog's focus trap, so the box never took focus.
// The Combobox's input IS the field and stays inside the Dialog.
// 20 rows, not the 8 of a bare search: the list scrolls, and a short list hides most record types.
const doctypeSearch = useLinkSearch((q) => searchLink("DocType", q, 20), {
	mapper: (rows) => (rows || []).map((x) => ({ label: x.value, value: x.value })),
});
// Typing replaces what is there: the field selects its text when it gets focus.
const selectText = (e) => e && e.target && e.target.select && e.target.select();

// What the server holds for the kind the routine starts with now (empty for the others).
const stored = computed(() => {
	const d = data.value;
	if (!d) return {};
	return {
		schedule: d.kind === "schedule" ? d.schedule : null,
		document_event: d.kind === "document_event" ? d.record_event : null,
		state_reached: d.kind === "state_reached" ? d.state : null,
		webhook: d.kind === "webhook" ? d.webhook : null,
		app_event: d.kind === "app_event" ? d.app_event : null,
	};
});

const entry = computed(() => {
	const e = rowsFor.value[kind.value];
	return e && e.doctype === doctype.value ? e : null;
});
const fields = computed(() => fieldsBy.value[doctype.value] || null);
const fieldsError = computed(() => fieldsErr.value[doctype.value] || "");
const customSchedule = computed(() => {
	const s = stored.value.schedule;
	return s && s.simple && s.simple.custom ? s.simple : null;
});
const zone = computed(() => {
	const s = (data.value && data.value.schedule) || {};
	return (stored.value.schedule && s.timezone) || s.site_timezone || "";
});

const pickKeys = (from, keys) =>
	Object.fromEntries(keys.filter((k) => from[k] != null).map((k) => [k, from[k]]));
const plainRows = (rows) =>
	rows.map(({ field, op, value, values }) => ({ field, op, value, values }));

// What the screen holds for a kind, as one string, so Save is open only when something changed.
function snapshot(k) {
	if (k === "schedule")
		return JSON.stringify({
			...sched.value,
			touched: customSchedule.value ? sched.value.touched : 0,
		});
	if (k === "app_event") return JSON.stringify(appModel.value);
	if (RECORD.includes(k)) {
		const e = rowsFor.value[k];
		return JSON.stringify({
			doctype: picked.value[k].doctype,
			event: k === "document_event" ? picked.value[k].event : "",
			rows: !e ? null : e.custom ? "kept" : plainRows(e.rows),
		});
	}
	return "";
}

const appAction = computed(() => {
	const a = apps.value.find((x) => x.key === appModel.value.app);
	return (a && a.actions.find((x) => x.id === appModel.value.action)) || null;
});

// Does the screen hold a complete value for this kind? Says what is missing, too.
const missing = computed(() => {
	const k = kind.value;
	if (k === "schedule") {
		const s = sched.value;
		if (s.repeat === "weekly" && !s.days.length) return "Pick at least one day.";
		if (s.skip && !s.holiday) return "Pick a holiday list.";
		return scheduleComplete(s) ? "" : "Pick a time.";
	}
	if (RECORD.includes(k)) {
		if (!doctype.value) return "Pick a record type.";
		const e = entry.value;
		if (!e) return "Loading…";
		if (e.custom) return "";
		if (e.rows.some((r) => !rowComplete(r, fields.value))) return "Fill in every condition.";
		if (k === "state_reached" && !e.rows.length) return "Add at least one condition.";
		return "";
	}
	if (k === "app_event") {
		if (!appModel.value.app || !appAction.value) return "Pick what to watch.";
		return argsComplete(appAction.value, appModel.value.args)
			? ""
			: "Fill in the starred items.";
	}
	return "";
});

// The settings to send for the chosen kind, or null when the screen cannot make them yet.
const settings = computed(() => {
	const s = stored.value;
	const k = kind.value;
	if (k === "manual") return {};
	if (k === "webhook") return { fields: s.webhook ? s.webhook.fields || [] : [] };
	if (missing.value) return null;
	if (k === "schedule") return scheduleToServer(sched.value, !!customSchedule.value);
	if (RECORD.includes(k)) {
		const out = { doctype: doctype.value };
		if (k === "document_event") out.event = event.value;
		const e = entry.value;
		// A condition set another way is kept: the server keeps it when no rows are sent.
		if (!e.custom) out.rows = rowsToServer(e.rows, fields.value);
		return out;
	}
	const m = appModel.value;
	const was = s.app_event || {};
	const keep = was.app === m.app && was.action === m.action ? pickKeys(was, APP_ADVANCED) : {};
	return { ...keep, app: m.app, action: m.action, args: argsToServer(appAction.value, m.args) };
});

const same = computed(() => {
	const d = data.value;
	if (!d || kind.value !== d.kind) return false;
	return baseline.value[kind.value] === snapshot(kind.value);
});

// A save that kept a condition set another way was refused: only a new condition goes on.
const keptRefused = computed(
	() => !!saveError.value && isRecord.value && !!(entry.value && entry.value.custom)
);

const busy = computed(() => !!(data.value && data.value.busy));
const canSave = computed(
	() => !!data.value && !busy.value && !same.value && settings.value !== null
);

// The one line under the fields: why Save is shut.
const note = computed(() => {
	if (!data.value) return "";
	if (busy.value) return "A run is in progress.";
	return missing.value === "Loading…" ? "" : missing.value;
});

const fieldsText = computed(() => {
	const f = stored.value.webhook && stored.value.webhook.fields;
	return f && f.length ? f.join(", ") : "";
});
const address = computed(() => madeUrl.value || (data.value && data.value.webhook.url) || "");

function fill() {
	const d = data.value;
	kind.value = d.kind;
	picked.value = {
		document_event: {
			doctype: (d.kind === "document_event" && d.record_event.doctype) || "",
			event: (d.kind === "document_event" && d.record_event.event) || "after_insert",
		},
		state_reached: { doctype: (d.kind === "state_reached" && d.state.doctype) || "" },
	};
	sched.value = scheduleFromServer(d.schedule);
	const ev = d.kind === "app_event" ? d.app_event : {};
	const act = findAction(ev.app, ev.action);
	appModel.value = {
		app: ev.app || "",
		action: ev.action || "",
		args: act ? argsFromServer(act, ev.args) : {},
	};
	rowsFor.value = {};
	baseline.value = {};
	// the kinds whose screen is ready at once; a record kind is set when its fields arrive
	if (!RECORD.includes(d.kind)) baseline.value[d.kind] = snapshot(d.kind);
	syncRows();
}

function findAction(appKey, actionId) {
	const a = apps.value.find((x) => x.key === appKey);
	return (a && a.actions.find((x) => x.id === actionId)) || null;
}

async function loadFields(dt) {
	if (fieldsBy.value[dt]) return;
	try {
		fieldsBy.value[dt] = await api.getStartFields(props.routine.name, dt);
		delete fieldsErr.value[dt];
	} catch (e) {
		fieldsErr.value[dt] = errMessage(e);
	}
}

// Load the fields of the chosen record type, then make its rows (the stored ones when this is the
// stored record type, else none).
async function syncRows() {
	const k = kind.value;
	const dt = doctype.value;
	if (!RECORD.includes(k) || !dt || !data.value) return;
	await loadFields(dt);
	const f = fieldsBy.value[dt];
	if (!f || kind.value !== k || doctype.value !== dt) return;
	const have = rowsFor.value[k];
	if (have && have.doctype === dt) return;
	const st = stored.value[k];
	const here = !!(st && st.doctype === dt);
	const filter = here ? st.filter : null;
	rowsFor.value[k] = {
		doctype: dt,
		custom: filter && filter.custom ? filter : null,
		rows: filter && !filter.custom ? (filter.rows || []).map((r) => rowFromServer(r, f)) : [],
	};
	if (here) baseline.value[k] = snapshot(k);
}

const setRows = (rows) => (entry.value.rows = rows);
function replaceCondition() {
	entry.value.custom = null;
	entry.value.rows = [];
	saveError.value = "";
}

function pickKind(v) {
	// A record kind nobody has filled in yet starts from the record type of the other one.
	const rec = picked.value;
	if (v === "document_event" && !rec.document_event.doctype)
		rec.document_event.doctype = rec.state_reached.doctype;
	if (v === "state_reached" && !rec.state_reached.doctype)
		rec.state_reached.doctype = rec.document_event.doctype;
	kind.value = v;
	saveError.value = "";
	askNew.value = false;
}
watch([kind, doctype], syncRows);
// An old refusal goes when the person changes any control.
watch([kind, doctype, event, sched, appModel, rowsFor], () => (saveError.value = ""), {
	deep: true,
});

// The sibling way to connect more apps (AgentAppsSection): the Connectors pane of Settings.
function connectApp() {
	emit("update:modelValue", false);
	useShellStore().openSettings("connectors", { browse: true });
}

async function load() {
	loadError.value = "";
	data.value = null;
	fieldsBy.value = {};
	fieldsErr.value = {};
	try {
		data.value = await api.getRoutineStart(props.routine.name);
	} catch (e) {
		loadError.value = errMessage(e);
		return;
	}
	doctypeSearch.prime();
	try {
		const res = (await api.getStartApps(props.routine.name)) || {};
		apps.value = res.apps || [];
		everyMinutes.value = res.every_minutes || 5;
	} catch {
		apps.value = [];
	}
	fill();
	if (props.wanted) pickKind(props.wanted);
}

// After an app start is saved, one real read of the app says what Jarvis found there. It is
// never awaited by the save and a failed check says nothing: the save itself went through.
function sayWatch(name) {
	api.checkRoutineWatch(name)
		.then((res) => {
			const found = res?.watch;
			if (found?.text) (found.ok ? toast.success : toast.warning)(found.text);
		})
		.catch(() => {});
}

async function save() {
	saving.value = true;
	saveError.value = "";
	try {
		data.value = await api.setRoutineStart(props.routine.name, kind.value, settings.value);
		fill();
		toast.success(SAVED);
		if (kind.value === "app_event") sayWatch(props.routine.name);
		emit("saved", data.value);
	} catch (e) {
		saveError.value = errMessage(e);
	} finally {
		saving.value = false;
	}
}

async function makeSecret() {
	making.value = true;
	saveError.value = "";
	try {
		const res = await api.makeRoutineSecret(props.routine.name);
		secret.value = res.secret;
		madeUrl.value = res.url;
		data.value.webhook.has_secret = 1;
		askNew.value = false;
	} catch (e) {
		saveError.value = errMessage(e);
	} finally {
		making.value = false;
	}
}

async function copy(text) {
	try {
		await navigator.clipboard.writeText(text);
		toast.success("Copied");
	} catch (e) {
		toast.error("Could not copy. Select the text instead.");
	}
}

function forget() {
	secret.value = "";
	madeUrl.value = "";
	askNew.value = false;
}

watch(
	() => props.modelValue,
	(open) => {
		forget();
		if (open && props.routine) load();
	},
	{ immediate: true }
);
onBeforeUnmount(() => {
	forget();
	doctypeSearch.cleanup();
});
</script>
