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

				<template v-if="kind === 'schedule'">
					<p data-start-schedule class="text-p-base text-ink-gray-9">
						{{ data.kind === "schedule" ? data.schedule.text : "" }}
					</p>
				</template>

				<template v-if="kind === 'document_event' || kind === 'state_reached'">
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
							@update:query="doctypeSearch.onQuery"
							@update:modelValue="(v) => (doctype = v ? String(v) : '')"
						/>
					</div>
					<div v-if="kind === 'document_event'">
						<label class="mb-1.5 block text-xs text-ink-gray-5">Event</label>
						<Select data-start-event v-model="event" :options="EVENTS" />
					</div>
					<p
						v-if="conditionText"
						data-start-condition
						class="text-p-base text-ink-gray-7"
					>
						Only when {{ conditionText }}
					</p>
				</template>

				<template v-if="kind === 'app_event'">
					<div v-if="stored.app_event">
						<label class="mb-1.5 block text-xs text-ink-gray-5">App</label>
						<Select data-start-app v-model="app" :options="appOptions" />
					</div>
					<div v-else-if="!apps.length" data-start-no-apps>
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
// "How this routine starts" (U11): one Select for the kind, then only that kind's fields. What
// the SPA has no control for is shown, not edited: a schedule's words, a condition, the fields a
// web call reads, an app's action. Those are kept as stored when the kind is unchanged, and a
// line says to ask Jarvis. A save switches the routine off (the server does that). The secret of
// a web address is held in this component only, shown once, and dropped on close.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Button, Combobox, Dialog, ErrorMessage, Select, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { searchLink } from "@/api";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { errMessage } from "@/lib/errors";
import { useShellStore } from "@/stores/shell";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	routine: { type: Object, default: null },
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
	app_event: { app: "" },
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
const app = computed({
	get: () => picked.value.app_event.app,
	set: (v) => (picked.value.app_event.app = v),
});
const apps = ref([]);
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

const SCHEDULE_KEYS = ["cron", "timezone", "skip_holidays", "holiday_list"];
const APP_KEYS = ["app", "action", "args", "since_arg", "items", "id", "time", "fields"];
const pick = (from, keys) =>
	Object.fromEntries(keys.filter((k) => from[k] != null).map((k) => [k, from[k]]));

// The settings to send for the chosen kind, or null when the screen cannot make them.
const settings = computed(() => {
	const s = stored.value;
	const k = kind.value;
	if (k === "manual") return {};
	if (k === "schedule") return s.schedule ? pick(s.schedule, SCHEDULE_KEYS) : null;
	if (k === "document_event") {
		if (!doctype.value || !event.value) return null;
		const out = { doctype: doctype.value, event: event.value };
		if (s.document_event && s.document_event.condition)
			out.condition = s.document_event.condition;
		return out;
	}
	if (k === "state_reached") {
		const condition = s.state_reached && s.state_reached.condition;
		return doctype.value && condition ? { doctype: doctype.value, condition } : null;
	}
	if (k === "webhook") return { fields: s.webhook ? s.webhook.fields || [] : [] };
	if (!s.app_event || !app.value) return null;
	return { ...pick(s.app_event, APP_KEYS), app: app.value };
});

// What is stored, in the same shape, so Save is open only when something changed.
const same = computed(() => {
	const d = data.value;
	if (!d || kind.value !== d.kind) return false;
	return JSON.stringify(settings.value) === JSON.stringify(storedSettings());
});
function storedSettings() {
	const s = stored.value;
	const k = kind.value;
	if (k === "manual") return {};
	if (k === "schedule") return s.schedule ? pick(s.schedule, SCHEDULE_KEYS) : null;
	if (k === "document_event") {
		const r = s.document_event || {};
		return {
			doctype: r.doctype,
			event: r.event,
			...(r.condition ? { condition: r.condition } : {}),
		};
	}
	if (k === "state_reached") {
		const r = s.state_reached || {};
		return { doctype: r.doctype, condition: r.condition };
	}
	if (k === "webhook") return { fields: s.webhook ? s.webhook.fields || [] : [] };
	return s.app_event ? pick(s.app_event, APP_KEYS) : null;
}

const busy = computed(() => !!(data.value && data.value.busy));
const canSave = computed(
	() => !!data.value && !busy.value && !same.value && settings.value !== null
);

// The one line under the fields: why Save is shut, or what the screen cannot edit.
const note = computed(() => {
	const d = data.value;
	if (!d) return "";
	if (busy.value) return "A run is in progress.";
	const k = kind.value;
	if (k === "schedule") return "Ask Jarvis to change the schedule.";
	if (k === "state_reached" && !stored.value.state_reached)
		return "Ask Jarvis to set the condition.";
	// With no app at all the line is the "Connect an app first." button, not this one.
	if (k === "app_event" && !stored.value.app_event && apps.value.length)
		return "Ask Jarvis to choose what to watch.";
	return "";
});

const appOptions = computed(() => {
	const rows = apps.value.map((a) => ({ value: a.key, label: a.label }));
	if (app.value && !rows.some((r) => r.value === app.value))
		rows.unshift({ value: app.value, label: app.value });
	return rows;
});

const conditionText = computed(() => {
	const s = stored.value;
	const c =
		kind.value === "document_event"
			? s.document_event && s.document_event.condition
			: s.state_reached && s.state_reached.condition;
	if (!c) return "";
	if (typeof c === "string") return c;
	return Object.entries(c)
		.map(([f, v]) =>
			v && typeof v === "object" ? `${f} ${JSON.stringify(v)}` : `${f} is ${v}`
		)
		.join(" and ");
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
		app_event: { app: (d.kind === "app_event" && d.app_event.app) || "" },
	};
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

// The sibling way to connect more apps (AgentAppsSection): the Connectors pane of Settings.
function connectApp() {
	emit("update:modelValue", false);
	useShellStore().openSettings("connectors", { browse: true });
}

async function load() {
	loadError.value = "";
	data.value = null;
	try {
		data.value = await api.getRoutineStart(props.routine.name);
		fill();
	} catch (e) {
		loadError.value = errMessage(e);
		return;
	}
	doctypeSearch.prime();
	try {
		apps.value = ((await api.listMyApps()) || {}).apps || [];
	} catch {
		apps.value = [];
	}
}

async function save() {
	saving.value = true;
	saveError.value = "";
	try {
		data.value = await api.setRoutineStart(props.routine.name, kind.value, settings.value);
		fill();
		toast.success(SAVED);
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
