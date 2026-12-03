"""Check a routine draft for the person and describe it in plain words. Never writes.

Main chat, or an agent's own web chat for a routine on that same agent (``agent`` may
then be left out). Telegram sessions and routine runs are refused.

``action`` (Amendments 23): ``list`` the agent's routines or read the last ``runs`` (of one
``routine`` when named), in the agent's own chat only (``jarvis.agents.self_routines``)."""

from jarvis.agents import builder


def propose_routine(
	agent: str | None = None,
	title: str | None = None,
	template: str | None = None,
	answers: dict | None = None,
	steps: list | None = None,
	trigger: dict | None = None,
	action: str | None = None,
	routine: str | None = None,
	ask_first: bool | None = None,
) -> dict:
	return builder.propose_routine(
		agent=agent,
		title=title,
		template=template,
		answers=answers,
		steps=steps,
		trigger=trigger,
		action=action,
		routine=routine,
		ask_first=ask_first,
	)
