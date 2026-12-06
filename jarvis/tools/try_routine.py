"""Try a routine ("Try it", SLC-RC2): start a test run, or read the result of one (``run``).

Only ever a test run: reads and think steps run for real, it stops before its first change,
sends no notice and changes nothing; it counts as one run of the day's budget. Main chat only,
like ``propose_agent``: a user agent's session and a routine run are refused. Only a routine
the person owns, on an agent they own."""

from jarvis.agents import builder


def try_routine(routine: str | None = None, run: str | None = None) -> dict:
	return builder.try_routine(routine=routine, run=run)
