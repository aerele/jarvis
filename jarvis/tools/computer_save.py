"""Save a file from the computer as a private File of the person (at most 10 MB)."""

from jarvis.agents import computer


def computer_save(path: str, file_name: str | None = None) -> dict:
	return computer.save(path, file_name=file_name)
