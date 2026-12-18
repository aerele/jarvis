// The agents a person can open, and the limits on creating one. Shared by the Agents
// frame (strip + panel around a thread) and /agents (which opens a thread).
import { computed, ref, watch } from "vue";
import { getAgentLimits, listAgents } from "@/api/agentsFramework";
import { publishAgents } from "@/lib/agentUnread";

export { useAgentRefresh } from "@/lib/agentRefresh";

// The last agent deleted in this tab, shared by every roster in it (Settings, the panel, the strip):
// each one drops the agent at once, whichever screen did the delete.
const lastDeleted = ref({ name: "", n: 0 });

export function useAgentRoster() {
	const agents = ref([]);
	// Deleted here or elsewhere in this tab, while a list read that started before the delete may
	// still be on its way with the agent in it. Cleared by the first read that started after.
	const gone = new Set();
	let epoch = 0;
	const alive = (rows) => (gone.size ? rows.filter((a) => !gone.has(a.name)) : rows);
	const settle = (rows, startedAt) => {
		if (startedAt === epoch) gone.clear();
		return alive(rows);
	};
	watch(lastDeleted, ({ name }) => drop(name));
	function drop(name) {
		epoch++;
		gone.add(name);
		agents.value = agents.value.filter((a) => a.name !== name);
		publishAgents(agents.value);
	}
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
		const startedAt = epoch;
		const [list, lim] = await Promise.all([listAgents(), getAgentLimits().catch(() => null)]);
		agents.value = settle(list || [], startedAt);
		if (lim) limits.value = lim;
		loaded.value = true;
		publishAgents(agents.value);
	}

	// A quiet re-read of the agents only (the unread marks): a failure keeps what is on screen.
	async function refresh() {
		const startedAt = epoch;
		try {
			agents.value = settle((await listAgents()) || [], startedAt);
			publishAgents(agents.value);
		} catch {
			// the next tick asks again
		}
	}

	function upsert(agent) {
		if (gone.has(agent.name)) return;
		const i = agents.value.findIndex((a) => a.name === agent.name);
		if (i >= 0) agents.value.splice(i, 1, agent);
		else agents.value.push(agent);
		publishAgents(agents.value);
	}

	// The limits are read again after a delete; the old ones stay if that fails.
	async function remove(name) {
		drop(name);
		lastDeleted.value = { name, n: lastDeleted.value.n + 1 };
		try {
			limits.value = (await getAgentLimits()) || limits.value;
		} catch {
			// the old limits stay until the next load
		}
	}

	return { agents, limits, loaded, limitReason, load, refresh, upsert, remove };
}
