import sys


def close_default_connection():
	"""Release DuckDB's default workers if a test imported DuckDB."""
	duckdb = sys.modules.get("duckdb")
	if duckdb is not None:
		duckdb.close()
