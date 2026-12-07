"""Create or update the caller's own agent. Always asks the person first.

Runs as the session user through the same code as the Agents page (same checks, caps
and owner-only edits). Main chat only: a user agent's session is refused."""

from jarvis.agents import builder


def save_agent(
	agent_name: str | None = None,
	agent: str | None = None,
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
	template: dict | None = None,
) -> dict:
	"""``skills``: the agent's own skills, a list of ``{name, description, body, copied_from?}``.
	To copy a Jarvis skill pass ``{name, copied_from}`` (the Jarvis skill's name) and no body:
	the text is copied once. A bare name string also copies that Jarvis skill.
	``tests``: the guided test, a list of ``{question, expect}`` (at most 5) the owner asks
	in the draft agent's chat and marks right or wrong.
	``apps``: connector keys of the person's connected apps the agent may use (replaces the
	list). ``memory_enabled``, ``web_enabled``: on or off. ``avatar_shape`` (circle, square,
	hexagon, star) and ``avatar_color`` (#rrggbb): the look.
	A new agent is saved as a draft (only its owner can chat with it); ``live=True`` with
	``agent`` takes that draft live.
	``template`` (TPL-2 S2): ``{"save": true, "name", "summary", "routines", "again", "questions":
	[{key, text, value, type}]}`` with ``agent`` saves that live agent as a site template, on a
	card (``jarvis.agents.builder_templates``); a first save needs ``name`` and ``summary``.
	TPL-2 S3: ``{"use": <id>, "answers": {key: value}}`` with no ``agent`` makes a new draft agent
	from a site template the person may see, routines off, on one card
	(``jarvis.agents.builder_template_use``). On the routine tools ``template`` is a starter key."""
	return builder.save_agent(
		agent_name=agent_name,
		agent=agent,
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
		template=template,
	)
