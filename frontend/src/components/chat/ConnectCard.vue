<script setup>
// The Connect card: the agent asked the person to connect an app (a ```jarvis-connect block).
// The button starts the same sign-in the agent setup dialog uses. Nothing is shown for an app
// that is not in the catalogue, and a connected app says so with no button.
import { onMounted, ref } from "vue";
import { Button } from "frappe-ui";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";
import { connectCard } from "@/api/agentsFramework";
import { signIn } from "@/components/settings/oauthSignin";
import { errMessage } from "@/lib/errors";
import { useShellStore } from "@/stores/shell";

const props = defineProps({
	// the app key from the block
	app: { type: String, required: true },
});

// {app, label, preset?, connector, connected, browse?}, or null while loading and when the app is unknown
const info = ref(null);
const busy = ref(false);
const error = ref("");

onMounted(async () => {
	try {
		const res = await connectCard(props.app);
		if (res && (res.connected || res.connector || res.browse)) info.value = res;
	} catch (e) {
		info.value = null;
	}
});

async function connect() {
	// Not added for her yet: open that app's own add dialog on the Connectors page (no Browse
	// list to pick from), where she adds it and signs in.
	if (!info.value.connector)
		return useShellStore().openSettings("connectors", {
			browse: true,
			open: info.value.preset || info.value.label,
		});
	busy.value = true;
	error.value = "";
	try {
		const res = await signIn(info.value.connector, { label: info.value.label });
		if (res && res.status === "error") error.value = res.message;
		else if (res && res.status === "connected")
			info.value = { ...info.value, connected: true };
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		busy.value = false;
	}
}
</script>

<template>
	<div v-if="info" class="jv-ccard">
		<div class="jv-ccard-box">
			<div class="jv-ccard-ic">
				<ConnectorLogo :preset="info.preset || info.label" :size="20" />
			</div>
			<div class="jv-ccard-txt">
				<span class="jv-ccard-title">
					{{ info.connected ? `${info.label} is connected` : `Connect ${info.label}` }}
				</span>
				<span v-if="error" class="jv-ccard-sub jv-ccard-err">{{ error }}</span>
				<span v-else-if="!info.connected" class="jv-ccard-sub">{{
					info.connector
						? "Needs your own sign-in."
						: `Add ${info.label} in Connectors, then sign in.`
				}}</span>
			</div>
			<Button v-if="!info.connected" variant="solid" :loading="busy" @click="connect">
				Connect
			</Button>
		</div>
	</div>
</template>

<style scoped>
.jv-ccard {
	width: 100%;
	max-width: 640px;
	margin-top: 12px;
}
.jv-ccard-box {
	display: flex;
	align-items: center;
	gap: 11px;
	padding: 11px 12px;
	border: 1px solid var(--border-2);
	background: var(--surface);
	border-radius: 14px;
}
.jv-ccard-ic {
	flex: none;
	width: 34px;
	height: 34px;
	border-radius: 8px;
	display: flex;
	align-items: center;
	justify-content: center;
	background: var(--surface-2);
	color: var(--text-2);
}
.jv-ccard-txt {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	gap: 1px;
}
.jv-ccard-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
}
.jv-ccard-sub {
	font-size: 12px;
	color: var(--text-2);
}
.jv-ccard-err {
	color: var(--text-2);
}
</style>
