<template>
	<Dialog v-model="show" :options="{ title: `Send test: ${template?.name || ''}` }">
		<template #body-content>
			<div class="jv-scroll-overlay flex max-h-[60vh] flex-col gap-4 overflow-y-auto pr-2">
				<p
					class="whitespace-pre-wrap rounded-lg bg-surface-gray-2 p-3 font-sans text-p-sm text-ink-gray-8"
				>
					{{ body }}
				</p>
				<FormControl
					v-model="to"
					type="text"
					label="Send to"
					placeholder="+91 99999 00000"
					description="A WhatsApp number with its country code."
				/>
				<FormControl
					v-for="(_, i) in values"
					:key="i"
					v-model="values[i]"
					type="text"
					:label="`Value for {{${i + 1}}}`"
				/>
				<p v-if="hasDocument" class="text-p-sm text-ink-gray-5">
					A one-page sample PDF is attached.
				</p>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" :disabled="sending" @click="show = false" />
				<Button
					variant="solid"
					label="Send test"
					:loading="sending"
					:disabled="!complete"
					@click="sendTest"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Send an approved template to one number to see how it looks. WhatsApp charges for it
// like any template message.
import { computed, ref, watch } from "vue";
import { Button, Dialog, FormControl, toast } from "frappe-ui";
import { whatsappSendTest } from "@/api";
import { errHtml } from "@/lib/errors";
import { bodyText, slotCount } from "./whatsappTemplates";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	template: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "sent"]);

const show = computed({ get: () => props.modelValue, set: (v) => emit("update:modelValue", v) });
const body = computed(() => (props.template ? bodyText(props.template) : ""));
const hasDocument = computed(() =>
	(props.template?.components || []).some((c) => c.type === "HEADER" && c.format === "DOCUMENT")
);
const to = ref("");
const values = ref([]);
const sending = ref(false);
// Like the mapping dialog: Send stays off until the number and every value are in.
const complete = computed(() => !!to.value.trim() && values.value.every((v) => v.trim()));

watch(
	() => props.template,
	() => {
		values.value = Array.from({ length: slotCount(body.value) }, () => "");
	},
	{ immediate: true }
);

async function sendTest() {
	sending.value = true;
	try {
		const { template } = props;
		await whatsappSendTest({
			template: template.name,
			language: template.language,
			params: values.value,
			to: to.value,
		});
		toast.success("Test message sent");
		emit("sent");
		show.value = false;
	} catch (e) {
		toast.error(errHtml(e, "Could not send the test message."));
	} finally {
		sending.value = false;
	}
}
</script>
