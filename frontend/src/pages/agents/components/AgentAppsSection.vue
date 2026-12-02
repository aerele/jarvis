<template>
	<section class="flex flex-col gap-2" data-section="apps">
		<div class="flex items-center justify-between gap-2 px-1">
			<h3 class="text-sm text-ink-gray-5">Apps</h3>
			<Button variant="ghost" label="Connect apps" @click="connect" />
		</div>
		<div
			v-if="listed.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
		>
			<div
				v-for="a in listed"
				:key="a.key"
				:data-app="a.key"
				class="flex items-center gap-3 px-4 py-3"
			>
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
		<p v-else class="px-1 text-p-sm text-ink-gray-5" data-apps-empty>
			{{ agent.is_owner ? "No apps yet. Tick them in its settings." : "No apps yet." }}
		</p>
	</section>
</template>

<script setup>
// The apps this agent may use (its own list, AgentDTO.apps), each marked Connected when the
// viewer has connected it, and the way to connect more: the existing connector catalogue.
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { useShellStore } from "@/stores/shell";

const props = defineProps({
	agent: { type: Object, required: true },
});

const router = useRouter();
const shell = useShellStore();
const apps = ref([]);
const catalogueRoute = ref("");

// The agent's list, in its order, with the viewer's own connection state.
const listed = computed(() => {
	const mine = new Set(apps.value.filter((a) => a.connected).map((a) => a.key));
	return (props.agent.apps || []).map((a) => ({ ...a, connected: mine.has(a.key) }));
});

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
