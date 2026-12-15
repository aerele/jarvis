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
	memory_enabled: bool | None = None,
	web_enabled: bool | None = None,
	apps: list | None = None,
	avatar_shape: str | None = None,
	avatar_color: str | None = None,
	role_hint: str | None = None,
	template: dict | None = None,
) -> dict:
	"""To make a NEW agent, call this with no card fields (give ``role_hint``: the person's own words
	about their work). The chat then shows a "Set up an agent" button that opens the setup steps; do
	not interview the person or call save_agent for a new agent. With ``agent`` or card fields it
	checks the draft of an agent that already exists.
	``skills``: the agent's own skills, a list of ``{name, description, body, copied_from?}``.
	To copy a Jarvis skill pass ``{name, copied_from}`` (the skill's name as ``find_skills`` shows it) and no body:
	the text is copied once. A bare name string also copies that Jarvis skill.
	``tests``: the guided test, a list of ``{question, expect}`` (at most 5) the owner asks
	in the draft agent's chat and marks right or wrong.
	``apps``: connector keys of the person's connected apps the agent may use (replaces the
	list). ``memory_enabled``, ``web_enabled``: on or off. ``avatar_shape`` (circle, square,
	hexagon, star) and ``avatar_color`` (#rrggbb): the look.
	``template`` (TPL-2 S2): ``{"save": true, "name", "summary", "routines", "again", "questions":
	[{key, text, value, type}]}`` with ``agent`` saves that live agent as a site template, on a
	card (``jarvis.agents.builder_templates``); a first save needs ``name`` and ``summary``.
	TPL-2 S3: ``{"use": <id>, "answers": {key: value}}`` with no ``agent`` makes a new draft agent
	from a site template the person may see, routines off, on one card
	(``jarvis.agents.builder_template_use``). On the routine tools ``template`` is a starter key."""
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
		memory_enabled=memory_enabled,
		web_enabled=web_enabled,
		apps=apps,
		avatar_shape=avatar_shape,
		avatar_color=avatar_color,
		role_hint=role_hint,
		template=template,
	)
