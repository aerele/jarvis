"""Check a routine draft for the person and describe it in plain words. Never writes.

Main chat, or an agent's own web chat for a routine on that same agent (``agent`` may
then be left out). Telegram sessions and routine runs are refused."""

from jarvis.agents import builder


def propose_routine(
	agent: str | None = None,
	title: str | None = None,
	template: str | None = None,
	answers: dict | None = None,
	steps: list | None = None,
	trigger: dict | None = None,
) -> dict:
	return builder.propose_routine(
		agent=agent, title=title, template=template, answers=answers, steps=steps, trigger=trigger
	)
