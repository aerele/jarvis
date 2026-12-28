<template>
	<div class="flex flex-col gap-7">
		<!-- ══════════════ Assistant ══════════════ -->
		<div class="flex flex-col gap-3.5">
			<div class="flex flex-wrap items-baseline gap-2">
				<h3 class="text-base font-semibold text-ink-gray-9">Assistant</h3>
				<span class="text-xs text-ink-gray-5">
					- An AI that your team can write to on WhatsApp.
				</span>
			</div>

			<div v-if="!state && !loadError" class="grid place-items-center py-7">
				<JvSpinner />
			</div>

			<div v-else-if="!state" class="flex items-center gap-2">
				<span class="text-p-sm text-ink-gray-6">Could not load the assistant.</span>
				<Button
					variant="subtle"
					label="Retry"
					iconLeft="refresh-cw"
					:loading="loading"
					@click="load"
				/>
			</div>

			<div v-else class="flex max-w-lg flex-col gap-4">
				<ToggleRow
					title="Answer messages from your team"
					help="People you list write to your business number and mention the assistant's name. For 10 minutes after they talk, no name is needed. It answers from that number, with what each person may see in Jarvis. Any change or send waits for their approval. Whoever holds the business phone can read these chats, so phone numbers, bank details and salaries are never shown there. Keep that phone locked."
					:model-value="state.enabled"
					:disabled="saving || (!state.enabled && !form.name.trim())"
					@update:model-value="(on) => (on ? save(true) : turnOff())"
				/>
				<FormControl
					v-model="form.name"
					type="text"
					label="Name"
					placeholder="Priya"
					description="In any language. People write it to call the assistant."
				/>
				<FormControl
					v-model="form.aliases"
					type="textarea"
					label="Other spellings"
					:rows="2"
					description="One per line."
				/>
				<p
					v-for="clash in state.name_clashes"
					:key="clash.with + clash.name"
					class="text-p-sm text-ink-amber-3"
					data-clash
				>
					{{ clashText(clash) }}
				</p>
				<FormControl
					v-model="form.days"
					type="number"
					label="Keep messages for (days)"
					description="Messages the assistant does not need are erased sooner. A request also stays in its Jarvis chat until someone deletes that chat."
				/>
				<div>
					<Button
						variant="solid"
						label="Save changes"
						:loading="saving"
						:disabled="!dirty"
						@click="save(state.enabled)"
					/>
				</div>
			</div>
		</div>

		<!-- ══════════════ People ══════════════ -->
		<div v-if="state" class="flex flex-col gap-3.5">
			<div class="flex items-center justify-between gap-3">
				<div class="flex flex-wrap items-baseline gap-2">
					<h3 class="text-base font-semibold text-ink-gray-9">People</h3>
					<span class="text-xs text-ink-gray-5">
						- Only their messages reach Jarvis.
					</span>
				</div>
				<Button
					variant="ghost"
					size="sm"
					icon="plus"
					label="Add a person"
					tooltip="Add a person"
					@click="openDialog(null)"
				/>
			</div>

			<div
				v-if="state.push.pending"
				class="flex items-start justify-between gap-3 rounded-lg bg-surface-amber-1 px-4 py-3"
				role="status"
			>
				<div class="min-w-0 text-p-sm text-ink-amber-3">
					The Jarvis server does not have your latest list yet. People you removed or
					turned off are already blocked here. It is tried again every 5 minutes.
					<div v-if="state.push.error" class="break-words text-xs">
						{{ state.push.error }}
					</div>
				</div>
				<Button
					class="shrink-0"
					variant="subtle"
					label="Try now"
					:loading="busy === 'push'"
					@click="retryPush"
				/>
			</div>

			<div
				v-if="!state.senders.length"
				class="flex flex-col items-center gap-3 rounded-xl border border-dashed border-outline-gray-2 bg-surface-gray-1/40 px-4 py-7 text-center"
			>
				<FeatherIcon name="users" class="size-5 text-ink-gray-4" />
				<div class="max-w-sm text-xs text-ink-gray-5">
					No one can use the assistant yet. Add a person and their WhatsApp number.
				</div>
				<Button variant="subtle" label="Add a person" @click="openDialog(null)" />
			</div>

			<template v-else>
				<p v-if="someoneWaiting" class="max-w-lg text-p-sm text-ink-gray-6">
					Each person opens Settings, General in Jarvis, gets a code and sends it from
					their phone. Only they can see it.
				</p>
				<div class="jv-scroll-overlay flex max-h-80 flex-col gap-2.5 overflow-y-auto pr-1">
					<div
						v-for="s in state.senders"
						:key="s.number"
						class="flex min-w-0 shrink-0 items-center justify-between gap-3 rounded-xl border border-outline-gray-1 bg-surface-white px-4 py-3"
						data-sender
					>
						<div class="min-w-0 flex-1">
							<div class="flex flex-wrap items-center gap-2">
								<span class="truncate text-sm font-medium text-ink-gray-9">
									{{ s.full_name || s.user }}
								</span>
								<Badge
									variant="subtle"
									size="sm"
									:label="senderBadge(s).label"
									:theme="senderBadge(s).theme"
								/>
							</div>
							<div class="mt-0.5 truncate text-xs text-ink-gray-5">
								{{ displayNumber(s.number) }}
							</div>
						</div>
						<div class="flex shrink-0 items-center gap-1">
							<Button
								variant="ghost"
								size="sm"
								:icon="s.enabled ? 'pause' : 'play'"
								:label="s.enabled ? 'Turn off' : 'Turn on'"
								:tooltip="s.enabled ? 'Turn off' : 'Turn on'"
								:loading="busy === s.number"
								@click="toggle(s)"
							/>
							<Button
								variant="ghost"
								size="sm"
								icon="user"
								label="Change person"
								tooltip="Change person"
								@click="openDialog(s)"
							/>
							<Button
								variant="ghost"
								size="sm"
								theme="red"
								icon="trash-2"
								label="Remove"
								tooltip="Remove"
								@click="removing = s"
							/>
						</div>
					</div>
				</div>
			</template>
		</div>

		<WhatsAppSenderDialog v-model="dialogOpen" :sender="editing" @saved="apply" />
		<Dialog v-model="removeOpen" :options="{ title: 'Remove this number?' }">
			<template #body-content>
				<p class="text-p-base text-ink-gray-7">
					{{ removing?.full_name || removing?.user }} can no longer use the assistant
					from {{ displayNumber(removing?.number) }}. It stops at once.
				</p>
			</template>
			<template #actions>
				<div class="flex items-center justify-end gap-2">
					<Button
						label="Cancel"
						:disabled="busy === 'remove'"
						@click="removeOpen = false"
					/>
					<Button
						variant="solid"
						theme="red"
						label="Remove"
						:loading="busy === 'remove'"
						@click="remove"
					/>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// The WhatsApp assistant: its name, and the people who may write to it. Loads on its own,
// from this site only, so it works while the Jarvis server cannot be reached.
import { computed, onMounted, reactive, ref } from "vue";
import { Badge, Button, Dialog, FeatherIcon, FormControl, toast } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import ToggleRow from "@/components/settings/ToggleRow.vue";
import WhatsAppSenderDialog from "@/components/settings/WhatsAppSenderDialog.vue";
import { clashText, displayNumber, senderBadge } from "@/components/settings/whatsappAssistant";
import {
	whatsappAssistant,
	whatsappRemoveSender,
	whatsappRetryPush,
	whatsappSaveAssistant,
	whatsappSetSenderEnabled,
} from "@/api";
import { errHtml } from "@/lib/errors";

const state = ref(null);
const loading = ref(false);
const loadError = ref(false);
const saving = ref(false);
// What runs now: a number, "push" or "remove".
const busy = ref("");
const form = reactive({ name: "", aliases: "", days: 90 });

const saved = computed(() => ({
	name: state.value.name,
	aliases: state.value.aliases,
	days: state.value.message_retention_days,
}));
const dirty = computed(
	() =>
		form.name !== saved.value.name ||
		form.aliases !== saved.value.aliases ||
		Number(form.days) !== saved.value.days
);
const someoneWaiting = computed(() =>
	state.value.senders.some((s) => s.enabled && s.can_use && !s.verified)
);

async function load() {
	loading.value = true;
	try {
		state.value = await whatsappAssistant();
		Object.assign(form, saved.value);
		loadError.value = false;
	} catch {
		loadError.value = true;
	} finally {
		loading.value = false;
	}
}

// A change to the people leaves what is typed in the form alone.
function apply(next) {
	state.value = next;
}

async function save(enabled) {
	saving.value = true;
	try {
		apply(await whatsappSaveAssistant({ enabled, ...form }));
		Object.assign(form, saved.value);
		toast.success("Assistant saved");
	} catch (e) {
		toast.error(errHtml(e, "Could not save the assistant."));
	} finally {
		saving.value = false;
	}
}

// Sends what is saved, not what is typed: a mistake in the form must never keep it on.
async function turnOff() {
	saving.value = true;
	try {
		apply(await whatsappSaveAssistant({ ...saved.value, enabled: false }));
		toast.success("Assistant turned off");
	} catch (e) {
		toast.error(errHtml(e, "Could not turn off the assistant."));
	} finally {
		saving.value = false;
	}
}

async function run(key, request, failed) {
	busy.value = key;
	try {
		apply(await request());
		return true;
	} catch (e) {
		toast.error(errHtml(e, failed));
		return false;
	} finally {
		busy.value = "";
	}
}

const toggle = (s) =>
	run(
		s.number,
		() => whatsappSetSenderEnabled(s.number, !s.enabled),
		"Could not change this number."
	);
const retryPush = () => run("push", whatsappRetryPush, "Could not send the list.");

const dialogOpen = ref(false);
const editing = ref(null);
function openDialog(sender) {
	editing.value = sender;
	dialogOpen.value = true;
}

const removing = ref(null);
const removeOpen = computed({
	get: () => removing.value !== null,
	set: (open) => {
		if (!open && busy.value !== "remove") removing.value = null;
	},
});
async function remove() {
	const { number } = removing.value;
	const done = await run(
		"remove",
		() => whatsappRemoveSender(number),
		"Could not remove this number."
	);
	if (done) removing.value = null;
}

onMounted(load);
</script>
