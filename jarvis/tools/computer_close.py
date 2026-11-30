"""Close the computer: the pool destroys it and everything on it."""

from jarvis.agents import computer


def computer_close() -> dict:
	return computer.close()
