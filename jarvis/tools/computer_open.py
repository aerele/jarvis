"""Open the person's private computer with this agent (a web browser and a shell), or reuse the open one.

``files`` names Files the person may read; they are copied into ``/work`` (at most 20 files,
50 MB). Identity is the session's person and agent only (``jarvis.agents.computer``).

RC16: a new computer (or new files) opens only after the person confirms a card. The gate
parks the call and fills ``agent``, ``conversation``, ``sites`` and ``seal`` from the session
(``computer.precheck``); the model's own values for them are never used. The plugin declares
``files`` only."""

from jarvis.agents import computer


def computer_open(
	files: list | None = None,
	agent: str | None = None,
	conversation: str | None = None,
	sites: list | None = None,
	seal: str | None = None,
) -> dict:
	return computer.open_computer(files, agent=agent, conversation=conversation, sites=sites, seal=seal)
