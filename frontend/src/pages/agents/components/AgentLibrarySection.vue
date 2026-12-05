<template>
	<div class="flex flex-col gap-3" data-section="library">
		<p v-if="loading" class="px-1 text-p-sm text-ink-gray-6">Loading…</p>
		<ErrorMessage :message="error" />

		<div
			v-if="loaded && !total"
			class="flex items-center gap-3 rounded-xl bg-surface-gray-1 px-4 py-3"
			data-library-empty
		>
			<FeatherIcon name="folder" class="h-4 w-4 shrink-0 text-ink-gray-6" />
			<div class="min-w-0">
				<div class="text-p-base text-ink-gray-9">Nothing kept yet</div>
				<div class="text-p-sm text-ink-gray-6">
					Files and screenshots the agent keeps show here
				</div>
			</div>
		</div>

		<template v-else>
			<AgentLibraryGroups
				:groups="panelGroups"
				:columns="3"
				@open="openShot"
				@remove="ask"
			/>
			<div v-if="total" class="rounded-xl bg-surface-gray-1">
				<button
					type="button"
					class="flex h-10 w-full items-center justify-between px-4 text-p-base text-ink-gray-9"
					data-view-all
					@click="showAll = true"
				>
					View all {{ total }} items
					<FeatherIcon name="chevron-right" class="h-4 w-4 text-ink-gray-6" />
				</button>
			</div>
		</template>

		<Dialog v-model="showAll" :options="{ title: `${agentTitle} library`, size: '2xl' }">
			<template #body-content>
				<div class="flex flex-col gap-3" data-library-all>
					<FormControl v-model="query" type="text" placeholder="Search by name" />
					<AgentLibraryGroups
						:groups="allGroups"
						:columns="4"
						@open="openShot"
						@remove="ask"
					/>
					<p v-if="query && !allGroups.length" class="px-1 text-p-sm text-ink-gray-6">
						Nothing matches.
					</p>
				</div>
			</template>
		</Dialog>

		<Dialog
			:model-value="!!preview"
			:options="{ title: preview ? baseName(preview) : '', size: '3xl' }"
			@update:model-value="(v) => !v && (preview = null)"
		>
			<template #body-content>
				<div v-if="preview" class="flex flex-col gap-3" data-library-preview>
					<img
						:src="preview.file_url"
						:alt="baseName(preview)"
						class="max-h-[60vh] w-full rounded-lg border border-outline-gray-1 object-contain"
					/>
					<p class="text-p-sm text-ink-gray-6">
						Kept {{ dayLabel(preview) }} at {{ timeOf(preview) }}
					</p>
				</div>
			</template>
			<template #actions>
				<div v-if="preview" class="flex justify-end gap-2">
					<Button
						variant="subtle"
						label="Delete"
						icon-left="trash-2"
						data-preview-delete
						@click="ask(preview)"
					/>
					<Button
						variant="solid"
						label="Download"
						data-preview-download
						@click="download(preview)"
					/>
				</div>
			</template>
		</Dialog>

		<AgentConfirmDialog
			:model-value="!!pending"
			title="Delete this file?"
			:message="pending ? `${pending.path} is deleted from the kept work folder.` : ''"
			confirm-label="Delete"
			:loading="busy"
			@update:model-value="(v) => !v && (pending = null)"
			@confirm="remove"
		/>
	</div>
</template>

<script setup>
// The agent panel's Library view: what this agent kept for the person (their own kept work
// folder, newest first), grouped by day. Images show as thumbnails, other files as rows.
// Loads the first time the tab is shown, and again after a delete.
import { computed, h, ref, watch } from "vue";
import { Button, Dialog, Dropdown, ErrorMessage, FeatherIcon, FormControl } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { formatBytes } from "@/lib/exportJobs";
import { formatDate, toLocalMs } from "@/utils/datetime";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	active: { type: Boolean, default: false },
});
const emit = defineEmits(["count"]);

const IMAGE_RE = /\.(png|jpe?g|webp|gif)$/i;
const GROUPS = ["Today", "Yesterday", "This week", "Earlier"];

const files = ref([]);
const count = ref(0);
const loading = ref(false);
const loaded = ref(false);
const error = ref("");
const busy = ref(false);
const pending = ref(null);
const preview = ref(null);
const showAll = ref(false);
const query = ref("");

const agentTitle = computed(() => props.agent.agent_name || props.agent.title || props.agent.name);
const total = computed(() => Math.max(count.value, files.value.length));

const baseName = (f) =>
	String(f.path || f.name || "")
		.split("/")
		.pop();
const isImage = (f) => IMAGE_RE.test(String(f.path || f.name || "")) && !!f.file_url;

function daysAgo(f) {
	const ms = toLocalMs(f.saved_at);
	if (ms == null) return Infinity;
	const startOf = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
	return Math.round((startOf(new Date()) - startOf(new Date(ms))) / 86400000);
}

function groupName(f) {
	const n = daysAgo(f);
	if (n <= 0) return "Today";
	if (n === 1) return "Yesterday";
	return n <= 6 ? "This week" : "Earlier";
}

const dayLabel = (f) => {
	const g = groupName(f);
	return g === "Today" || g === "Yesterday"
		? g.toLowerCase()
		: `on ${formatDate(f.saved_at, "MMM D")}`;
};
const timeOf = (f) => formatDate(f.saved_at, "h:mm A");

function stamp(f) {
	const g = groupName(f);
	if (g === "This week") return formatDate(f.saved_at, "ddd h:mm A");
	if (g === "Earlier") return formatDate(f.saved_at, "MMM D");
	return timeOf(f);
}

function buildGroups(list) {
	return GROUPS.map((label) => {
		const inGroup = list.filter((f) => groupName(f) === label);
		return {
			label,
			images: inGroup.filter(isImage),
			others: inGroup.filter((f) => !isImage(f)),
		};
	}).filter((g) => g.images.length || g.others.length);
}

const groups = computed(() => buildGroups(files.value));
const panelGroups = computed(() => {
	const recent = groups.value.filter((g) => g.label === "Today" || g.label === "Yesterday");
	return recent.length ? recent : groups.value.slice(0, 1);
});
const allGroups = computed(() => {
	const q = query.value.trim().toLowerCase();
	return q
		? buildGroups(files.value.filter((f) => baseName(f).toLowerCase().includes(q)))
		: groups.value;
});

async function load() {
	loading.value = !loaded.value;
	error.value = "";
	try {
		const data = await api.listSavedFiles(props.agent.name);
		files.value = (data && data.files) || [];
		count.value = (data && data.count) || files.value.length;
		emit("count", total.value);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
		loaded.value = true;
	}
}

function download(f) {
	window.open(f.file_url, "_blank", "noopener");
}

function openShot(f) {
	preview.value = f;
}

function ask(f) {
	pending.value = f;
}

async function remove() {
	const target = pending.value;
	if (!target) return;
	busy.value = true;
	error.value = "";
	try {
		await api.deleteSavedFile(props.agent.name, target.name);
		pending.value = null;
		if (preview.value && preview.value.name === target.name) preview.value = null;
		await load();
	} catch (e) {
		error.value = errMessage(e);
		pending.value = null;
	} finally {
		busy.value = false;
	}
}

watch(
	() => props.active,
	(on) => {
		if (on && !loaded.value && !loading.value) load();
	},
	{ immediate: true }
);

// One card per day group, used by the panel (3 columns) and the View all dialog (4 columns).
const AgentLibraryGroups = {
	props: { groups: { type: Array, required: true }, columns: { type: Number, default: 3 } },
	emits: ["open", "remove"],
	setup(p, { emit: up }) {
		const moreOptions = (f) => [
			...(f.file_url
				? [{ label: "Download", icon: "download", onClick: () => download(f) }]
				: []),
			{ label: "Delete", icon: "trash-2", onClick: () => up("remove", f) },
		];
		const thumb = (f) =>
			h(
				"button",
				{
					type: "button",
					class: "flex min-w-0 flex-col gap-1 text-left",
					"aria-label": `Screenshot: ${baseName(f)}, ${stamp(f)}`,
					"data-library-thumb": "",
					onClick: () => up("open", f),
				},
				[
					h("img", {
						src: f.file_url,
						alt: "",
						loading: "lazy",
						class: "w-full rounded-md border border-outline-gray-1 object-cover",
						style: { aspectRatio: "16 / 10" },
					}),
					h("span", { class: "w-full truncate text-p-sm text-ink-gray-6" }, stamp(f)),
				]
			);
		const row = (f) =>
			h("div", { class: "flex items-center gap-3 px-4 py-2", "data-library-row": "" }, [
				h(FeatherIcon, { name: "file-text", class: "h-4 w-4 shrink-0 text-ink-gray-6" }),
				h("div", { class: "min-w-0 flex-1" }, [
					h(
						"div",
						{ class: "truncate text-p-base text-ink-gray-9", title: f.path },
						baseName(f)
					),
					h(
						"div",
						{ class: "truncate text-p-sm text-ink-gray-6" },
						`${stamp(f)} · ${formatBytes(f.size)}`
					),
				]),
				h(
					Dropdown,
					{ options: moreOptions(f), placement: "right" },
					{
						default: () =>
							h(Button, {
								variant: "ghost",
								icon: "more-horizontal",
								"aria-label": `More for ${baseName(f)}`,
								"data-library-more": "",
							}),
					}
				),
			]);
		return () =>
			p.groups.map((g) =>
				h(
					"div",
					{
						key: g.label,
						class: "flex flex-col gap-1.5",
						"data-library-group": g.label,
					},
					[
						h("div", { class: "px-1 text-sm font-medium text-ink-gray-6" }, g.label),
						h(
							"div",
							{
								class: "divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1",
							},
							[
								g.images.length
									? h(
											"div",
											{
												class: "grid gap-2 px-4 py-3",
												style: {
													gridTemplateColumns: `repeat(${p.columns}, minmax(0, 1fr))`,
												},
											},
											g.images.map(thumb)
									  )
									: null,
								...g.others.map(row),
							]
						),
					]
				)
			);
	},
};
</script>
