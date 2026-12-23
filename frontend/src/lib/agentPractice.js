// The line after "add to": what is left to do with the new routines. Each one is tried on its own
// row of the agent's routines; a draft's start only after it goes live.
export const addedLine = (agentName, n, draft) => {
	const them = n === 1 ? "it" : "them";
	const todo = draft
		? `Try ${them} from its routines. ${
				n === 1 ? "It runs" : "They run"
		  } once the agent is live.`
		: `Try ${them} from its routines, then switch ${them} on.`;
	return `${agentName} has ${n} new ${n === 1 ? "routine" : "routines"}. ${todo}`;
};
