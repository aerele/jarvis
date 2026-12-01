"""Search the web for a user agent, through the host's search service (step 2 of the web).

Only in a user agent's session or routine, while the site and the agent have the web on and the
site has a search service. Returns a short list of titles, addresses and snippets; the agents
plugin marks them as untrusted web content. See ``jarvis.agents.web.search``."""

from jarvis.agents import web


def web_search(
	query: str | None = None,
	count: int | None = None,
	site: str | None = None,
	fresh: str | None = None,
) -> dict:
	return web.search(query=query, count=count, site=site, fresh=fresh)
