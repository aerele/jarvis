"""A picture of the computer's screen, returned as an image for the model."""

from jarvis.agents import computer


def computer_screenshot() -> dict:
	return computer.screenshot()
