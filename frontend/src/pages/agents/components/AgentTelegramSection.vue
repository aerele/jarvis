<template>
	<!-- One row of the Connections card: the Telegram mark, its state, and Link or a More menu. -->
	<div data-section="telegram" class="flex flex-col gap-1 px-4 py-3">
		<div class="flex items-center gap-3">
			<FeatherIcon
				v-if="plain"
				name="send"
				aria-label="Telegram"
				class="size-4 shrink-0 text-ink-gray-7"
			/>
			<span
				v-else
				data-telegram-mark
				class="flex size-6 shrink-0 items-center justify-center rounded-full"
				style="background: #229ed9"
			>
				<FeatherIcon name="send" aria-label="Telegram" class="size-3 text-white" />
			</span>
			<div class="min-w-0 flex-1">
				<div class="truncate text-base text-ink-gray-9">Telegram</div>
				<div class="truncate text-p-sm text-ink-gray-7">
					{{ linked ? "Linked" : plain ? "Not linked to you yet" : "Not linked" }}
				</div>
			</div>
			<Dropdown v-if="linked" placement="right" :options="menu">
				<Button
					variant="ghost"
					icon="more-horizontal"
					label="More"
					:loading="busy === 'unlink'"
				/>
			</Dropdown>
			<Button v-else label="Link Telegram" :loading="busy === 'link'" @click="link" />
		</div>
		<div
			v-if="linkInfo"
			data-link-code
			class="flex items-center gap-2"
			:class="plain ? 'pl-7' : 'pl-9'"
		>
			<p class="min-w-0 flex-1 text-p-sm text-ink-gray-8">
				Send <b>/link {{ linkInfo.code }}</b> to @{{ linkInfo.bot_username }} on Telegram.
			</p>
			<Button variant="ghost" label="Copy" @click="copyCode" />
		</div>
	</div>
</template>

<script setup>
// The Telegram row of the owner's Connections card: link (shows the code to send to the bot, then
// asks every 5 s for up to 10 minutes whether it arrived) and unlink.
import { computed, onBeforeUnmount, ref } from "vue";
import { Button, Dropdown, FeatherIcon, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import { copyToClipboard } from "@/lib/copyToClipboard";

// `plain`: a row of a list (the routine page's "Where to ask me"): a plain mark, no blue disc.
const props = defineProps({
	agent: { type: Object, required: true },
	plain: { type: Boolean, default: false },
});
const emit = defineEmits(["updated"]);

const busy = ref("");
const linkInfo = ref(null);
const menu = computed(() => [{ label: "Unlink Telegram", icon: "link-2", onClick: unlink }]);
const linked = ref(!!(props.agent.telegram && props.agent.telegram.linked));

async function link() {
	busy.value = "link";
	try {
		linkInfo.value = await api.startChannelLink(props.agent.name);
		startPolling();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

// The code is shown to be sent to the bot as `/link CODE`: Copy puts that text on the clipboard.
async function copyCode(event) {
	if (await copyToClipboard(`/link ${linkInfo.value.code}`, event?.currentTarget)) {
		toast.success("Copied");
	} else {
		toast.error("Could not copy. Select the text instead.");
	}
}

const POLL_MS = 5000;
const POLL_MAX = 120;
let pollTimer = null;
function stopPolling() {
	clearInterval(pollTimer);
	pollTimer = null;
}
function startPolling() {
	stopPolling();
	let ticks = 0;
	pollTimer = setInterval(async () => {
		if (++ticks >= POLL_MAX) stopPolling();
		try {
			const res = await api.getAgent(props.agent.name);
			if (pollTimer === null && ticks < POLL_MAX) return;
			if (res && res.telegram && res.telegram.linked) {
				stopPolling();
				linked.value = true;
				linkInfo.value = null;
				emit("updated", { ...props.agent, ...res });
			}
		} catch (e) {
			// keep polling; the next tick tries again
		}
	}, POLL_MS);
}
onBeforeUnmount(stopPolling);

async function unlink() {
	stopPolling();
	busy.value = "unlink";
	try {
		await api.unlinkChannel(props.agent.name);
		linked.value = false;
		linkInfo.value = null;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}
</script>
