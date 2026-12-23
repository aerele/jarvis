import { ref } from "vue";

// Text the Agents panel hands to the composer of the open agent thread. ChatView watches
// `agentComposerFill`, puts the text in the composer and focuses it. It never sends. `n`
// makes the same text twice in a row still a new request.
export const agentComposerFill = ref(null);
let n = 0;

// A message the Agents panel sends in the open agent thread, as the person.
export const agentComposerSend = ref(null);

export function sendAgentMessage(text) {
	agentComposerSend.value = { text: String(text || ""), n: ++n };
}

export function fillAgentComposer(text) {
	agentComposerFill.value = { text: String(text || ""), n: ++n };
}
