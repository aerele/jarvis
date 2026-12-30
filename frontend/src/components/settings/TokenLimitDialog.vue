<template>
	<Dialog
		v-model="show"
		:options="{ title }"
		:disable-outside-click-to-close="saving"
		@after-leave="$emit('after-leave')"
	>
		<template #body-content>
			<div class="flex flex-col gap-4" data-dialog-level="3">
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-ink-gray-6">Quick presets</span>
					<div
						class="flex flex-wrap items-center gap-1.5"
						role="group"
						aria-label="Quick cap presets"
					>
						<Button
							v-for="preset in presets"
							:key="preset.value"
							:label="preset.label"
							size="sm"
							:variant="
								Number(limitDraft || 0) === preset.value ? 'subtle' : 'outline'
							"
							:disabled="saving"
							@click="limitDraft = preset.value"
						/>
					</div>
				</div>
				<FormControl
					type="number"
					label="Limit (tokens)"
					v-model.number="limitDraft"
					:disabled="saving"
					placeholder="0 = unlimited"
				/>
				<FormControl
					v-if="!model"
					type="select"
					label="Window"
					:options="LIMIT_PERIOD_OPTIONS"
					v-model="periodDraft"
					:disabled="saving"
				/>
				<p class="text-p-sm text-ink-gray-5">{{ hint }}</p>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" :disabled="saving" @click="show = false" />
				<Button variant="solid" label="Save" :loading="saving" @click="save" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// One editor for both caps in User usage: the per-user cap (limit + window)
// and a per-model monthly cap (limit only, when `model` is set). Same shape
// as the other settings dialogs: fields in the body, Cancel / Save below.
import { computed, ref, watch } from "vue";
import { Button, Dialog, FormControl, toast } from "frappe-ui";
import { LIMIT_PERIOD_OPTIONS } from "@/lib/tokens.js";
import { modelDisplayLabel } from "@/utils/usageModel";
import * as api from "@/api";
import { errHtml } from "@/lib/errors";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	user: { type: String, required: true },
	userLabel: { type: String, default: "" },
	model: { type: String, default: "" },
	limit: { type: Number, default: 0 },
	period: { type: String, default: "All time" },
});
const emit = defineEmits(["update:modelValue", "saved", "after-leave"]);

const show = computed({
	get: () => props.modelValue,
	set: (v) => emit("update:modelValue", v),
});
const limitDraft = ref(props.limit);
const periodDraft = ref(props.period);
const saving = ref(false);
const presets = [
	{ label: "Unlimited", value: 0 },
	{ label: "100K", value: 100_000 },
	{ label: "500K", value: 500_000 },
	{ label: "1M", value: 1_000_000 },
	{ label: "5M", value: 5_000_000 },
];
watch(
	() => [props.modelValue, props.user, props.model, props.limit, props.period],
	([open]) => {
		if (!open) return;
		limitDraft.value = props.limit;
		periodDraft.value = props.period;
	},
	{ immediate: true }
);

const title = computed(() =>
	props.model
		? `Monthly limit · ${modelDisplayLabel(props.model)}`
		: `Token limit · ${props.userLabel || props.user}`
);
const hint = computed(() =>
	props.model
		? "0 = unlimited. Counts this month, resets on the 1st."
		: "0 = unlimited. Changing the window restarts it now."
);

// The server answers a refusal with a code, not a sentence.
const LIMIT_REFUSALS = {
	unknown_user: "This user was not found. Choose an existing user, then save again.",
	invalid_period: "That limit period is not accepted. Choose another period, then save again.",
	invalid_model:
		"That model is not available for usage limits. Choose another model, then save again.",
};

async function save() {
	const val = Math.max(0, Math.round(Number(limitDraft.value) || 0));
	saving.value = true;
	try {
		const res = props.model
			? await api.adminSetUserModelLimit(props.user, props.model, val)
			: await api.adminSetUserLimit(props.user, val, periodDraft.value);
		if (res && res.ok === false) {
			toast.error(LIMIT_REFUSALS[res.reason] || "The usage limit was not saved.");
			return;
		}
		const d = (res && res.data) || {};
		emit("saved", {
			model: props.model,
			monthly_token_limit: d.monthly_token_limit != null ? d.monthly_token_limit : val,
			limit_period: d.limit_period || periodDraft.value,
		});
		toast.success("Limit updated");
		show.value = false;
	} catch (e) {
		toast.error(errHtml(e, "The usage limit was not saved."));
	} finally {
		saving.value = false;
	}
}
</script>
