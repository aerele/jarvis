<template>
	<!-- Nothing at all for the many users without a linked number, and nothing while the
	     first answer is out, so General does not jump for them. -->
	<div v-if="failed || numbers.length">
		<hr class="my-8" />
		<h3 class="text-base font-semibold text-ink-gray-9">Your WhatsApp</h3>

		<div v-if="failed && !numbers.length" class="mt-2 flex items-center gap-2">
			<span class="text-p-sm text-ink-gray-6">Could not check your WhatsApp number.</span>
			<Button
				variant="subtle"
				label="Retry"
				iconLeft="refresh-cw"
				:loading="loading"
				@click="load"
			/>
		</div>

		<template v-else>
			<p class="mt-2 max-w-lg text-p-sm text-ink-gray-6">
				{{ info.assistant_name || "The assistant" }} is an AI, not a person. It is Jarvis
				on WhatsApp: it works with your permissions and answers from
				{{ info.business_number || "your company's business number" }}. Any change or send
				waits for your approval. You can approve a new draft with the button under its
				message, and everything else here in Jarvis.
			</p>
			<p class="mt-2 max-w-lg text-p-sm text-ink-gray-6">
				Messages you send to that number are stored in Jarvis, and AI reads your requests.
				Phone numbers, bank details and salaries are never shown on WhatsApp.
			</p>

			<div
				v-for="n in numbers"
				:key="n.number"
				class="mt-4 flex max-w-lg flex-col gap-3 rounded-xl border border-outline-gray-1 bg-surface-white px-4 py-3"
				data-my-number
			>
				<div class="flex items-center justify-between gap-3">
					<div class="flex min-w-0 flex-wrap items-center gap-2">
						<span class="truncate text-sm font-medium text-ink-gray-9">
							{{ displayNumber(n.number) }}
						</span>
						<Badge
							variant="subtle"
							size="sm"
							:label="n.state === 'verified' ? 'Verified' : 'Not verified'"
							:theme="n.state === 'verified' ? 'green' : 'orange'"
						/>
					</div>
					<Button
						v-if="n.state !== 'verified'"
						class="shrink-0"
						:variant="shown(n) ? 'subtle' : 'solid'"
						:label="n.state === 'none' ? 'Get code' : 'Get a new code'"
						:loading="busy === n.number"
						:disabled="!info.business_number"
						@click="getCode(n)"
					/>
				</div>

				<div v-if="shown(n)" class="flex flex-col gap-3">
					<div class="flex items-center gap-2">
						<span
							class="text-2xl font-semibold tabular-nums tracking-widest text-ink-gray-9"
							data-code
						>
							{{ code.value }}
						</span>
						<Button
							variant="ghost"
							size="sm"
							:icon="copied ? 'check' : 'copy'"
							label="Copy code"
							tooltip="Copy code"
							@click="copy"
						/>
					</div>
					<p class="text-p-sm text-ink-gray-6">
						Send only this code from {{ displayNumber(n.number) }} to
						{{ info.business_number }} within {{ code.minutes }} minutes. By sending it
						you agree to get WhatsApp messages from this business number.
					</p>
					<div class="flex flex-wrap items-center gap-3">
						<Button
							variant="solid"
							label="Open WhatsApp"
							iconLeft="external-link"
							:link="codeLink(info.business_number, code.value)"
						/>
						<span class="text-p-sm text-ink-gray-5" role="status">
							{{
								failed
									? "Could not check for your message. Trying again."
									: "Waiting for your message. This can take a few minutes."
							}}
						</span>
					</div>
				</div>
				<p v-else class="text-p-sm text-ink-gray-6" role="status">{{ line(n) }}</p>
			</div>
		</template>
	</div>
</template>

<script setup>
// The user's side of the WhatsApp assistant: prove the phone is theirs. The code is in this
// component's memory only. The server keeps a hash, so a reload needs a new code.
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from "vue";
import { Badge, Button, toast } from "frappe-ui";
import { whatsappCreateCode, whatsappMyNumbers } from "@/api";
import { errHtml } from "@/lib/errors";
import { codeLink, displayNumber } from "./whatsappAssistant";

const POLL_MS = 5000;

const info = ref({});
const numbers = computed(() => info.value.numbers || []);
const loading = ref(false);
const failed = ref(false);
const busy = ref("");
// { number, value, minutes } of the code on screen, or null.
const code = ref(null);
const copied = ref(false);
let timer = null;
// False while the pane is closed or hidden: an answer that comes in then starts no new wait.
let watching = true;

const shown = (n) => code.value?.number === n.number && n.state === "pending";

function line(n) {
	if (n.state === "verified" && info.value.business_number) {
		const name = info.value.assistant_name;
		return name
			? `Write to ${info.value.business_number} and mention ${name}. For 10 minutes after that, or after its last message, every message you send there goes to ${name}.`
			: "You can use the assistant once your manager gives it a name.";
	}
	if (!info.value.business_number)
		return "Your company has not connected its WhatsApp number yet. Ask your manager.";
	if (n.state === "expired") return "Your code has expired. Get a new one.";
	if (n.state === "locked") return "Too many wrong codes were sent. Get a new one.";
	if (n.state === "pending")
		return "You have a code that still works. If you no longer have it, get a new one.";
	return "Get a code and send it from this phone, to show that the number is yours.";
}

async function load() {
	loading.value = true;
	try {
		info.value = (await whatsappMyNumbers()) || {};
		failed.value = false;
	} catch {
		failed.value = true;
	} finally {
		loading.value = false;
	}
}

async function getCode(n) {
	busy.value = n.number;
	try {
		const { code: value, valid_minutes } = await whatsappCreateCode(n.number);
		const until = Date.now() + valid_minutes * 60000;
		code.value = { number: n.number, value, minutes: valid_minutes, until };
		n.state = "pending";
		watchForMessage();
	} catch (e) {
		toast.error(errHtml(e, "Could not get a code."));
		await load();
	} finally {
		busy.value = "";
	}
}

// The site reads its messages once a minute. Ask until the code is used, expired or locked. The
// code's own end stops it too, for when no answer comes at all.
function watchForMessage() {
	clearTimeout(timer);
	timer = setTimeout(async () => {
		const asked = code.value;
		await load();
		if (!watching || !asked || asked !== code.value) return;
		const row = numbers.value.find((n) => n.number === asked.number);
		const over = Date.now() >= asked.until;
		if (row && shown(row) && !over) return watchForMessage();
		if (row?.state === "pending") row.state = "expired";
		code.value = null;
		if (row?.state === "verified") toast.success("Your WhatsApp number is verified");
	}, POLL_MS);
}

async function copy() {
	try {
		await navigator.clipboard.writeText(code.value.value);
		copied.value = true;
		setTimeout(() => (copied.value = false), 1400);
	} catch {
		toast.error("Could not copy. Select the code instead.");
	}
}

function stopWatching() {
	watching = false;
	clearTimeout(timer);
}

onMounted(load);
let hidden = false;
// Settings keeps General alive in the background: do not poll there.
onDeactivated(() => {
	hidden = true;
	stopWatching();
});
// Also runs right after the first mount, which has loaded already.
onActivated(() => {
	watching = true;
	if (code.value) watchForMessage();
	else if (hidden) load();
});
onBeforeUnmount(stopWatching);
</script>
