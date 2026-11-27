"""Save a routine, switched off, owned by the caller. Always asks the person first.

Writes only through ``routine_store.save_routine`` after the step and trigger checks.
Main chat only: a user agent's session is refused."""

from jarvis.agents import builder


def save_routine(
	agent: str,
	title: str | None = None,
	template: str | None = None,
	answers: dict | None = None,
	steps: list | None = None,
	trigger: dict | None = None,
) -> dict:
	return builder.save_routine(
		agent=agent, title=title, template=template, answers=answers, steps=steps, trigger=trigger
	)
