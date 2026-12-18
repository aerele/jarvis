<template>
	<div v-if="goal" data-goal-pill class="mx-auto flex w-full max-w-[840px] items-center pb-2">
		<Badge
			data-goal-badge
			class="cursor-pointer"
			role="button"
			tabindex="0"
			variant="subtle"
			:theme="STATUS[goal.status].theme"
			:label="STATUS[goal.status].label"
			@click="open = true"
			@keydown.enter="open = true"
		/>
		<Dialog v-model="open" :options="{ title: 'Goal', size: 'md' }">
			<template #body-content>
				<p
					data-goal-text
					class="whitespace-pre-line break-words text-p-base text-ink-gray-8"
				>
					{{ goal.text }}
				</p>
				<p
					v-if="STATUS[goal.status].line"
					data-goal-line
					class="mt-2 text-p-sm text-ink-gray-6"
				>
					{{ STATUS[goal.status].line }}
				</p>
			</template>
			<template v-if="canEnd" #actions>
				<Button
					data-goal-end
					variant="subtle"
					:label="goal.status === 'complete' ? 'Clear' : 'End goal'"
					:loading="ending"
					:disabled="ending"
					@click="end"
				/>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// The goal of a user agent chat, as one small pill above the composer (only when the chat
// has a goal). Click it for the goal text and, for the chat's owner, End goal. The agent does
// not continue by itself and a paused or stuck goal cannot be resumed, so the only way on is
// End goal, then ask again. Read once when the chat opens and again when a turn ends; a failed
// read hides the pill and says nothing.
import { ref, watch } from "vue";
import { Badge, Button, Dialog, toast } from "frappe-ui";
import { endChatGoal, getChatGoal } from "@/api/userAgents";

const STATUS = {
	active: {
		label: "Goal: in progress",
		theme: "blue",
		line: "Send a message and it continues.",
	},
	paused: {
		label: "Goal: paused",
		theme: "orange",
		line: "It is paused. End it, then ask again.",
	},
	blocked: {
		label: "Goal: stuck",
		theme: "red",
		line: "It is stuck. End it, then ask again.",
	},
	complete: { label: "Goal: done", theme: "green", line: "" },
};

const props = defineProps({
	conversation: { type: String, default: "" },
	// the chat's owner may end the goal; a person it is shared with only reads it
	canEnd: { type: Boolean, default: false },
	// true while a turn runs: a turn that ends reads the goal again
	busy: { type: Boolean, default: false },
});

const goal = ref(null);
const open = ref(false);
const ending = ref(false);
let seq = 0;

// Fire and forget: never awaited by the chat, and only the newest read may answer.
// "Could not read" (`unknown`, or a read that threw: a 429, a 502, a timeout) is not "no
// goal": the pill keeps what it showed for this chat, and the read is tried once more after
// the site's own "could not read" answer has expired (it keeps one 8 s per chat).
let shownFor = null;
const RETRY_MS = 10000;
function read(again = true) {
	const mine = ++seq;
	const id = props.conversation;
	if (!id) {
		goal.value = null;
		shownFor = null;
		return;
	}
	if (shownFor !== id) goal.value = null;
	shownFor = id;
	getChatGoal(id)
		.then((res) => {
			if (mine !== seq) return;
			if (res?.unknown) {
				unknown(mine, again);
				return;
			}
			const g = res?.goal;
			goal.value =
				g && STATUS[g.status] && g.text ? { text: g.text, status: g.status } : null;
		})
		.catch(() => {
			if (mine === seq) unknown(mine, again);
		});
}

function unknown(mine, again) {
	if (again) setTimeout(() => mine === seq && read(false), RETRY_MS);
}

async function end() {
	if (ending.value) return;
	ending.value = true;
	try {
		const res = await endChatGoal(props.conversation);
		if (res?.ok) {
			seq++;
			goal.value = null;
			open.value = false;
			toast.success("Goal ended.");
		} else {
			toast.error(res?.reason || "Could not end the goal. Try again.");
		}
	} catch {
		toast.error("Could not end the goal. Try again.");
	} finally {
		ending.value = false;
	}
}

watch(
	() => props.conversation,
	() => {
		goal.value = null;
		open.value = false;
		read();
	},
	{ immediate: true }
);
watch(
	() => props.busy,
	(now, was) => {
		if (was && !now) read();
	}
);
</script>
