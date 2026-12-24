"""A user agent reads and changes its own settings from its chat with the person.

Only in the agent's own web chat in Jarvis. Reads and narrowing changes run at once; switching an
extra on, adding websites and changing a value (name, instructions, model, effort and so on) ask
the owner on a card first. ``seen`` is set by the gate when it seals the call, never by the model
(``jarvis.agents.self_settings``)."""

from jarvis.agents import self_settings


def my_settings(
	action: str | None = None,
	what: str | None = None,
	mode: str | None = None,
	sites: list | str | None = None,
	app: str | None = None,
	agent_name: str | None = None,
	instructions: str | None = None,
	model_ref: str | None = None,
	effort: str | None = None,
	company_notes: str | None = None,
	money_cap: float | str | None = None,
	teammates_mode: str | None = None,
	teammates: list | None = None,
	avatar_shape: str | None = None,
	avatar_color: str | None = None,
	agent: str | None = None,
	seen: str | None = None,
) -> dict:
	args = {
		"action": action,
		"what": what,
		"mode": mode,
		"sites": sites,
		"app": app,
		"agent_name": agent_name,
		"instructions": instructions,
		"model_ref": model_ref,
		"effort": effort,
		"company_notes": company_notes,
		"money_cap": money_cap,
		"teammates_mode": teammates_mode,
		"teammates": teammates,
		"avatar_shape": avatar_shape,
		"avatar_color": avatar_color,
		"agent": agent,
		"seen": seen,
	}
	return self_settings.run({k: v for k, v in args.items() if v is not None})
