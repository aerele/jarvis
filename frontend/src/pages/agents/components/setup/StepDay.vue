<template>
	<div class="flex flex-col gap-4" data-step="day">
		<div class="flex flex-col gap-2">
			<FormControl
				type="textarea"
				label="Tell Jarvis about a normal day. Type or speak."
				:rows="4"
				placeholder="Describe what you do in a normal day or week."
				:modelValue="text"
				@update:modelValue="(v) => (text = v)"
			/>
			<div class="flex items-center gap-2">
				<VoiceRecorder compact @transcript="onVoice" />
				<span class="flex-1" />
				<span
					v-if="updating"
					class="inline-flex items-center gap-1.5 text-p-sm text-ink-gray-7"
					data-updating
				>
					<LoadingIndicator class="size-3.5" /> Updating...
				</span>
			</div>
		</div>

		<div class="flex flex-col gap-2">
			<div class="flex items-center justify-between">
				<span class="text-base font-medium text-ink-gray-9">Parts of your work</span>
				<span class="text-p-sm text-ink-gray-7">Tick what your agent helps with</span>
			</div>
			<p v-if="(busy || updating) && !parts.length" class="text-p-base text-ink-gray-7">
				Looking for your work.
			</p>
			<p v-else-if="!parts.length" class="text-p-base text-ink-gray-7">
				Jarvis found no work yet. Tell it about your day above.
			</p>
			<div
				v-else
				class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
				data-parts
			>
				<div
					v-for="p in parts"
					:key="p.work_part"
					class="flex items-center gap-3 px-4 py-3"
					:data-part="p.doctype"
				>
					<FormControl
						type="checkbox"
						:aria-label="p.title"
						:modelValue="!!included[p.work_part]"
						@update:modelValue="(v) => (included[p.work_part] = !!v)"
					/>
					<div class="min-w-0 flex-1">
						<div class="text-base text-ink-gray-9">{{ p.title }}</div>
						<div v-if="!made(p)" class="text-p-sm text-ink-gray-7">
							No records in 90 days
						</div>
					</div>
					<Badge
						v-if="p.source === 'words'"
						theme="blue"
						label="From your words"
						data-from-words
					/>
					<Badge
						v-if="made(p) > 0"
						theme="gray"
						:label="`${made(p)} in 90 days`"
						data-from-activity
					/>
					<Badge v-if="p.is_custom" theme="gray" label="Custom" />
					<Badge v-if="chatOnly(p)" theme="orange" label="Chat only for now" />
				</div>
			</div>
		</div>
	</div>
</template>

<script setup>
// Step 2, Your day: a few words about a normal day (typed or spoken), then the DocTypes Jarvis
// found, ticked or not. The dialog updates the list on its own once she stops typing. The dialog's Next saves the ticks through `save()`.
import { computed, reactive, ref, watch } from "vue";
import { Badge, FormControl, LoadingIndicator } from "frappe-ui";
import VoiceRecorder from "@/components/VoiceRecorder.vue";

const props = defineProps({
	setup: { type: Object, required: true },
	busy: Boolean,
	updating: Boolean,
});
const emit = defineEmits(["save", "typed"]);

const text = ref(props.setup.day_text || "");
watch(text, (v) => emit("typed", v), { immediate: true });
const parts = computed(() => props.setup.parts || []);
const included = reactive({});
watch(parts, (rows) => rows.forEach((p) => (included[p.work_part] = p.included)), {
	immediate: true,
});

const made = (p) => Number((p.evidence && p.evidence.made) || 0);
const chatOnly = (p) => {
	if (p.chat_only) return true;
	const ts = p.transitions || [];
	return ts.length > 0 && ts.every((t) => t.readiness !== "ready");
};

function onVoice(t) {
	text.value = [text.value.trim(), t].filter(Boolean).join(" ");
}

function save() {
	emit(
		"save",
		parts.value.map((p) => ({ work_part: p.work_part, included: !!included[p.work_part] }))
	);
}
// the typed day, so the dialog can keep it when it closes
const dayText = () => text.value;
// her ticks not yet on the server, so a list update keeps them
const ticks = () =>
	parts.value
		.filter((p) => !!included[p.work_part] !== !!p.included)
		.map((p) => ({ work_part: p.work_part, included: !!included[p.work_part] }));
defineExpose({ save, dayText, ticks });
</script>
