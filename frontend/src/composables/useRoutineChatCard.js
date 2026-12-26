// The routine run's approval card in the agent's task chat (a chat with conversation.routine_task = 1).
// A normal chat never asks. The card is read when the chat opens and again on run end and
// action:settled; an answer that comes back after the person left the chat is dropped.
import { computed, ref } from "vue";
import { getApprovalCard } from "@/api/approvals";

// A pay or sign-in card is answered at once, so it stays even while the routine card waits.
const OWN_ANSWER = /computer_act$/;

export function useRoutineChatCard(currentId, working) {
	const taskId = ref("");
	const card = ref(null);

	const shown = computed(
		() => !!card.value && !!taskId.value && taskId.value === currentId.value
	);

	async function refresh() {
		const id = taskId.value;
		if (!id) return;
		try {
			const res = await getApprovalCard({ conversation: id });
			if (taskId.value === id && currentId.value === id) card.value = res?.data || null;
		} catch {
			// the next run end or settle reads it again
		}
	}

	// Called on every chat load: only a routine_task chat asks.
	function setTask(id, on) {
		const next = on && id ? id : "";
		if (next === taskId.value) return next ? refresh() : undefined;
		taskId.value = next;
		card.value = null;
		if (next) return refresh();
	}

	// Single pending cards of a task chat are not answerable alone while its card waits, is being
	// made, or the agent still works.
	function hides(pa) {
		if (!taskId.value || taskId.value !== currentId.value) return false;
		if (OWN_ANSWER.test(String(pa?.tool || ""))) return false;
		return !!(card.value?.open || card.value?.busy || working?.value);
	}

	return { card, shown, refresh, setTask, hides };
}
