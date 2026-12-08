<script setup>
// BLD-4 (U22): the apps a builder card needs that the person has not connected yet, from the
// server's `card.connect` ([{connector, label, ready}], `connector` = the app key). One row each:
// the app's name and a Connect button, or "Connected" once it is. The button opens the same place
// the Agent settings Apps area sends the person (AgentAppsSection.connect): the Connectors pane
// of Settings, in browse mode. That pane has no "done" event, so when the Settings dialog
// closes (or the window gets focus back after a sign-in in another tab) the person's own
// connected apps are read again (list_my_apps) and each app found there turns ready.
// Confirm is never blocked: the routine saves off and an agent saves with the app on its list.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Badge, Button } from "frappe-ui";
import * as agentsApi from "@/api/agentsFramework";
import { useShellStore } from "@/stores/shell";

const props = defineProps({
	connect: { type: Array, required: true },
});

const shell = useShellStore();
const connected = ref(new Set());
const waiting = ref(false);

const rows = computed(() =>
	props.connect.map((c) => ({ ...c, done: !!c.ready || connected.value.has(c.connector) })),
);

function open() {
	waiting.value = true;
	shell.openSettings("connectors", { browse: true });
}

async function refresh() {
	if (!waiting.value) return;
	try {
		const res = (await agentsApi.listMyApps()) || {};
		const next = new Set(connected.value);
		for (const a of res.apps || []) if (a.connected) next.add(a.key);
		connected.value = next;
	} catch {
		// The buttons stay as they are: the person can press again.
	}
	if (rows.value.every((r) => r.done)) waiting.value = false;
}

watch(
	() => shell.settingsOpen,
	(open, was) => {
		if (was && !open) refresh();
	},
);
window.addEventListener("focus", refresh);
onBeforeUnmount(() => window.removeEventListener("focus", refresh));
</script>

<template>
	<div data-connect-apps>
		<div
			v-for="r in rows"
			:key="r.connector"
			:data-connect="r.connector"
			class="jv-pcard-connect"
		>
			<span>Needs {{ r.label }}</span>
			<b>
				<Badge v-if="r.done" label="Connected" theme="green" variant="subtle" size="sm" />
				<Button v-else size="sm" :label="`Connect ${r.label}`" @click="open" />
			</b>
		</div>
	</div>
</template>

<style scoped>
/* the same row as the card's own key and value rows (PendingCard .jv-pcard-kv) */
.jv-pcard-connect {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	padding: 2px 0;
}
.jv-pcard-connect span {
	color: var(--pc-text-3);
}
.jv-pcard-connect b {
	font-weight: 500;
	text-align: right;
}
</style>
