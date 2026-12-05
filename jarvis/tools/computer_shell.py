"""Run one shell command in the computer's work folder (at most 120 seconds)."""

from jarvis.agents import computer


def computer_shell(command: str, timeout_s: int | None = None) -> dict:
	return computer.shell(command, timeout_s=timeout_s)
