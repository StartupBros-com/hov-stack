#!/usr/bin/env python3
"""The Claude Code plugin folders an omp session loads with --plugin-dir (plan KTD4, U3).

omp reads Claude-format plugins (skills, commands, rules, MCP servers) from each --plugin-dir,
but not Claude Code's own registry, so bin/hov-omp asks this script. Sources, in order:

  1. enabledPlugins set to true in the Claude Code settings.json, each resolved to its
     installPath in plugins/installed_plugins.json: the user-scope install, else a project-scope
     install whose projectPath holds the working directory. Entries with no folder (built-ins)
     are skipped.
  2. CLAUDE_CODE_PLUGIN_DIRS from the environment, else from settings.json's env, minus the
     mods (<config>/mods/* and <checkout>/mods/*), which omp does not run yet.
  3. Every <config>/skills/<name>/ folder holding a .claude-plugin/ manifest: the skill-plugins
     ./setup links from the overlay's skill-plugins list.

A folder is listed once, and only when it has .claude-plugin/plugin.json. Output: one folder per
line, or with --json one object per folder: {"dir", "name", "hooks"}. "hooks" is false for the
plugin named hov (from any checkout or the marketplace), whose mail delivery
omp/extension/modules/05-hov-mail.ts carries instead; the guard shim runs the PreToolUse hooks of
every other listed folder.

  python3 omp/lib/plugin-dirs.py [--json] [--config-dir DIR] [--cwd DIR]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]


def load_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def manifest_name(folder: Path) -> str | None:
    manifest = load_json(folder / ".claude-plugin" / "plugin.json")
    name = manifest.get("name")
    return name if isinstance(name, str) and name else None


def within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def enabled_plugin_dirs(config: Path, settings: dict, cwd: Path) -> list[Path]:
    enabled = settings.get("enabledPlugins")
    if not isinstance(enabled, dict):
        return []
    registry = load_json(config / "plugins" / "installed_plugins.json").get("plugins")
    if not isinstance(registry, dict):
        registry = {}
    dirs = []
    for key, on in enabled.items():
        if on is not True:
            continue
        entries = registry.get(key)
        if not isinstance(entries, list):
            continue
        chosen = None
        for entry in entries:
            if isinstance(entry, dict) and entry.get("scope") == "user" and entry.get("installPath"):
                chosen = entry["installPath"]
                break
        if chosen is None:
            for entry in entries:
                if not isinstance(entry, dict) or not entry.get("installPath"):
                    continue
                project = entry.get("projectPath")
                if isinstance(project, str) and within(cwd, Path(project).resolve()):
                    chosen = entry["installPath"]
                    break
        if chosen:
            dirs.append(Path(chosen))
    return dirs


def env_plugin_dirs(config: Path, settings: dict) -> list[Path]:
    raw = os.environ.get("CLAUDE_CODE_PLUGIN_DIRS")
    if raw is None:
        env = settings.get("env")
        raw = env.get("CLAUDE_CODE_PLUGIN_DIRS") if isinstance(env, dict) else None
    if not isinstance(raw, str) or not raw:
        return []
    mods = [p.resolve() for p in (config / "mods", CHECKOUT / "mods") if p.exists()]
    dirs = []
    for part in raw.split(os.pathsep):
        if not part:
            continue
        folder = Path(os.path.expanduser(part))
        resolved = folder.resolve()
        if any(within(resolved, m) or within(folder.absolute(), m) for m in mods):
            continue
        if within(folder.absolute(), config / "mods"):
            continue
        dirs.append(folder)
    return dirs


def skill_plugin_dirs(config: Path) -> list[Path]:
    skills = config / "skills"
    if not skills.is_dir():
        return []
    return sorted(p for p in skills.iterdir() if (p / ".claude-plugin").is_dir())


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config-dir", default=os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude"))
    parser.add_argument("--cwd", default=os.getcwd())
    args = parser.parse_args(argv)

    config = Path(args.config_dir).expanduser()
    cwd = Path(args.cwd).resolve()
    settings = load_json(config / "settings.json")

    seen: set[Path] = set()
    rows = []
    for folder in enabled_plugin_dirs(config, settings, cwd) + env_plugin_dirs(config, settings) + skill_plugin_dirs(config):
        if not folder.is_dir():
            continue
        real = folder.resolve()
        if real in seen:
            continue
        name = manifest_name(folder)
        if name is None:
            continue
        seen.add(real)
        rows.append({"dir": str(folder.absolute()), "name": name, "hooks": name != "hov"})

    if args.json:
        json.dump(rows, sys.stdout)
        sys.stdout.write("\n")
    else:
        for row in rows:
            print(row["dir"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
