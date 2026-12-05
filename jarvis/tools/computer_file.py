"""List, read or write a file in the computer's work folder ``/work``."""

from jarvis.agents import computer


def computer_file(op: str, path: str | None = None, content: str | None = None) -> dict:
	return computer.file(op, path, content=content)
