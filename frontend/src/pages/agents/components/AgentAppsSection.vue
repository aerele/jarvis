<template>
	<!-- One row of the Connections card: this agent's apps as up to three small logos, the
	     title and the names. -->
	<div data-section="apps">
		<div class="flex items-center gap-3 px-4 py-3">
			<div v-if="listed.length" data-app-logos class="flex shrink-0 items-center">
				<span
					v-for="(a, i) in logos"
					:key="a.key"
					data-app-logo
					class="flex size-6 items-center justify-center rounded-md border border-outline-gray-1 bg-surface-white ring-2 ring-surface-gray-1"
					:class="i ? '-ml-1' : ''"
				>
					<ConnectorLogo :preset="presetOf(a)" :size="15" />
				</span>
				<span
					v-if="extra"
					data-app-more
					class="-ml-1 flex size-6 items-center justify-center rounded-md border border-outline-gray-1 bg-surface-gray-3 text-xs font-medium text-ink-gray-8 ring-2 ring-surface-gray-1"
					>+{{ extra }}</span
				>
			</div>
			<FeatherIcon v-else name="grid" class="size-5 shrink-0 text-ink-gray-6" />
			<div class="min-w-0 flex-1">
				<div class="truncate text-base text-ink-gray-9">Apps</div>
				<div class="truncate text-p-sm text-ink-gray-7" data-apps-summary>
					{{ summary }}
				</div>
			</div>
			<Button
				v-if="!listed.length && agent.is_owner && agent.ability !== 'custom'"
				data-choose-apps
				label="Choose apps"
				@click="emit('choose')"
			/>
			<Button
				v-else-if="listed.length"
				variant="ghost"
				icon="chevron-right"
				label="Show apps"
				@click="dialogOpen = true"
			/>
		</div>

		<Dialog v-model="dialogOpen" :options="{ title: 'Apps', size: 'sm' }">
			<template #body-content>
				<div class="flex flex-col gap-3">
					<p class="text-p-base text-ink-gray-7">
						The apps {{ agent.agent_name }} may use. It works in an app once you have
						connected it.
					</p>
					<FormControl
						v-if="listed.length > SEARCH_FROM"
						v-model="query"
						type="text"
						placeholder="Search apps"
					/>
					<div
						data-apps-list
						class="max-h-72 divide-y divide-outline-gray-1 overflow-y-auto rounded-xl bg-surface-gray-1"
					>
						<div
							v-for="a in shown"
							:key="a.key"
							:data-app="a.key"
							data-app-row
							class="flex items-center gap-3 px-4 py-3"
						>
							<span
								class="flex size-8 shrink-0 items-center justify-center rounded-lg border border-outline-gray-1 bg-surface-white"
							>
								<ConnectorLogo :preset="presetOf(a)" :size="20" />
							</span>
							<span class="min-w-0 flex-1 truncate text-base text-ink-gray-9">{{
								a.label
							}}</span>
							<Badge
								variant="subtle"
								:theme="a.connected ? 'green' : 'gray'"
								:label="a.connected ? 'Connected' : 'Not connected'"
							/>
						</div>
					</div>
					<div class="rounded-xl bg-surface-gray-1">
						<Button
							variant="ghost"
							data-browse-apps
							class="!h-auto !w-full !justify-between !rounded-xl !px-4 !py-3 !text-base"
							label="Connect apps"
							iconRight="chevron-right"
							@click="browse"
						/>
					</div>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// The Apps row of the Connections card: the apps this agent may use (its own list,
// AgentDTO.apps, in its order) as a stack of logos. A click opens the Apps Dialog: every app of
// the list, marked Connected when the viewer has connected it (list_my_apps, by key), and the
// way to connect more: the existing connector catalogue. With no apps, the owner gets
// "Choose apps" (the Abilities tab of the settings, where the list is ticked), except a legacy
// custom agent, whose settings have no such list.
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button, Dialog, FeatherIcon, FormControl } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { useShellStore } from "@/stores/shell";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// the panel bumps this when something may have changed (an app was connected in the chat)
	refresh: { type: Number, default: 0 },
});
const emit = defineEmits(["choose"]);

const router = useRouter();
const shell = useShellStore();
const apps = ref([]);
const catalogueRoute = ref("");

const dialogOpen = ref(false);
const query = ref("");
// the search only helps a long list
const SEARCH_FROM = 5;
// up to 3 logos; from 4 apps on, 2 logos and a "+N" chip
const STACK = 3;

// The agent's list, in its order, with the viewer's own connection state (and the preset of
// the connector, when the server sends one, for the logo).
const listed = computed(() => {
	const mine = new Map(apps.value.filter((a) => a.connected).map((a) => [a.key, a]));
	return (props.agent.apps || []).map((a) => ({
		...a,
		preset: a.preset || (mine.get(a.key) || {}).preset || "",
		connected: mine.has(a.key),
	}));
});
const stacked = computed(() => listed.value.length >= STACK + 1);
const logos = computed(() => listed.value.slice(0, stacked.value ? STACK - 1 : STACK));
const extra = computed(() => (stacked.value ? listed.value.length - (STACK - 1) : 0));
const summary = computed(() => {
	const n = listed.value.length;
	if (!n) return props.agent.is_owner ? "None chosen yet" : "No apps yet";
	return n <= STACK ? listed.value.map((a) => a.label).join(", ") : `${n} apps`;
});
const shown = computed(() => {
	const q = query.value.trim().toLowerCase();
	return q
		? listed.value.filter((a) => String(a.label).toLowerCase().includes(q))
		: listed.value;
});

// The logo is keyed on the connector preset; without one the label names it, and a name with
// no mark gets the generic icon.
const presetOf = (a) => a.preset || a.label;

function browse() {
	dialogOpen.value = false;
	connect();
}

async function load() {
	try {
		const res = (await api.listMyApps()) || {};
		apps.value = res.apps || [];
		catalogueRoute.value = res.catalogue_route || "";
	} catch {
		// The list is a convenience: the button still works without it.
		apps.value = [];
	}
}

// The catalogue is the Connectors pane of Settings (the router has no page for it), so that is
// where the button goes. A route from the server wins when the router knows it: the router's
// catch-all makes every path "resolve", so a NotFound match counts as unknown. A
// `?settings=<pane>` route opens that pane here, since the app reads that param only on load.
function connect() {
	const to = catalogueRoute.value;
	const resolved = to ? router.resolve(to) : null;
	if (resolved && resolved.name !== "NotFound" && resolved.matched?.length) {
		const pane = resolved.query?.settings;
		if (pane) return shell.openSettings(pane, { browse: true });
		return router.push(to);
	}
	shell.openSettings("connectors", { browse: true });
}

onMounted(load);
watch(() => props.refresh, load);
</script>
