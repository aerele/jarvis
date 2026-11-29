<template>
	<section class="flex flex-col gap-2" data-section="apps">
		<div class="flex items-center justify-between gap-2 px-1">
			<h3 class="text-sm text-ink-gray-5">Apps</h3>
			<Button variant="ghost" label="Connect apps" @click="connect" />
		</div>
		<div
			v-if="connected.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
		>
			<div
				v-for="a in connected"
				:key="a.connector"
				class="flex items-center gap-3 px-4 py-3"
			>
				<span class="min-w-0 flex-1 truncate text-base text-ink-gray-9">{{
					a.label
				}}</span>
				<Badge variant="subtle" theme="green" label="Connected" />
			</div>
		</div>
		<p class="px-1 text-p-sm text-ink-gray-5">
			Connect an app once. All your agents can use it.
		</p>
	</section>
</template>

<script setup>
// Apps the person has connected (connect once, every agent can use them) and the way to
// connect more: the existing connector catalogue.
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { useShellStore } from "@/stores/shell";

const router = useRouter();
const shell = useShellStore();
const apps = ref([]);
const catalogueRoute = ref("");

const connected = computed(() => apps.value.filter((a) => a.connected));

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
