// A connected app was turned on for an agent (the Connect card in that agent's chat). The
// card announces the agent's new row; the Agents frame puts it in its roster and the panel
// reads the person's connected apps again, so both follow without a reload.
export const AGENT_APPS_EVENT = "jarvis:agent-apps";

export function announceAgentApps(agent) {
	if (agent) window.dispatchEvent(new CustomEvent(AGENT_APPS_EVENT, { detail: { agent } }));
}
