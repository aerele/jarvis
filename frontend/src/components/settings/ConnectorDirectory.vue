<template>
	<div class="flex flex-col gap-4">
		<!-- Same search control as AgentsList / NotesView: fixed width, search
		     icon prefix, left-aligned with the category chips below it. The
		     custom-server entry sits at the right end of this row: it is the one
		     action that is not an app card, so it stays out of the grid. -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<FormControl
				type="text"
				class="w-72 max-w-full"
				placeholder="Search apps"
				:modelValue="query"
				@update:modelValue="(v) => (query = v)"
			>
				<template #prefix>
					<FeatherIcon name="search" class="size-4 text-ink-gray-5" />
				</template>
				<template v-if="query" #suffix>
					<button
						type="button"
						aria-label="Clear search"
						class="flex items-center text-ink-gray-4 hover:text-ink-gray-7"
						@click="query = ''"
					>
						<FeatherIcon name="x" class="size-3.5" />
					</button>
				</template>
			</FormControl>
			<Button
				variant="ghost"
				size="sm"
				iconLeft="link"
				label="Add custom URL"
				@click="emit('add-custom')"
			/>
		</div>

		<!-- Option chips: plain Buttons toggling subtle (selected) / ghost, not
		     TabButtons - a segmented control reads wrong once there are this
		     many options, and this app has no pill-chip component of its own.
		     Not solid: it turns near-white in the dark theme. -->
		<div v-if="categories.length" class="flex flex-wrap gap-2">
			<Button
				v-for="c in categories"
				:key="c.value"
				:label="c.label"
				size="sm"
				:variant="activeCategory === c.value ? 'subtle' : 'ghost'"
				@click="activeCategory = c.value"
			/>
		</div>

		<p v-if="!filtered.length" class="py-8 text-center text-p-sm text-ink-gray-5">
			No apps match.
		</p>
		<div v-else class="grid grid-cols-1 gap-3 sm:grid-cols-2">
			<ConnectorCard
				v-for="entry in filtered"
				:key="entry.name"
				:entry="entry"
				:category-label="CATEGORY_LABELS[entry.category] || entry.category"
				:connected="isAdded(entry)"
				:app-registered="isAppRegistered(entry)"
				@connect="emit('add', entry.name)"
				@open-settings="emit('open-settings', $event)"
			/>
		</div>
	</div>
</template>

<script setup>
// Browse tab (Option B, Directory.dc.html) - a searchable, categorized catalog
// grid, one card per preset, replacing the old "pick from a Select" step
// inside AddConnectorDialog. Pressing a card's Add (or the search row's Add
// custom URL) doesn't connect anything itself - it just tells ConnectorsPane
// which preset to open AddConnectorDialog against; every actual connect
// action still lives in that dialog.
import { computed, ref } from "vue";
import { Button, FeatherIcon, FormControl } from "frappe-ui";
import ConnectorCard from "@/components/settings/ConnectorCard.vue";

const props = defineProps({
	// listConnectors()'s catalog: [{ name, key, auth, category, description,
	// logo, help_url, hint, token_hint, token_help_url, guide_url, coming_soon }],
	// enabled providers in catalog order. A coming_soon one is shown but cannot be added.
	catalog: { type: Array, default: () => [] },
	// Every row visible to the current viewer (Shared + their own Mine, exactly
	// what ConnectorsPane's Installed tab renders) - drives the "Added" badge
	// below without a second round-trip. isAdded further filters this to rows
	// the viewer can actually USE (F9): "mine" is by definition the viewer's
	// own Personal rows, but a Shared row an admin hasn't finished setting up
	// (needs_static_client) doesn't count for a plain user, who would
	// otherwise see "Added" for something they can't sign in to yet.
	installedRows: { type: Array, default: () => [] },
});
const emit = defineEmits(["add", "add-custom", "open-settings"]);

const query = ref("");
const activeCategory = ref("all");

// Fixed display order (catalog.py's own category grouping order), label text
// per the design's copy. A category with no enabled catalog entry never shows
// up as a chip - "Web" earns a chip only once something in it ships.
const CATEGORY_LABELS = {
	payments: "Payments",
	accounting: "Accounting",
	crm: "CRM",
	commerce: "Commerce",
	work: "Work",
	communication: "Communication",
	files: "Files",
	design: "Design",
	support: "Support",
	data: "Data",
	web: "Web",
	automation: "Automation",
	docs: "Docs",
	dev: "Developer",
};

const categories = computed(() => {
	const present = new Set(props.catalog.map((e) => e.category));
	const chips = Object.keys(CATEGORY_LABELS)
		.filter((key) => present.has(key))
		.map((key) => ({ value: key, label: CATEGORY_LABELS[key] }));
	return chips.length ? [{ value: "all", label: "All" }, ...chips] : [];
});

const filtered = computed(() => {
	const q = query.value.trim().toLowerCase();
	const matches = props.catalog.filter((entry) => {
		if (activeCategory.value !== "all" && entry.category !== activeCategory.value)
			return false;
		if (!q) return true;
		return (
			entry.name.toLowerCase().includes(q) ||
			(entry.description || "").toLowerCase().includes(q)
		);
	});
	// Coming-soon cards go last; the sort is stable, so catalog order holds inside each group.
	return matches.sort((a, b) => Boolean(a.coming_soon) - Boolean(b.coming_soon));
});

// A sign-in app is "Connected" only once this viewer signed in, Shared rows
// included: an admin installs a Shared app, and each user still signs in with
// their own account. Until then the card keeps Connect, which opens that row
// (ConnectorsPane.openAddDialog). A key app counts once a row is usable: a
// Personal row always, a Shared row once it is past needs_static_client.
function isAdded(entry) {
	return props.installedRows.some(
		(row) =>
			row.preset === entry.name &&
			(row.auth_method === "OAuth"
				? !!row.oauth_connected
				: row.scope === "Personal" || !row.needs_static_client)
	);
}

// A bring-your-own-app preset needs setup until a row this viewer can see has
// its OAuth app registered (an admin's Shared row, or their own).
function isAppRegistered(entry) {
	return props.installedRows.some(
		(row) =>
			row.preset === entry.name && row.auth_method === "OAuth" && !row.needs_static_client
	);
}
</script>
