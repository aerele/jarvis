<template>
	<Dialog v-model="show" :options="{ title: `Values for ${template?.name || ''}` }">
		<template #body-content>
			<div class="flex flex-col gap-4">
				<p class="text-p-sm text-ink-gray-6">
					Choose what fills each value. "Send on WhatsApp" on an invoice then fills them by itself.
				</p>
				<pre class="whitespace-pre-wrap rounded bg-surface-gray-2 p-3 text-p-sm text-ink-gray-8">{{ body }}</pre>
				<FormControl v-model="useFor" type="select" label="Offer it first for" :options="PURPOSES" />
				<FormControl
					v-for="(_, i) in fills"
					:key="i"
					v-model="fills[i]"
					type="select"
					:label="`Value for {{${i + 1}}}`"
					:options="factOptions"
					:description="examples[i] ? `Example: ${examples[i]}` : ''"
				/>
				<p v-if="!fills.length" class="text-p-sm text-ink-gray-5">This template has no values to fill.</p>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" :disabled="saving" @click="show = false" />
				<Button variant="solid" label="Save" :loading="saving" :disabled="!complete" @click="save" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Map each {{n}} of a template to an invoice fact once. Jarvis guesses the mapping when the
// template syncs; this is where a wrong guess is corrected.
import { computed, ref, watch } from "vue";
import { Button, Dialog, FormControl, toast } from "frappe-ui";
import { whatsappSetTemplateMapping } from "@/api";
import { errMessage } from "@/lib/errors";
import { bodyText, slotCount } from "./whatsappTemplates";

const PURPOSES = [
	{ label: "Any invoice", value: "" },
	{ label: "Unpaid invoices", value: "Invoice" },
	{ label: "Past due invoices", value: "Reminder" },
	{ label: "Paid invoices", value: "Receipt" },
];

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	template: { type: Object, default: null },
	facts: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const show = computed({ get: () => props.modelValue, set: (v) => emit("update:modelValue", v) });
const body = computed(() => (props.template ? bodyText(props.template) : ""));
const factOptions = computed(() => [{ label: "Choose…", value: "" }, ...props.facts]);
// Meta keeps the example values a template was approved with.
const examples = computed(() => {
	const component = (props.template?.components || []).find((c) => c.type === "BODY") || {};
	return component.example?.body_text?.[0] || [];
});
const useFor = ref("");
const fills = ref([]);
const saving = ref(false);
const complete = computed(() => fills.value.every(Boolean));

watch(
	() => props.template,
	(t) => {
		const slots = slotCount(body.value);
		const stored = t?.fills || [];
		fills.value = stored.length === slots ? [...stored] : Array.from({ length: slots }, () => "");
		useFor.value = t?.use_for || "";
	},
	{ immediate: true }
);

async function save() {
	saving.value = true;
	try {
		const { templates } = await whatsappSetTemplateMapping({
			templateKey: props.template.key,
			useFor: useFor.value,
			fills: fills.value,
		});
		toast.success("Values saved");
		emit("saved", templates);
		show.value = false;
	} catch (e) {
		toast.error(errMessage(e, "Could not save the values."));
	} finally {
		saving.value = false;
	}
}
</script>
