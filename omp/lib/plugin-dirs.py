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
omp/extension/modules/05-hov-mail.ts carries instead, and for hov-guard, which has an "extension"
for omp that bin/hov-omp loads; the guard shim runs the PreToolUse hooks of every other listed
folder.

  python3 omp/lib/plugin-dirs.py [--json] [--config-dir DIR] [--cwd DIR]
"""

from __future__ import annotations

import json
import os
import sys

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def manifest_name(folder: str) -> str | None:
    manifest = load_json(os.path.join(folder, ".claude-plugin", "plugin.json"))
    name = manifest.get("name")
    return name if isinstance(name, str) and name else None


def within(child: str, parent: str) -> bool:
    if child == parent:
        return True
    prefix = parent if parent.endswith(os.sep) else parent + os.sep
    return child.startswith(prefix)


def extract_router_key(settings: dict) -> str:
    env = settings.get("env")
    if not isinstance(env, dict):
        return ""
    for line in str(env.get("ANTHROPIC_CUSTOM_HEADERS") or "").splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "x-api-key" and value.strip():
            return value.strip()
    return ""


def enabled_plugin_dirs(config: str, settings: dict, cwd: str) -> list[str]:
    enabled = settings.get("enabledPlugins")
    if not isinstance(enabled, dict):
        return []
    registry = load_json(os.path.join(config, "plugins", "installed_plugins.json")).get("plugins")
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
                if isinstance(project, str) and within(cwd, os.path.realpath(project)):
                    chosen = entry["installPath"]
                    break
        if chosen:
            dirs.append(chosen)
    return dirs


def env_plugin_dirs(config: str, settings: dict) -> list[str]:
    raw = os.environ.get("CLAUDE_CODE_PLUGIN_DIRS")
    if raw is None:
        env = settings.get("env")
        raw = env.get("CLAUDE_CODE_PLUGIN_DIRS") if isinstance(env, dict) else None
    if not isinstance(raw, str) or not raw:
        return []
    config_mods = os.path.abspath(os.path.join(config, "mods"))
    mods = [os.path.realpath(p) for p in (config_mods, os.path.join(CHECKOUT, "mods")) if os.path.exists(p)]
    dirs = []
    for part in raw.split(os.pathsep):
        if not part:
            continue
        folder = os.path.expanduser(part)
        abs_folder = os.path.abspath(folder)
        resolved = os.path.realpath(folder)
        if any(within(resolved, m) or within(abs_folder, m) for m in mods):
            continue
        if within(abs_folder, config_mods):
            continue
        dirs.append(abs_folder)
    return dirs


def skill_plugin_dirs(config: str) -> list[str]:
    skills = os.path.join(config, "skills")
    try:
        entries = os.listdir(skills)
    except OSError:
        return []
    out = []
    for name in sorted(entries):
        cand = os.path.join(skills, name)
        if os.path.isdir(os.path.join(cand, ".claude-plugin")):
            out.append(cand)
    return out


def parse_args(argv: list[str]) -> tuple[str, str, str, bool]:
    fmt = "lines"
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    cwd = os.getcwd()
    emit_launch = False
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg == "--json":
            fmt = "json"
        elif arg == "--tsv":
            fmt = "tsv"
        elif arg == "--launch-tsv":
            fmt = "tsv"
            emit_launch = True
        elif arg == "--config-dir" and i + 1 < n:
            i += 1
            config_dir = argv[i]
        elif arg.startswith("--config-dir="):
            config_dir = arg.split("=", 1)[1]
        elif arg == "--cwd" and i + 1 < n:
            i += 1
            cwd = argv[i]
        elif arg.startswith("--cwd="):
            cwd = arg.split("=", 1)[1]
        elif arg in ("-h", "--help"):
            sys.stdout.write((__doc__ or "").strip() + "\n")
            sys.exit(0)
        else:
            sys.stderr.write(f"plugin-dirs.py: unrecognized argument: {arg}\n")
            sys.exit(2)
        i += 1
    return fmt, config_dir, cwd, emit_launch


def main(argv: list[str]) -> int:
    fmt, config_arg, cwd_arg, emit_launch = parse_args(argv)

    config = os.path.expanduser(config_arg)
    cwd = os.path.realpath(cwd_arg)
    settings = load_json(os.path.join(config, "settings.json"))

    seen: set[str] = set()
    rows = []
    for folder in enabled_plugin_dirs(config, settings, cwd) + env_plugin_dirs(config, settings) + skill_plugin_dirs(config):
        if not os.path.isdir(folder):
            continue
        real = os.path.realpath(folder)
        if real in seen:
            continue
        name = manifest_name(folder)
        if name is None:
            continue
        seen.add(real)
        row = {"dir": os.path.abspath(folder), "name": name, "hooks": name != "hov"}
        # hov-guard brings an extension for omp, which also checks what a script calls; its
        # hooks.json beside it would check every command twice.
        extension = os.path.join(row["dir"], "hooks", "omp.js")
        if name == "hov-guard" and os.path.isfile(extension):
            row.update(hooks=False, extension=extension)
        rows.append(row)

    if fmt == "json":
        json.dump(rows, sys.stdout)
        sys.stdout.write("\n")
    elif fmt == "tsv":
        if emit_launch:
            sys.stdout.write("K\t" + extract_router_key(settings) + "\n")
            for row in rows:
                sys.stdout.write("D\t" + row["dir"] + "\t" + ("1" if row["hooks"] else "0") + "\n")
                if "extension" in row:
                    sys.stdout.write("X\t" + row["extension"] + "\n")
        else:
            for row in rows:
                sys.stdout.write(row["dir"] + "\t" + ("1" if row["hooks"] else "0") + "\n")
    else:
        for row in rows:
            sys.stdout.write(row["dir"] + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
