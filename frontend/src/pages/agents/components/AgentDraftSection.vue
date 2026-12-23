<template>
	<div v-if="agent.draft && agent.is_owner" data-section="draft" class="px-5">
		<div class="flex flex-col rounded-xl border px-4 pb-1 pt-3">
			<div class="flex items-center gap-2">
				<Badge data-draft-badge variant="subtle" theme="gray" label="Draft" />
				<span class="text-p-sm text-ink-gray-7">Only you can see it</span>
			</div>
			<h3 class="pt-2 text-base font-semibold text-ink-gray-9">Get it ready</h3>
			<ol data-checklist class="divide-y divide-outline-gray-1">
				<li
					v-for="s in rows"
					:key="s.key"
					:data-step="s.key"
					:data-state="s.state"
					class="flex items-center gap-2.5 py-2.5"
				>
					<span
						v-if="s.state === 'done'"
						data-step-done
						class="flex size-5 shrink-0 items-center justify-center rounded-full bg-surface-green-2 text-ink-green-3"
					>
						<FeatherIcon name="check" class="size-3" />
					</span>
					<span
						v-else
						class="flex size-5 shrink-0 items-center justify-center rounded-full border-[1.5px] border-outline-gray-5 text-xs font-semibold text-ink-gray-9"
						>{{ s.n }}</span
					>
					<div class="min-w-0 flex-1">
						<div
							class="text-base text-ink-gray-9"
							:class="{ 'font-semibold': s.state === 'now' }"
						>
							{{ s.title }}
						</div>
						<div v-if="s.sub" class="text-p-sm text-ink-gray-7">{{ s.sub }}</div>
					</div>
					<Button
						v-if="s.key === 'live'"
						data-go-live
						label="Go live"
						variant="solid"
						@click="confirmOpen = true"
					/>
				</li>
			</ol>
		</div>
		<AgentConfirmDialog
			v-model="confirmOpen"
			:title="`Take ${agent.agent_name} live?`"
			:message="goLiveMessage(agent)"
			confirm-label="Go live"
			theme="gray"
			:loading="going"
			@confirm="live"
		/>
	</div>
</template>

<script setup>
// A draft agent in its side panel: ONE card, "Get it ready", with the way to go live as a
// checklist: Try 3 questions (optional), Go live. The questions are asked and marked in the chat
// itself (AgentTryChips, AgentAnswerVerdict); this card only counts them.
import { computed, ref } from "vue";
import { Badge, Button, FeatherIcon, toast } from "frappe-ui";
import { goLive } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import { goLiveMessage, steps } from "@/lib/agentTry";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["updated"]);

const rows = computed(() => steps(props.agent));

const confirmOpen = ref(false);
const going = ref(false);
async function live() {
	going.value = true;
	try {
		emit("updated", await goLive(props.agent.name));
		confirmOpen.value = false;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		going.value = false;
	}
}
</script>
