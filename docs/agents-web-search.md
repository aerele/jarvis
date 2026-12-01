# Agents: web search and the page reader (operator note)

User agents can search the web and read public pages without opening their computer. Nothing
changes on a site until an operator turns it on.

## What an agent gets

| Site config | Agent gets | Persona says |
|---|---|---|
| `agents_web_enabled` off (default) | nothing new | as before |
| `agents_web_enabled: 1`, no search service | the page reader (`web_fetch`) | "You can read a page when you have its address; you cannot search." |
| `agents_web_enabled: 1` and the search service | the reader and `jarvis__web_search` | "search the web" |

Each agent also has its own switch ("Web search" in its settings, on by default; the agent can
switch it off itself and ask for it on with a card).

## Turn it on

1. Run the host's search service (fleet repo, `search/README.md`): a self-hosted SearXNG behind
   a bearer, loopback only.
2. Edit the site's `sites/<site>/site_config.json` BY HAND (an editor, not `bench set-config`,
   which echoes the token into the shell history), adding:

   ```json
   "agents_web_enabled": 1,
   "agents_web_search_url": "http://127.0.0.1:18850",
   "agents_web_search_token": "<the front's bearer>"
   ```

   Optional: `agents_web_searches_per_day` (default 60) and `agents_web_reads_per_day` (default
   200), per agent per day, every person together.
3. Push the agents again: `bench --site <site> execute jarvis.agents.web.on_site_switch_changed`.

A site on another host than the search service reaches it through the host's TLS proxy, as it
reaches the computer pool.

## What protects it

- The plugin's web guard refuses ERP-looking data in a search or an address (e-mail addresses,
  phone-sized numbers, document names, credentials, long codes) and every address that is not a
  plain public host name or is the workspace's own site.
- The site checks both switches and the daily limits, calls the service, drops results whose
  address is internal, strips tracking parameters, caps the text and writes one
  `Jarvis Web Action` row per search or page read (allowed or refused, and why). The engines that
  did not answer go into the row's `detail`, never to the agent.
- The results reach the model marked as untrusted web content.
- The credential stays on the site; no tenant container holds it.

`jarvis.agents.api_web.list_web_activity` lists a person's own rows for an agent (no screen
shows it yet).
