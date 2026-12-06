"""Check an agent draft for the person and describe it. Never writes.

With no card field it answers what the interview needs (roles, tool choices, starter
routines, questions). With card fields it validates the draft the way the Agents page
would on save. Main chat only: a user agent's session is refused."""

from jarvis.agents import builder


def propose_agent(
	agent: str | None = None,
	agent_name: str | None = None,
	instructions: str | None = None,
	tools: list | None = None,
	ability: str | None = None,
	connector_actions: list | None = None,
	skills: list | None = None,
	model_ref: str | None = None,
	enabled: bool | None = None,
	live: bool | None = None,
	tests: list | None = None,
	role_hint: str | None = None,
) -> dict:
	"""``skills``: the agent's own skills, a list of ``{name, description, body, copied_from?}``.
	To copy a Jarvis skill pass ``{name, copied_from}`` (the Jarvis skill's name) and no body:
	the text is copied once. A bare name string also copies that Jarvis skill.
	``tests``: the guided test, a list of ``{question, expect}`` (at most 5) the owner asks
	in the draft agent's chat and marks right or wrong."""
	return builder.propose_agent(
		agent=agent,
		agent_name=agent_name,
		instructions=instructions,
		tools=tools,
		ability=ability,
		connector_actions=connector_actions,
		skills=skills,
		model_ref=model_ref,
		enabled=enabled,
		live=live,
		tests=tests,
		role_hint=role_hint,
	)
