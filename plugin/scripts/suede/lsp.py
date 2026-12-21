"""Which language servers Claude Code's LSP plugins give sessions, and which ones a repository is missing.

Everything here only warns, so a missing or malformed plugin file means "nothing to report", never an error.
"""
import json
import os
import shutil
from typing import Dict, List, Optional

OFFICIAL = "claude-plugins-official"


def load(path: str) -> Optional[object]:
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def enabled_plugins(installed_file: str, settings_file: str) -> Dict[str, str]:
    """Installed plugin key (`name@marketplace`) to its install dir, leaving out plugins the user switched off."""
    installed = load(installed_file)
    plugins = installed.get("plugins") if isinstance(installed, dict) else None
    settings = load(settings_file)
    switches = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    switches = switches if isinstance(switches, dict) else {}
    roots = {}
    for key, entries in (plugins if isinstance(plugins, dict) else {}).items():
        if switches.get(key) is False or not isinstance(entries, list) or not entries:
            continue
        root = entries[0].get("installPath") if isinstance(entries[0], dict) else None
        if isinstance(root, str):
            roots[key] = root
    return roots


def servers(root: str) -> Dict[str, dict]:
    """The servers an installed plugin declares: `.lsp.json`, then the manifest's `lspServers`, which replace
    `.lsp.json` servers of the same name. `lspServers` is a map, a path to a JSON file, or a list of those."""
    found = {}
    lsp_json = load(os.path.join(root, ".lsp.json"))
    if isinstance(lsp_json, dict):
        found.update(lsp_json)
    manifest = load(os.path.join(root, ".claude-plugin", "plugin.json"))
    declared = manifest.get("lspServers") if isinstance(manifest, dict) else None
    for item in declared if isinstance(declared, list) else [declared]:
        if isinstance(item, str):
            item = load(os.path.join(root, item))
        if isinstance(item, dict):
            found.update(item)
    return {name: server for name, server in found.items()
            if isinstance(server, dict) and isinstance(server.get("command"), str)}


def binaries(root: str) -> List[str]:
    return sorted({server["command"] for server in servers(root).values()})


def doctor_lines(installed_file: str, settings_file: str) -> List[str]:
    lines = []
    for key, root in sorted(enabled_plugins(installed_file, settings_file).items()):
        name = key.split("@")[0]
        for binary in binaries(root):
            if shutil.which(binary):
                lines.append("ok   %s: %s on PATH" % (name, binary))
            else:
                lines.append("warn %s: %s not on PATH" % (name, binary))
    return lines


def covered(entry: dict, extensions: set) -> Dict[str, str]:
    """The repository's extensions an official marketplace entry's servers handle, mapped to their language ids."""
    declared = entry.get("lspServers")
    matched = {}
    for server in (declared.values() if isinstance(declared, dict) else []):
        mapping = server.get("extensionToLanguage") if isinstance(server, dict) else None
        for extension, language in (mapping.items() if isinstance(mapping, dict) else []):
            if extension in extensions:
                matched[extension] = language
    return matched


def dispatch_warnings(files: List[str], marketplace_file: str, installed_file: str,
                      settings_file: str) -> List[str]:
    """One line per official LSP plugin that handles some of `files` but would give a session no server."""
    marketplace = load(marketplace_file)
    entries = marketplace.get("plugins") if isinstance(marketplace, dict) else None
    if not isinstance(entries, list):
        return []
    extensions = {os.path.splitext(path)[1] for path in files}
    installed = enabled_plugins(installed_file, settings_file)
    lines = []
    for entry in entries:
        matched = covered(entry, extensions) if isinstance(entry, dict) else {}
        if not matched:
            continue
        name = entry.get("name")
        key = "%s@%s" % (name, OFFICIAL)
        found = "%s covers %s (%s) in this repo" % (name, ", ".join(sorted(set(matched.values()))),
                                                    ", ".join(sorted(matched)))
        if key not in installed:
            lines.append("warning: %s but is not installed and enabled; run `claude plugin install %s`"
                         % (found, key))
            continue
        missing = [binary for binary in binaries(installed[key]) if not shutil.which(binary)]
        if missing:
            lines.append("warning: %s but %s %s not on PATH; install it, see %s"
                         % (found, ", ".join(missing), "is" if len(missing) == 1 else "are",
                            os.path.join(installed[key], "README.md")))
    return lines
