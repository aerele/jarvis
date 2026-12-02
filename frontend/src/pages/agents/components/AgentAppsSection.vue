<template>
	<!-- One row of the Connections card: up to three small logos, the title and the names. -->
	<div data-section="apps">
		<div class="flex items-center gap-3 px-4 py-3">
			<div v-if="connected.length" data-app-logos class="flex shrink-0 items-center">
				<span
					v-for="(a, i) in logos"
					:key="a.connector"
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
				<div class="truncate text-p-sm text-ink-gray-7">{{ summary }}</div>
			</div>
			<Button v-if="!connected.length" label="Connect" @click="connect" />
			<Button
				v-else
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
						Connect an app once. All your agents can use it.
					</p>
					<h3 class="px-1 text-sm text-ink-gray-7">
						Connected ({{ connected.length }})
					</h3>
					<FormControl
						v-if="connected.length > SEARCH_FROM"
						v-model="query"
						type="text"
						placeholder="Search apps"
					/>
					<div
						data-apps-list
						class="max-h-72 divide-y divide-outline-gray-1 overflow-y-auto rounded-xl bg-surface-gray-1"
					>
						<div
							v-for="a in listed"
							:key="a.connector"
							data-app-row
							class="flex items-center gap-3 px-4 py-3"
						>
							<span
								class="flex size-8 shrink-0 items-center justify-center rounded-lg border border-outline-gray-1 bg-surface-white"
							>
								<ConnectorLogo :preset="presetOf(a)" :size="20" />
							</span>
							<div class="min-w-0 flex-1">
								<div class="truncate text-base text-ink-gray-9">{{ a.label }}</div>
								<div
									v-if="scopeLine(a)"
									class="truncate text-p-sm text-ink-gray-7"
								>
									{{ scopeLine(a) }}
								</div>
							</div>
						</div>
					</div>
					<div class="rounded-xl bg-surface-gray-1">
						<Button
							variant="ghost"
							data-browse-apps
							class="!h-auto !w-full !justify-between !rounded-xl !px-4 !py-3 !text-base"
							label="Browse all apps"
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
// The Apps row of the Connections card: the apps the person has connected (connect once, every
// agent can use them) as a stack of logos, and the way to connect more: the existing connector
// catalogue. A click on the row opens the Apps Dialog with every connected app.
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Button, Dialog, FeatherIcon, FormControl } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { useShellStore } from "@/stores/shell";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";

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

const connected = computed(() => apps.value.filter((a) => a.connected));
const stacked = computed(() => connected.value.length >= STACK + 1);
const logos = computed(() => connected.value.slice(0, stacked.value ? STACK - 1 : STACK));
const extra = computed(() => (stacked.value ? connected.value.length - (STACK - 1) : 0));
const summary = computed(() => {
	const n = connected.value.length;
	if (!n) return "None connected";
	return n <= STACK ? connected.value.map((a) => a.label).join(", ") : `${n} apps connected`;
});
const listed = computed(() => {
	const q = query.value.trim().toLowerCase();
	return q
		? connected.value.filter((a) => String(a.label).toLowerCase().includes(q))
		: connected.value;
});

// list_my_apps does not send a preset yet: the label names the logo, and a name with no mark
// gets the generic icon.
const presetOf = (a) => a.preset || a.label;
const SCOPE = { Personal: "Connected by you", Shared: "Shared by your team" };
const scopeLine = (a) => SCOPE[a.scope] || "";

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
</script>
