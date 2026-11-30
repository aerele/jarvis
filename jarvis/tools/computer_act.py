"""Click an element (``ref``), type ``text`` into one, or press a ``key``."""

from jarvis.agents import computer


def computer_act(
	action: str, ref: str | None = None, text: str | None = None, key: str | None = None
) -> dict:
	return computer.act(action, ref=ref, text=text, key=key)
