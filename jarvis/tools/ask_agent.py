"""Ask another agent of the same person a question, in an agent's own chat in Jarvis (teamwork).

With no ``agent`` it lists who this agent may ask. The answer is read only and shown to the
person; every rule is enforced in ``jarvis.agents.teamwork``."""

from jarvis.agents import teamwork


def ask_agent(agent: str | None = None, question: str | None = None) -> dict:
	return teamwork.ask_agent(agent, question)
