<template>
	<Dialog v-model="show" :options="{ title: 'New WhatsApp template', size: 'xl' }">
		<template #body-content>
			<div class="jv-scroll-overlay flex max-h-[60vh] flex-col gap-4 overflow-y-auto pr-2">
				<FormControl
					type="select"
					label="Start from"
					:options="presetOptions"
					:model-value="presetName"
					@update:model-value="usePreset"
				/>
				<FormControl
					v-model="form.name"
					type="text"
					label="Name"
					placeholder="invoice_ready"
					description="Lowercase letters, numbers and underscores."
				/>
				<div class="grid grid-cols-2 gap-3">
					<FormControl
						v-model="form.language"
						type="text"
						label="Language"
						placeholder="en"
					/>
					<FormControl
						v-model="form.category"
						type="select"
						label="Category"
						:options="CATEGORIES"
					/>
				</div>
				<FormControl
					v-model="form.header_type"
					type="select"
					label="Header"
					:options="HEADERS"
				/>
				<FormControl
					v-if="form.header_type === 'TEXT'"
					v-model="form.header_text"
					type="text"
					label="Header text"
				/>
				<FormControl
					v-model="form.body"
					type="textarea"
					label="Message"
					:rows="4"
					description="Use {{1}}, {{2}} … (no spaces inside) for the parts that change, such as a name or an amount."
				/>
				<FormControl
					v-for="(_, i) in form.body_examples"
					:key="i"
					v-model="form.body_examples[i]"
					type="text"
					:label="`Example for {{${i + 1}}}`"
				/>
				<FormControl v-model="form.footer" type="text" label="Footer (optional)" />
				<p class="text-p-sm text-ink-gray-5">
					Meta reviews every template, usually within minutes. Utility is for documents
					the customer expects, such as invoices, orders and receipts. Marketing costs
					more per message.
				</p>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" :disabled="saving" @click="show = false" />
				<Button variant="solid" label="Submit to Meta" :loading="saving" @click="submit" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Write a template, or start from a preset, and submit it to Meta for review.
// Admin checks it against Meta's rules first and says what to fix.
import { computed, reactive, ref, watch } from "vue";
import { Button, Dialog, FormControl, toast } from "frappe-ui";
import { whatsappCreateTemplate } from "@/api";
import { errHtml } from "@/lib/errors";
import { slotCount } from "./whatsappTemplates";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	presets: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:modelValue", "created"]);

const CATEGORIES = [
	{ label: "Utility", value: "UTILITY" },
	{ label: "Marketing", value: "MARKETING" },
];
const HEADERS = [
	{ label: "None", value: "NONE" },
	{ label: "Text", value: "TEXT" },
	{ label: "Document (PDF)", value: "DOCUMENT" },
];
const BLANK = {
	name: "",
	language: "en",
	category: "UTILITY",
	header_type: "NONE",
	header_text: "",
	body: "",
	body_examples: [],
	footer: "",
};

const show = computed({ get: () => props.modelValue, set: (v) => emit("update:modelValue", v) });
const form = reactive({ ...BLANK });
const presetName = ref("");
const saving = ref(false);
const presetOptions = computed(() => [
	{ label: "Blank template", value: "" },
	...props.presets.map((p) => ({ label: p.label, value: p.name })),
]);

// One example box per {{n}} in the message, keeping what was already typed.
watch(
	() => slotCount(form.body),
	(n) => {
		form.body_examples = Array.from({ length: n }, (_, i) => form.body_examples[i] || "");
	}
);

function usePreset(name) {
	presetName.value = name;
	const preset = props.presets.find((p) => p.name === name);
	Object.assign(form, {
		...BLANK,
		...(preset || {}),
		body_examples: [...((preset || {}).body_examples || [])],
	});
}

async function submit() {
	saving.value = true;
	try {
		// Header text left over from switching away from Text is not sent.
		const header_text = form.header_type === "TEXT" ? form.header_text : "";
		const result = await whatsappCreateTemplate({
			...form,
			header_text,
			body_examples: [...form.body_examples],
		});
		toast.success("Sent to Meta for review");
		emit("created", result.templates);
		show.value = false;
		usePreset("");
	} catch (e) {
		toast.error(errHtml(e, "Could not submit the template."));
	} finally {
		saving.value = false;
	}
}
</script>
