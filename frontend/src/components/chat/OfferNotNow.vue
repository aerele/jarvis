<template>
	<div v-if="shown" data-offer-not-now class="mt-2 flex items-center">
		<Button
			data-offer-not-now-button
			variant="subtle"
			size="sm"
			label="Not now"
			:loading="busy"
			:disabled="busy"
			@click="decline"
		/>
	</div>
</template>

<script setup>
// BASE-14: one small "Not now" under the agent's reply when that reply made an offer (Telegram,
// the computer, sharing, a stack). The server marks the reply (`offer`, jarvis.agents.suggestions);
// the text is never read here. A tap tells the server, which keeps that offer quiet for this person,
// and the button goes away. A failed call keeps the button and says so.
import { computed, ref } from "vue";
import { Button, toast } from "frappe-ui";
import { offerNotNow } from "@/api/userAgents";

const props = defineProps({
	// the agent's row name (Jarvis User Agent), as the thread carries it
	agent: { type: String, default: "" },
	// the reply's `offer` marker: {feature, routine?}
	offer: { type: Object, default: null },
});

const done = ref(false);
const busy = ref(false);
const shown = computed(() => !done.value && !!props.agent && !!props.offer?.feature);

async function decline() {
	if (busy.value) return;
	busy.value = true;
	try {
		const res = await offerNotNow(props.agent, props.offer.feature, props.offer.routine);
		if (res?.ok === false) throw new Error("refused");
		done.value = true;
	} catch {
		toast.error("Could not save that. Try again.");
	} finally {
		busy.value = false;
	}
}
</script>
