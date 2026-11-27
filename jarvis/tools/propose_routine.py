"""Check a routine draft for the person and describe it in plain words. Never writes.

Main chat only: a user agent's session is refused."""

from jarvis.agents import builder


def propose_routine(
	agent: str,
	title: str | None = None,
	template: str | None = None,
	answers: dict | None = None,
	steps: list | None = None,
	trigger: dict | None = None,
) -> dict:
	return builder.propose_routine(
		agent=agent, title=title, template=template, answers=answers, steps=steps, trigger=trigger
	)
