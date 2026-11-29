// The agents a person can open, and the limits on creating one. Shared by the Agents
// frame (strip + panel around a thread) and /agents (which opens a thread).
import { computed, onBeforeUnmount, ref } from "vue";
import { getAgentLimits, listAgents } from "@/api/agentsFramework";
import { publishAgents } from "@/lib/agentUnread";

export function useAgentRoster() {
	const agents = ref([]);
	// A failed limits call must not hide the page: treat it as allowed, the server refuses.
	const limits = ref({ feature_enabled: true, can_create: true, owned: 0, max_per_owner: 0 });
	const loaded = ref(false);
	const limitReason = computed(() =>
		limits.value.max_per_owner
			? `You have ${limits.value.owned} of ${limits.value.max_per_owner} agents. Delete one to add another.`
			: "You cannot add another agent."
	);

	// Throws when the agents list fails; the caller shows it.
	async function load() {
		const [list, lim] = await Promise.all([listAgents(), getAgentLimits().catch(() => null)]);
		agents.value = list || [];
		if (lim) limits.value = lim;
		loaded.value = true;
		publishAgents(agents.value);
	}

	// A quiet re-read of the agents only (the unread marks): a failure keeps what is on screen.
	async function refresh() {
		try {
			agents.value = (await listAgents()) || [];
			publishAgents(agents.value);
		} catch {
			// the next tick asks again
		}
	}

	function upsert(agent) {
		const i = agents.value.findIndex((a) => a.name === agent.name);
		if (i >= 0) agents.value.splice(i, 1, agent);
		else agents.value.push(agent);
		publishAgents(agents.value);
	}

	// The limits are read again after a delete; the old ones stay if that fails.
	async function remove(name) {
		agents.value = agents.value.filter((a) => a.name !== name);
		try {
			limits.value = (await getAgentLimits()) || limits.value;
		} catch {
			// the old limits stay until the next load
		}
	}

	return { agents, limits, loaded, limitReason, load, refresh, upsert, remove };
}

// The unread marks stay fresh while the Agents screen is open: a quiet re-read every 60 s and
// whenever the page comes back into view. Call it from setup; it stops with the component.
export function useAgentRefresh(refresh, { intervalMs = 60000 } = {}) {
	const tick = () => !document.hidden && refresh();
	const timer = setInterval(tick, intervalMs);
	document.addEventListener("visibilitychange", tick);
	window.addEventListener("focus", tick);
	onBeforeUnmount(() => {
		clearInterval(timer);
		document.removeEventListener("visibilitychange", tick);
		window.removeEventListener("focus", tick);
	});
}
