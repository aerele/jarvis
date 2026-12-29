<template>
	<Dialog v-model="show" :options="{ title: 'Connect WhatsApp' }">
		<template #body-content>
			<div class="flex flex-col gap-4">
				<p class="text-p-base text-ink-gray-7">
					Facebook opens in a new window. Have these ready:
				</p>
				<ol class="flex flex-col gap-4">
					<li v-for="(step, i) in STEPS" :key="step.title" class="flex gap-3">
						<span
							class="flex size-6 shrink-0 items-center justify-center rounded-full bg-surface-gray-2 text-xs font-medium text-ink-gray-7"
							aria-hidden="true"
						>
							{{ i + 1 }}
						</span>
						<div class="flex min-w-0 flex-col gap-1">
							<span class="text-base font-medium text-ink-gray-8">
								{{ step.title }}
							</span>
							<span class="text-p-sm text-ink-gray-6">{{ step.text }}</span>
						</div>
					</li>
				</ol>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-2">
				<Button label="Cancel" @click="show = false" />
				<Button variant="solid" label="Continue with Facebook" @click="start" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// What a person needs before the Facebook window opens: there, a missing piece ends the setup.
import { computed } from "vue";
import { Button, Dialog } from "frappe-ui";

const STEPS = [
	{
		title: "Your number in the WhatsApp Business app",
		text: "Register it there first if people should keep using it on the phone. WhatsApp Business is a separate app from WhatsApp.",
	},
	{
		title: "A Facebook login",
		text: "Use the one that manages your business. Only Facebook sees the password.",
	},
	{
		title: "The phone with that number",
		text: "Pick “A number on the WhatsApp Business app”, then confirm on the phone. You can say no to sharing old chats. Jarvis does not use them.",
	},
];

const props = defineProps({ modelValue: { type: Boolean, default: false } });
const emit = defineEmits(["update:modelValue", "start"]);
const show = computed({ get: () => props.modelValue, set: (v) => emit("update:modelValue", v) });

// Emitted inside the click: a browser blocks a window that opens any later.
function start() {
	emit("start");
	show.value = false;
}
</script>
