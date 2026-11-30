"""Read the open page as an outline with ``[ref]`` marks for ``computer_act``."""

from jarvis.agents import computer


def computer_look() -> dict:
	return computer.look()
