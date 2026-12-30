<template>
	<Dialog v-model="show" :options="{ title: sender ? 'Change person' : 'Add a person' }">
		<template #body-content>
			<!-- Tall enough for the list of people, which the dialog would cut off. -->
			<div id="wa-sender-dialog" class="flex min-h-96 flex-col gap-4">
				<p v-if="sender" class="text-p-sm text-ink-gray-6">
					{{ displayNumber(sender.number) }} is linked to
					{{ sender.full_name || sender.user }}. The new person must verify the number
					again.
				</p>
				<FormControl
					v-else
					v-model="number"
					type="text"
					label="WhatsApp number"
					placeholder="+91 99999 00000"
					:description="
						otherFormHint(number) ||
						'The number they write from, with its country code.'
					"
				/>
				<div class="flex flex-col gap-1.5">
					<span id="wa-sender-user" class="text-xs text-ink-gray-5">Person</span>
					<!-- Combobox for the reason CountryPicker gives: Autocomplete's list did
					     not take clicks inside the Settings dialog. Its list opens in this
					     dialog: "[role=dialog]" is the Settings dialog behind it. -->
					<Combobox
						trigger="button"
						class="w-full"
						aria-labelledby="wa-sender-user"
						:options="options"
						:model-value="user"
						:loading="search.loading.value"
						portal-to="#wa-sender-dialog"
						placeholder="Search by name or email"
						:empty-text="failed ? 'Could not load people' : 'No one found'"
						@update:open="(open) => open && search.prime()"
						@update:query="(q) => search.onQuery(q || '')"
						@update:model-value="pick"
					/>
					<span class="text-p-xs text-ink-gray-5">
						Jarvis works with this person's permissions.
					</span>
				</div>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" :disabled="saving" @click="show = false" />
				<Button
					variant="solid"
					:label="sender ? 'Change person' : 'Add person'"
					:loading="saving"
					:disabled="!complete"
					@click="save"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Link a WhatsApp number to the Jarvis user it acts as, or an existing number to another user.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Button, Combobox, Dialog, FormControl, toast } from "frappe-ui";
import { whatsappAddSender, whatsappSearchUsers, whatsappSetSenderUser } from "@/api";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { errHtml } from "@/lib/errors";
import { displayNumber, otherFormHint } from "./whatsappAssistant";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// The row to move to another person, or null to add a number.
	sender: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const show = computed({ get: () => props.modelValue, set: (v) => emit("update:modelValue", v) });
const number = ref("");
const user = ref("");
const picked = ref(null);
const saving = ref(false);
const failed = ref(false);
const complete = computed(
	() => !!user.value && (props.sender ? user.value !== props.sender.user : !!number.value.trim())
);

const search = useLinkSearch(whatsappSearchUsers, {
	mapper: (rows) =>
		rows.map((u) => ({
			value: u.name,
			label: u.full_name || u.name,
			description: u.name,
		})),
	onSettled: ({ error }) => (failed.value = !!error),
});
// Keep the chosen person in the list, or a later search would blank the field.
const options = computed(() => {
	const found = search.options.value;
	if (!picked.value || found.some((o) => o.value === picked.value.value)) return found;
	return [picked.value, ...found];
});

function pick(value) {
	user.value = value || "";
	picked.value = options.value.find((o) => o.value === value) || null;
}

watch(
	() => props.modelValue,
	(open) => {
		if (!open) return;
		number.value = "";
		user.value = "";
		picked.value = null;
		search.reprime();
	}
);
onBeforeUnmount(search.cleanup);

async function save() {
	saving.value = true;
	try {
		const next = props.sender
			? await whatsappSetSenderUser({ number: props.sender.number, user: user.value })
			: await whatsappAddSender({ number: number.value, user: user.value });
		emit("saved", next);
		show.value = false;
	} catch (e) {
		toast.error(errHtml(e, "Could not save this person."));
	} finally {
		saving.value = false;
	}
}
</script>
