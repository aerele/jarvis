<template>
	<Dialog v-model="show" :options="{ title: `Values for ${template?.name || ''}` }">
		<template #body-content>
			<div class="jv-scroll-overlay flex max-h-[60vh] flex-col gap-4 overflow-y-auto pr-2">
				<p class="text-p-sm text-ink-gray-6">
					Choose what fills each value. "Send on WhatsApp" on a document then fills them
					by itself.
				</p>
				<p
					class="whitespace-pre-wrap rounded-lg bg-surface-gray-2 p-3 font-sans text-p-sm text-ink-gray-8"
				>
					{{ body }}
				</p>
				<FormControl
					v-model="useFor"
					type="select"
					label="Use it for"
					:options="PURPOSES"
				/>
				<FormControl
					v-for="(_, i) in fills"
					:key="i"
					v-model="fills[i]"
					type="select"
					:label="`Value for {{${i + 1}}}`"
					:options="factOptions"
					:description="examples[i] ? `Example: ${examples[i]}` : ''"
				/>
				<p v-if="!fills.length" class="text-p-sm text-ink-gray-5">
					This template has no values to fill.
				</p>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" :disabled="saving" @click="show = false" />
				<Button
					variant="solid"
					label="Save"
					:loading="saving"
					:disabled="!complete"
					@click="save"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Map each {{n}} of a template to a document fact once. Jarvis guesses the mapping when the
// template syncs; this is where a wrong guess is corrected.
import { computed, ref, watch } from "vue";
import { Button, Dialog, FormControl, toast } from "frappe-ui";
import { whatsappSetTemplateMapping } from "@/api";
import { errHtml } from "@/lib/errors";
import { PURPOSES, bodyText, slotCount } from "./whatsappTemplates";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	template: { type: Object, default: null },
	facts: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const show = computed({ get: () => props.modelValue, set: (v) => emit("update:modelValue", v) });
const body = computed(() => (props.template ? bodyText(props.template) : ""));
// Meta keeps the example values a template was approved with.
const examples = computed(() => {
	const component = (props.template?.components || []).find((c) => c.type === "BODY") || {};
	return component.example?.body_text?.[0] || [];
});
const useFor = ref("");
const fills = ref([]);
// Only what a document of this kind has: a quotation has no due date.
const known = computed(() => props.facts.filter((f) => f.purposes.includes(useFor.value)));
const factOptions = computed(() => [{ label: "Choose…", value: "" }, ...known.value]);
const saving = ref(false);
const complete = computed(() => fills.value.every(Boolean));

watch(
	() => props.template,
	(t) => {
		const slots = slotCount(body.value);
		const stored = t?.fills || [];
		fills.value =
			stored.length === slots ? [...stored] : Array.from({ length: slots }, () => "");
		useFor.value = t?.use_for || "";
	},
	{ immediate: true }
);

// A value the new kind of document does not have must be chosen again.
watch(useFor, () => {
	const values = known.value.map((f) => f.value);
	fills.value = fills.value.map((v) => (values.includes(v) ? v : ""));
});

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
		toast.error(errHtml(e, "Could not save the values."));
	} finally {
		saving.value = false;
	}
}
</script>
