#!/usr/bin/env python
"""doctor: checks for duplicate hooks between the claude-orchestra plugin and the project.

Compares `.claude/settings.json` (section hooks) and the project's `.claude/hooks/` with the plugin's `hooks/hooks.json`:
  - the same script (by file name) is declared both in the plugin and in the project -> DUPLICATE (the hook runs twice);
  - the same event + matcher with the same script in two places -> DUPLICATE;
  - a file in `.claude/hooks/` with the same name as a plugin script (`hooks/impl/`) -> DUPLICATE (the file sits there
    as dead weight and can easily replace the plugin version if the project hook is run by hand).

  - errors of the settings `.claude/orchestra.json` (unknown key, wrong type, broken JSON) and warnings (0.7.3):
    the hooks do not fail on them, so doctor is the one that shows them loudly.

Modes:
  python doctor.py            - CLI: prints the list, exit code 1 on findings, 0 when clean.
  python doctor.py --hook     - SessionStart: one line into the context on findings; always exit 0 (fail-open).

Path inputs: PLUGIN_ROOT (default: the parent of the hooks/impl folder), PROJECT_DIR (CLAUDE_PROJECT_DIR or cwd).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SCRIPT_RE = re.compile(r"([A-Za-z0-9_.\-]+\.(?:py|sh|ps1))")


def canon(name: str) -> str:
    """Canonical name for comparison: `self-learning.py` and `self_learning.py` are one script."""
    return name.lower().replace("-", "_")


def script_names(command: str) -> set[str]:
    """Names of the scripts that a hook command calls (basename, canonical spelling)."""
    return {canon(Path(m).name) for m in SCRIPT_RE.findall(command or "")}


def load_hooks(path: Path) -> list[tuple[str, str, str]]:
    """List of (event, matcher, script) from a settings file or hooks.json. A broken file -> empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    out: list[tuple[str, str, str]] = []
    for event, groups in (data.get("hooks") or {}).items():
        for group in groups or []:
            matcher = group.get("matcher", "")
            for hook in group.get("hooks") or []:
                for name in script_names(hook.get("command", "")):
                    out.append((event, matcher, name))
    return out


def user_settings_path() -> Path:
    """The account's user settings: DOCTOR_USER_SETTINGS, otherwise CLAUDE_CONFIG_DIR or ~/.claude."""
    env = os.environ.get("DOCTOR_USER_SETTINGS")
    if env:
        return Path(env)
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def find_user_conflicts(plugin_hooks: list[tuple[str, str, str]], user_path: Path) -> list[str]:
    """Hooks from ~/.claude/settings.json with a plugin script name: when the plugin is installed they run twice."""
    found: list[str] = []
    seen: set[str] = set()
    for ev, m, name in load_hooks(user_path):
        if any(name == pname for _, _, pname in plugin_hooks):
            key = f"{ev}|{m}|{name}"
            if key in seen:
                continue
            seen.add(key)
            found.append(f"DUPLICATE: {name} in user settings ({user_path.name}, {ev} matcher={m!r}) "
                         "and in the plugin: the event is handled twice - remove the entry from the user settings")
    return found


def _plugin_config(plugin_root: Path, project_dir: Path):
    """Project settings (config.load); None - could not be read (then no plugin hook counts as switched off)."""
    try:
        sys.path.insert(0, str(plugin_root / "hooks" / "impl"))
        import config
        return config.load(project_dir)
    except Exception:
        return None


def off_by_config(script: str, cfg) -> bool:
    """A plugin hook switched off by the key hooks.<name> = false (e.g. hooks.skill_advisor): its declaration is not a duplicate."""
    if cfg is None:
        return False
    key = f"hooks.{Path(script).stem.replace('-', '_')}"
    try:
        return key in sys.modules["config"].DEFAULTS and cfg.get(key) is False
    except Exception:
        return False


def find_conflicts(plugin_root: Path, project_dir: Path, user_path: Path | None = None) -> list[str]:
    all_hooks = load_hooks(plugin_root / "hooks" / "hooks.json")
    cfg = _plugin_config(plugin_root, project_dir)
    plugin_hooks = [h for h in all_hooks if not off_by_config(h[2], cfg)]
    # a plugin hook switched off by the key hooks.<name> does not duplicate a same-named project file either
    off_keys = {canon(h[2]) for h in all_hooks if off_by_config(h[2], cfg)}
    project_hooks = load_hooks(project_dir / ".claude" / "settings.json")
    plugin_impl = {canon(p.name): p.name for p in (plugin_root / "hooks" / "impl").glob("*") if p.is_file()}
    project_files = {canon(p.name): p.name for p in (project_dir / ".claude" / "hooks").glob("*") if p.is_file()} \
        if (project_dir / ".claude" / "hooks").is_dir() else {}
    found: list[str] = []
    seen: set[str] = set()
    for ev, m, name in project_hooks:
        for pev, pm, pname in plugin_hooks:
            if name != pname:
                continue
            key = f"{ev}|{m}|{name}"
            if key in seen:
                continue
            seen.add(key)
            if (ev, m) == (pev, pm):
                found.append(f"DUPLICATE: {name} is declared in the project and in the plugin on {ev} matcher={m!r}: the hook will run twice")
            else:
                found.append(f"DUPLICATE: {name} is declared in the project ({ev} matcher={m!r}) and in the plugin ({pev} matcher={pm!r})")
    for key in sorted(set(project_files) & (set(plugin_impl) - off_keys)):
        name, pname = project_files[key], plugin_impl[key]
        found.append(f"DUPLICATE: file .claude/hooks/{name} duplicates the plugin script hooks/impl/{pname}: delete the project copy")
    found.extend(find_user_conflicts(plugin_hooks, user_path or user_settings_path()))
    return found


def config_problems(plugin_root: Path, project_dir: Path) -> list[str]:
    """Errors and warnings from parsing .claude/orchestra.json (config.inspect; the hooks work with the defaults)."""
    sys.path.insert(0, str(plugin_root / "hooks" / "impl"))
    import config
    _cfg, errors, warnings = config.inspect(project_dir)
    return [f"orchestra.json: {m}" for m in errors + warnings]


def ladder_problems(plugin_root: Path, project_dir: Path) -> list[str]:
    """Warnings about the model ladder settings (task 893): the check is on by default, so a project with no
    class starts or an explicit off switch must see it. Each line carries a ready JSON fragment for orchestra.json.
    Fail-open: any error gives no warnings."""
    try:
        sys.path.insert(0, str(plugin_root / "hooks" / "impl"))
        import config
        cfg = config.load(project_dir)
        out: list[str] = []
        if cfg.get("ladder.enforce") is False:
            out.append("ladder: ladder.enforce is false, so no launch is refused (only the attempts are counted). "
                       "To turn the check on, set in .claude/orchestra.json: {\"ladder\": {\"enforce\": true}}")
        classes_rel = str(cfg.get("ladder.classes_file") or "")
        classes: list[str] = []
        if classes_rel and (project_dir / classes_rel).is_file():
            for line in (project_dir / classes_rel).read_text(encoding="utf-8").splitlines():
                m = re.match(r"^- `([a-z0-9-]+)`\s*[-—:]\s*(.*)$", line)
                if m:
                    classes.append(m.group(1))
        start = dict(cfg.get("ladder.class_start") or {})
        if not start:
            if classes:
                block = ", ".join(f"\"{c}\": 1" for c in classes)
                out.append("ladder: ladder.class_start is empty, so every class starts at step 1. To set starting steps, "
                           f"add to .claude/orchestra.json: {{\"ladder\": {{\"class_start\": {{{block}}}}}}} "
                           "(change the numbers per class)")
            else:
                out.append("ladder: ladder.class_start is empty, so every class starts at step 1. To set starting steps, "
                           "add to .claude/orchestra.json: {\"ladder\": {\"class_start\": {\"<class>\": 1}}} "
                           "(the classes are in ladder.classes_file)")
        elif classes:
            missing = [c for c in classes if c not in start]
            if missing:
                block = ", ".join(f"\"{c}\": 1" for c in missing)
                out.append(f"ladder: classes not in ladder.class_start start at step 1: {', '.join(missing)}. "
                           f"To set their starting steps, add to .claude/orchestra.json: {{\"ladder\": {{\"class_start\": {{{block}}}}}}}")
        return out
    except Exception:  # fail-open
        return []


AUTOUPDATE_README = "https://github.com/Reactobus/claude-orchestra#turn-on-auto-update"


def marketplace_of(plugin_root: Path) -> str | None:
    """Marketplace name from the install path .../plugins/cache/<marketplace>/<plugin>/<ver>; None - not installed from the cache."""
    parts = plugin_root.parts
    for i in range(len(parts) - 3):
        if parts[i] == "cache" and i > 0 and parts[i - 1] == "plugins":
            return parts[i + 1]
    return None


def _truthy_env(name: str) -> bool:
    return str(os.environ.get(name, "")).strip().lower() in ("1", "true", "yes", "on")


def autoupdate_on_or_unknown(name: str, paths: list[Path]) -> bool:
    """True when autoUpdate is true for the marketplace in some file, or a file cannot be read (then say nothing)."""
    for path in paths:
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            entry = (data.get("extraKnownMarketplaces") or {}).get(name) or {}
            if entry.get("autoUpdate") is True:
                return True
            # known_marketplaces.json (the /plugin switch writes here): {<name>: {..., "autoUpdate": true}}
            if path.name == "known_marketplaces.json" and (data.get(name) or {}).get("autoUpdate") is True:
                return True
        except Exception:  # fail-open: a broken or unreadable file - silence
            return True
    return False


def autoupdate_hint(plugin_root: Path, project_dir: Path, user_path: Path | None = None) -> str | None:
    """One line for a session when auto-update of the plugin's marketplace is off; None - nothing to say.
    Reads only: the settings files are never changed. Switch: doctor.autoupdate_hint = false."""
    name = marketplace_of(plugin_root)
    if not name:
        return None
    cfg = _plugin_config(plugin_root, project_dir)
    try:
        if cfg is not None and cfg.get("doctor.autoupdate_hint") is False:
            return None
    except Exception:
        pass
    if _truthy_env("DISABLE_AUTOUPDATER") and not _truthy_env("FORCE_AUTOUPDATE_PLUGINS"):
        # The environment switch turns plugin auto-update off whatever the settings files say.
        return (f"orchestra-kit: auto-update of marketplace {name!r} is turned off by the DISABLE_AUTOUPDATER "
                "environment variable, so new versions are not pulled. Unset it, or set FORCE_AUTOUPDATE_PLUGINS=1 "
                f"to keep plugin updates (README, \"Turn on auto-update\"): {AUTOUPDATE_README}")
    user_file = user_path or user_settings_path()
    paths = [user_file,
             user_file.parent / "plugins" / "known_marketplaces.json",
             project_dir / ".claude" / "settings.json",
             project_dir / ".claude" / "settings.local.json"]
    if autoupdate_on_or_unknown(name, paths):
        return None
    return (f"orchestra-kit: auto-update of marketplace {name!r} is off, so new versions are not pulled. "
            f"To turn it on, add autoUpdate: true to extraKnownMarketplaces.{name} "
            f"(README, \"Turn on auto-update\"): {AUTOUPDATE_README}")


def main() -> int:
    here = Path(__file__).resolve()
    plugin_root = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or here.parents[2])
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    hook_mode = "--hook" in sys.argv
    source = ""
    if hook_mode:
        try:
            # SessionStart JSON: "source" is startup, resume, clear or compact; the hint is not shown after a compaction
            source = str((json.loads(sys.stdin.read() or "{}") or {}).get("source") or "")
        except Exception:
            source = ""
        try:  # a new session repeats the settings warning once (config._first_notice): the mark is cleared (fail-open)
            sys.path.insert(0, str(here.parent))
            import config
            (config.state_dir() / "config-notice.txt").unlink(missing_ok=True)
        except Exception:
            pass
        try:  # state files not written for 30 days are removed once per session start (fail-open)
            import config
            config.prune_state()
        except Exception:
            pass
    try:
        # ladder warnings once per session: not repeated after a compaction (the SessionStart source "compact")
        ladder = [] if source == "compact" else ladder_problems(plugin_root, project_dir)
        found = config_problems(plugin_root, project_dir) + ladder + find_conflicts(plugin_root, project_dir)
    except Exception as exc:  # fail-open: a failed check does not block the session
        if not hook_mode:
            print(f"doctor: check failed: {exc}", file=sys.stderr)
            return 1
        return 0
    hint = None
    try:
        if source != "compact":
            hint = autoupdate_hint(plugin_root, project_dir)
    except Exception:  # fail-open
        hint = None
    if hook_mode:
        lines = []
        if found:
            lines.append("claude-orchestra doctor: " + "; ".join(found[:5]))
        if hint:
            lines.append(hint)
        if lines:
            out: dict = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)}}
            if hint:
                out["systemMessage"] = hint  # shown to the person, not only to the model
            print(json.dumps(out, ensure_ascii=False))
        return 0
    if hint:
        print(hint)
    if not found:
        print("doctor: no duplicates")
        return 0
    for line in found:
        print(line)
    return 1


if __name__ == "__main__":
    sys.exit(main())
