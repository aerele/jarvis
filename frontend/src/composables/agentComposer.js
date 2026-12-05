import { ref } from "vue";

// Text the Agents panel hands to the composer of the open agent thread. ChatView watches
// `agentComposerFill`, puts the text in the composer and focuses it. It never sends. `n`
// makes the same text twice in a row still a new request.
export const agentComposerFill = ref(null);
let n = 0;

export function fillAgentComposer(text) {
	agentComposerFill.value = { text: String(text || ""), n: ++n };
}
