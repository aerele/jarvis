Shipped site templates. Each `<slug>.json` is made by `export_template` (see
`jarvis/agents/site_templates/shipped.py`) from a template built in the builder chat. Never edit
a file by hand: `test_agents_shipped_templates` checks its checksum, and the import skips a file
that does not match. `sync_shipped` imports them on migrate and on install.
