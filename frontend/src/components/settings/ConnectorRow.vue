<template>
	<div
		class="group flex min-w-0 items-center justify-between gap-3 rounded-xl border border-outline-gray-1 bg-surface-white px-4 py-3 transition-colors hover:border-outline-gray-2"
	>
		<div
			class="flex min-w-0 flex-1 items-center gap-3.5 transition-opacity"
			:class="{ 'cursor-pointer': canManage, 'opacity-55': !row.enabled }"
			@click="canManage && emit('edit')"
		>
			<div
				class="flex size-8 shrink-0 items-center justify-center rounded-lg border border-outline-gray-1 bg-surface-gray-1"
			>
				<ConnectorLogo :preset="row.preset" :size="18" class="text-ink-gray-7" />
			</div>
			<div class="min-w-0 flex-1">
				<div class="flex flex-wrap items-center gap-2">
					<span class="truncate text-sm font-medium text-ink-gray-9">{{
						row.label
					}}</span>
					<Tooltip v-if="rowState !== 'connected'" :text="statusTip">
						<Badge
							variant="subtle"
							size="sm"
							:theme="statusTheme"
							:label="statusLabel"
						/>
					</Tooltip>
					<Badge
						v-for="badge in accessBadges"
						:key="badge.label"
						variant="subtle"
						size="sm"
						:theme="badge.theme"
						:label="badge.label"
					/>
					<span
						v-if="rowState === 'connected' && hasActionTotal && !accessBadges.length"
						class="text-xs text-ink-gray-5"
					>
						No permissions
					</span>
				</div>
				<div v-if="rowState === 'failed'" class="mt-0.5 truncate text-xs text-ink-red-4">
					Last test failed{{ testWhen }}.
				</div>
			</div>
		</div>

		<div class="flex shrink-0 items-center gap-1">
			<Button
				v-if="rowState === 'not-connected'"
				variant="ghost"
				size="sm"
				iconLeft="log-in"
				label="Connect"
				:loading="signingIn && !tabLooksClosed"
				loading-text="Waiting…"
				@click="doSignIn"
			/>
			<Button
				variant="ghost"
				size="sm"
				icon="refresh-cw"
				:loading="testing"
				:tooltip="'Test connection'"
				@click="emit('test')"
			/>
			<Button
				v-if="canManage"
				variant="ghost"
				size="sm"
				icon="edit-2"
				:tooltip="'Edit'"
				@click="emit('edit')"
			/>
			<Button
				v-if="rowState === 'connected' && isOauth"
				variant="ghost"
				size="sm"
				icon="log-out"
				:loading="disconnecting"
				:tooltip="'Disconnect'"
				@click="doDisconnect"
			/>
			<Button
				v-else-if="canManage"
				variant="ghost"
				size="sm"
				theme="red"
				icon="trash-2"
				:tooltip="'Delete'"
				@click="emit('delete')"
			/>

			<span class="mx-1 h-4 w-px bg-outline-gray-1" aria-hidden="true" />
			<Tooltip :text="row.enabled ? 'Disable' : 'Enable'">
				<Switch
					:modelValue="!!row.enabled"
					:disabled="!canManage || toggling"
					@update:modelValue="(v) => emit('toggle', v)"
				/>
			</Tooltip>
		</div>
	</div>
</template>

<script setup>
// One connector row - shared by ConnectorsPane's "Shared" and "Mine" lists.
// Copies PersonalisationSettings' row idiom (Badge + Switch + ghost icon
// Buttons) and PromotionStatusChip's Badge+Tooltip status idiom. Key rows and
// OAuth rows (auth_method "OAuth") share one 5-state model (design:
// RowStates.dc.html) - see rowState below.
import { computed, onBeforeUnmount, ref } from "vue";
import { Badge, Button, Switch, Tooltip, confirmDialog, toast } from "frappe-ui";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";
import { signIn } from "@/components/settings/oauthSignin";
import { disconnectOauth } from "@/api";
import { brand } from "@/branding";
import { errHtml } from "@/lib/errors";
import { timeAgo } from "@/utils/datetime";

const props = defineProps({
	row: { type: Object, required: true },
	// Shared rows are read-only for a non-admin: Test stays available (the
	// backend gates it on read, not write) but the toggle/edit/delete actions
	// are hidden entirely rather than shown disabled. Connect/Disconnect are
	// NOT gated on this - see the template comment above.
	canManage: { type: Boolean, default: true },
	// Split so flipping the Switch never spins the Test button and vice versa
	// (each control's :loading/:disabled reads only its own action's flag) -
	// mirrors PersonalisationSettings' rowActing, which likewise only ever
	// disables its own Switch and never leaks into another control.
	testing: { type: Boolean, default: false },
	toggling: { type: Boolean, default: false },
});
const emit = defineEmits(["test", "edit", "delete", "toggle", "reload"]);

const isOauth = computed(() => props.row.auth_method === "OAuth");

// ── unified row state ────────────────────────────────────────────────────
// The one if-chain each state's theme/label/tooltip/subtext/button used to
// repeat separately (and could drift). needs_static_client is checked ahead
// of oauth_configured because it's the authoritative "an admin must act"
// signal (spec-compliant client, MCP_OAUTH_CLIENT_DESIGN.md §8) - a row that
// needs a client id/secret always reads "Setup needed" even if
// oauth_configured happens to lag behind it.
const rowState = computed(() => {
	if (!props.row.enabled) return "disabled";
	if (isOauth.value) {
		if (props.row.oauth_connected) return "connected";
		if (props.row.needs_static_client) return "setup-needed";
		if (props.row.oauth_configured) return "not-connected";
		return "setup-needed";
	}
	if (props.row.last_test_status === "Passed") return "connected";
	if (props.row.last_test_status === "Failed") return "failed";
	return "not-tested";
});

const STATE_THEME = {
	disabled: "gray",
	connected: "green",
	"setup-needed": "orange",
	"not-connected": "gray",
	failed: "red",
	"not-tested": "gray",
};
const STATE_LABEL = {
	disabled: "Disabled",
	connected: "Connected",
	"setup-needed": "Setup needed",
	"not-connected": "Not connected",
	failed: "Failed",
	"not-tested": "Not tested",
};
const statusTheme = computed(() => STATE_THEME[rowState.value]);
const statusLabel = computed(() => STATE_LABEL[rowState.value]);

const actionSummary = computed(() => props.row.allowed_actions || props.row.action_summary);
const hasActionTotal = computed(() => (actionSummary.value?.total || 0) > 0);

const accessBadges = computed(() => {
	const summary = actionSummary.value;
	if (!summary || !summary.total) return [];
	const badges = [];
	if (summary.read_allowed > 0) badges.push({ label: "Read", theme: "green" });
	if (summary.write_allowed > 0) badges.push({ label: "Write", theme: "orange" });
	return badges;
});

// last_test_at's "when" suffix, shared by the Failed tooltip and subtext.
const testWhen = computed(() =>
	props.row.last_test_at ? ` ${timeAgo(props.row.last_test_at)}` : ""
);

const statusTip = computed(() => {
	switch (rowState.value) {
		case "disabled":
			return "Turned off, won't be offered in chat.";
		case "connected":
			return isOauth.value
				? "You're connected. Only you can use this connection."
				: `Last test passed${testWhen.value}.`;
		case "setup-needed":
			return "Ask your admin to finish setup.";
		case "not-connected":
			return "Sign in to start using this connector.";
		case "failed":
			return `Last test failed${testWhen.value}.`;
		default:
			return "Run a test to confirm it's reachable.";
	}
});

// ── connect / disconnect ─────────────────────────────────────────────────
const signingIn = ref(false);
// True once the vendor tab looks closed. The poll keeps running (a tab that
// only navigated cross-origin reads closed too), so the button goes back to
// "Sign in" and a press restarts the flow instead of leaving it stuck.
const tabLooksClosed = ref(false);
const disconnecting = ref(false);
let currentSignIn = null;
let signInGen = 0;

async function doSignIn() {
	if (signingIn.value && !tabLooksClosed.value) return;
	if (currentSignIn) currentSignIn.cancel();
	const gen = ++signInGen;
	signingIn.value = true;
	tabLooksClosed.value = false;
	try {
		// signIn() returns a promise (with a .cancel()) that resolves once the
		// flow has a verdict; passing the row's own name (not a factory) since
		// the row already exists.
		const pending = signIn(props.row.name, {
			label: props.row.label,
			agentName: brand.agentName,
			onTabClosed: () => {
				if (gen === signInGen) tabLooksClosed.value = true;
			},
		});
		currentSignIn = pending;
		const result = await pending;
		if (gen !== signInGen) return; // replaced by a later press
		if (result.status === "connected") {
			emit("reload");
		} else if (result.status === "error") {
			toast.error(errHtml({ message: result.message }, "Connector sign-in did not finish."));
		} else if (result.status === "timeout") {
			toast.error(
				"Connector sign-in did not finish in time. Sign in again and finish the steps without pausing."
			);
		}
		// "navigated": this tab is leaving (popup was blocked) - nothing left to do.
	} finally {
		if (gen === signInGen) {
			signingIn.value = false;
			tabLooksClosed.value = false;
			currentSignIn = null;
		}
	}
}

// The poll can run for up to 10 minutes; stop it (and keep its late verdict
// from toasting or reloading) once the row is gone.
onBeforeUnmount(() => {
	signInGen++;
	if (currentSignIn) currentSignIn.cancel();
});

function doDisconnect() {
	confirmDialog({
		title: "Disconnect this app?",
		message: `${brand.agentName} will no longer be able to use "${props.row.label}" until you connect again.`,
		onConfirm: async ({ hideDialog }) => {
			disconnecting.value = true;
			try {
				await disconnectOauth(props.row.name);
				hideDialog();
				toast.success("Disconnected");
				emit("reload");
			} catch (e) {
				toast.error(errHtml(e, "This app was not disconnected."));
			} finally {
				disconnecting.value = false;
			}
		},
	});
}
</script>
