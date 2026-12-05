"""Open a web page in the computer's browser."""

from jarvis.agents import computer


def computer_browse(url: str) -> dict:
	return computer.browse(url)
