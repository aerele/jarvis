"""Where the Aerele content repos sit on this machine (delivery of ``jarvis-agent-base`` and
``jarvis-agent-stacks``, STK-4).

For development a site config key names a local folder; for production the admin bundle will
fill the same folder later. Nothing here reads the network and nothing here holds a secret.

Site config keys (read fresh on each call, so a change needs no restart):

- ``jarvis_agent_content_path``: a folder that holds ``jarvis-agent-base/``,
  ``jarvis-agent-stacks/`` and ``jarvis-agent-templates/`` (the usual one key to set);
- ``jarvis_agent_base_path`` / ``jarvis_agent_stacks_path`` / ``jarvis_agent_templates_path``:
  one repo's own folder, when it lives elsewhere. A repo key wins over the folder key.

No key set means no bundle: the app uses what it ships. This module imports no Frappe at load.
"""

from __future__ import annotations

from pathlib import Path

CONF_ROOT = "jarvis_agent_content_path"
CONF_BASE = "jarvis_agent_base_path"
CONF_STACKS = "jarvis_agent_stacks_path"
CONF_TEMPLATES = "jarvis_agent_templates_path"
BASE_REPO = "jarvis-agent-base"
STACKS_REPO = "jarvis-agent-stacks"
TEMPLATES_REPO = "jarvis-agent-templates"
BASE_CARD = "base.json"
STACKS_FOLDER = "stacks"
TEMPLATES_FOLDER = "templates"


def _conf(key: str) -> str:
	import frappe

	try:
		value = frappe.conf.get(key)
	except Exception:  # no site is set up (a script or CI): there is no bundle
		return ""
	return value.strip() if isinstance(value, str) else ""


def _repo(own_key: str, repo: str) -> Path | None:
	own, root = _conf(own_key), _conf(CONF_ROOT)
	folder = Path(own) if own else (Path(root) / repo if root else None)
	if folder is None:
		return None
	try:
		folder = folder.resolve(strict=True)
	except OSError:
		return None
	return folder if folder.is_dir() else None


def base_dir() -> Path | None:
	"""The ``jarvis-agent-base`` folder when one is set and holds ``base.json``, else None."""
	folder = _repo(CONF_BASE, BASE_REPO)
	return folder if folder and (folder / BASE_CARD).is_file() else None


def stacks_dir() -> Path | None:
	"""The folder that holds one folder per Aerele stack (``jarvis-agent-stacks/stacks``), or
	None. A set path may name the repo or the ``stacks`` folder itself."""
	folder = _repo(CONF_STACKS, STACKS_REPO)
	if folder is None:
		return None
	inner = folder / STACKS_FOLDER
	return inner if inner.is_dir() else folder


def templates_dir() -> Path | None:
	"""The folder that holds one ``<slug>.json`` per shipped agent template
	(``jarvis-agent-templates/templates``), or None. A set path may name the repo or the
	``templates`` folder itself. Read fresh on each call."""
	folder = _repo(CONF_TEMPLATES, TEMPLATES_REPO)
	if folder is None:
		return None
	inner = folder / TEMPLATES_FOLDER
	return inner if inner.is_dir() else folder


def signature(folder: Path) -> tuple:
	"""A cheap fingerprint of every file under ``folder`` (path, size, change time), so a
	reader can keep what it parsed until a file changes."""
	found = []
	for path in sorted(folder.rglob("*")):
		try:
			if path.is_file() and not path.is_symlink():
				stat = path.stat()
				found.append((path.relative_to(folder).as_posix(), stat.st_size, stat.st_mtime_ns))
		except OSError:
			continue
	return tuple(found)
