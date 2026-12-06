"""Save a routine, switched off, owned by the caller. Always asks the person first.

Writes only through ``routine_store.save_routine`` after the step and trigger checks.
With no ``action`` and ``routine`` (id or exact title) it changes that routine on a card, in the
main chat too: what the call leaves out (steps, title, trigger settings, ``ask_first``) is kept
from the stored routine, and the changed routine is saved switched off.
Main chat, or an agent's own web chat for a routine on that same agent (``agent`` may
then be left out). Telegram sessions and routine runs are refused.

``action`` (Amendments 23), in the agent's own chat only: ``run``, ``off`` and ``stop`` run at
once; ``on``, ``schedule`` (with ``trigger``) and ``delete`` ask on a card. ``seen`` is set by the
gate when it seals the call, never by the model (``jarvis.agents.self_routines``). ``send_to``
(Amendments 29) takes ``deliver_to`` ("me" or "group:<title>"); ``group`` is the group row the
gate resolved and sealed, checked again at Confirm. ``ask_first`` (Amendments 35): each run asks
the person once before its ERP changes; ``ask_first`` and ``by_itself`` change it later."""

from jarvis.agents import builder


def save_routine(
	agent: str | None = None,
	title: str | None = None,
	template: str | None = None,
	answers: dict | None = None,
	steps: list | None = None,
	trigger: dict | None = None,
	action: str | None = None,
	routine: str | None = None,
	ask_first: bool | None = None,
	seen: str | None = None,
	deliver_to: str | None = None,
	group: str | None = None,
) -> dict:
	return builder.save_routine(
		agent=agent,
		title=title,
		template=template,
		answers=answers,
		steps=steps,
		trigger=trigger,
		action=action,
		routine=routine,
		ask_first=ask_first,
		seen=seen,
		deliver_to=deliver_to,
		group=group,
	)
