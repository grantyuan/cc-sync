"""Sync logic for cc-sync: gather state, compute diff, push/pull via rsync+SSH."""

import json
import os
import subprocess
from typing import Optional


CLAUDE_DIR = os.path.expanduser("~/.claude")


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------

def _parse_target(target: str):
    """Parse target string user@host[:port]. Returns (user, host, port)."""
    port = 22
    if ":" in target:
        parts = target.rsplit(":", 1)
        if parts[1].isdigit():
            target = parts[0]
            port = int(parts[1])
    if "@" not in target:
        raise ValueError(f"Invalid target format: {target}")
    user, host = target.rsplit("@", 1)
    return user, host, port


def _ssh_cmd(port: int) -> list:
    """Build base SSH command list with optional port flag."""
    cmd = ["ssh"]
    if port != 22:
        cmd.extend(["-p", str(port)])
    return cmd


def _ssh_exec(user: str, host: str, port: int, command: str,
              timeout: int = 30) -> subprocess.CompletedProcess:
    """Execute a command on a remote host via SSH."""
    cmd = _ssh_cmd(port) + [f"{user}@{host}", command]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _rsync_single(src: str, dst: str, port: int = 22, is_dir: bool = False,
                  excludes: Optional[list] = None,
                  dry_run: bool = False) -> tuple:
    """Run a single rsync command.

    Returns (cmd_list, returncode).  When *dry_run* is True the command is
    not executed and returncode is ``None``.
    """
    cmd = ["rsync", "-avz", "--copy-links"]
    if is_dir:
        cmd.append("--delete")
    if excludes:
        for exc in excludes:
            cmd.extend(["--exclude", exc])
    ssh_arg = "ssh"
    if port != 22:
        ssh_arg = f"ssh -p {port}"
    cmd.extend(["-e", ssh_arg])
    cmd.append(src)
    cmd.append(dst)
    if dry_run:
        return cmd, None
    rc = subprocess.call(cmd)
    return cmd, rc


# ---------------------------------------------------------------------------
# Plugin analysis
# ---------------------------------------------------------------------------

def analyze_plugin(plugin_path: str) -> dict:
    """Analyze a plugin directory to determine installation requirements."""
    info = {
        "type": "file-only",
        "setup_script": None,
        "has_deps": False,
        "needs_bun": False,
        "needs_npm": False,
    }
    if not os.path.isdir(plugin_path):
        return info

    # Check for setup / install scripts
    for script_name in ["setup.sh", "install.sh"]:
        script_path = os.path.join(plugin_path, "scripts", script_name)
        if os.path.exists(script_path):
            info["setup_script"] = script_path
            info["type"] = "setup-script"
            break

    # Check package.json for dependencies
    pkg_path = os.path.join(plugin_path, "package.json")
    if os.path.exists(pkg_path):
        try:
            with open(pkg_path, "r") as f:
                pkg = json.load(f)
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            if deps:
                info["has_deps"] = True
                if not info["setup_script"]:
                    info["type"] = "setup-script"
        except (json.JSONDecodeError, IOError):
            pass

    # Detect bun vs npm lockfiles
    if os.path.exists(os.path.join(plugin_path, "bun.lock")) or \
       os.path.exists(os.path.join(plugin_path, "bun.lockb")):
        info["needs_bun"] = True
    if os.path.exists(os.path.join(plugin_path, "package-lock.json")):
        info["needs_npm"] = True

    return info


def analyze_all_plugins(local_state: dict) -> dict:
    """Analyze all local plugins and return {name: analysis_dict}."""
    results = {}
    local_plugins = local_state.get("installed_plugins") or {"plugins": {}}
    for plugin_name in local_plugins.get("plugins", {}):
        entries = local_plugins["plugins"][plugin_name]
        for entry in entries:
            install_path = entry.get("installPath", "")
            if os.path.isdir(install_path):
                results[plugin_name] = analyze_plugin(install_path)
                break
    return results


def get_remote_install_commands(plugin_analyses: dict, local_state: dict) -> list:
    """Generate remote installation commands for plugins that need them."""
    local_home = local_state["home"]
    commands = []
    for plugin_name, info in plugin_analyses.items():
        if info["type"] == "file-only":
            continue
        local_plugins = local_state.get("installed_plugins") or {"plugins": {}}
        entries = local_plugins.get("plugins", {}).get(plugin_name, [])
        if not entries:
            continue
        install_path = entries[0].get("installPath", "")
        rel_path = install_path.replace(local_home + "/.claude/", "")
        if info["needs_bun"]:
            commands.append({
                "plugin": plugin_name,
                "type": "bun-install",
                "cmd": (
                    f'cd "$HOME/.claude/{rel_path}" && '
                    'export PATH="$HOME/.bun/bin:$PATH" && '
                    'if command -v bun >/dev/null 2>&1; then bun install; '
                    'elif command -v npm >/dev/null 2>&1; then npm install; fi'
                ),
            })
        elif info["needs_npm"]:
            commands.append({
                "plugin": plugin_name,
                "type": "npm-install",
                "cmd": f'cd "$HOME/.claude/{rel_path}" && npm install',
            })
        elif info["setup_script"]:
            script_rel = info["setup_script"].replace(local_home + "/.claude/", "")
            commands.append({
                "plugin": plugin_name,
                "type": "setup-script",
                "cmd": (
                    f'cd "$HOME/.claude/{os.path.dirname(script_rel)}" && '
                    f'bash {os.path.basename(script_rel)}'
                ),
            })
    return commands


# ---------------------------------------------------------------------------
# State gathering
# ---------------------------------------------------------------------------

def gather_remote_state(user: str, host: str, port: int) -> dict:
    """Gather complete Claude Code state from a remote machine via SSH."""
    state = {}

    # Remote home directory
    r = _ssh_exec(user, host, port, "echo $HOME")
    state["home"] = r.stdout.strip() if r.returncode == 0 else ""
    remote_home = state["home"]

    # settings.json
    r = _ssh_exec(user, host, port,
                  f"cat {remote_home}/.claude/settings.json 2>/dev/null")
    if r.returncode == 0 and r.stdout.strip():
        try:
            state["settings"] = json.loads(r.stdout)
        except json.JSONDecodeError:
            state["settings"] = None
    else:
        state["settings"] = None

    # installed_plugins.json
    r = _ssh_exec(user, host, port,
                  f"cat {remote_home}/.claude/plugins/installed_plugins.json 2>/dev/null")
    if r.returncode == 0 and r.stdout.strip():
        try:
            state["installed_plugins"] = json.loads(r.stdout)
        except json.JSONDecodeError:
            state["installed_plugins"] = None
    else:
        state["installed_plugins"] = None

    # enabledPlugins from settings
    if state["settings"] and "enabledPlugins" in state["settings"]:
        state["enabled_plugins"] = set(state["settings"]["enabledPlugins"].keys())
    else:
        state["enabled_plugins"] = set()

    # Skills listing
    r = _ssh_exec(user, host, port,
                  f"ls -1 {remote_home}/.claude/skills/ 2>/dev/null")
    state["skills"] = (
        set(r.stdout.strip().split("\n"))
        if r.returncode == 0 and r.stdout.strip() else set()
    )

    # Agents listing
    r = _ssh_exec(user, host, port,
                  f"ls -1 {remote_home}/.claude/agents/ 2>/dev/null")
    state["agents"] = (
        set(r.stdout.strip().split("\n"))
        if r.returncode == 0 and r.stdout.strip() else set()
    )

    # Marketplaces listing
    r = _ssh_exec(user, host, port,
                  f"ls -1 {remote_home}/.claude/plugins/marketplaces/ 2>/dev/null")
    state["marketplaces"] = (
        set(r.stdout.strip().split("\n"))
        if r.returncode == 0 and r.stdout.strip() else set()
    )

    # Verify which remote plugins actually have files on disk
    verify_script = (
        'cd ~/.claude/plugins/cache 2>/dev/null || exit 0; '
        'for d in */*/; do echo "${d%/}"; done'
    )
    r = _ssh_exec(user, host, port, verify_script)
    existing = set(r.stdout.strip().split("\n")) if r.returncode == 0 and r.stdout.strip() else set()

    # Separate valid vs broken plugins
    valid_plugins = set()
    broken_plugins = set()
    if state["installed_plugins"] and "plugins" in state["installed_plugins"]:
        for name, entries in state["installed_plugins"]["plugins"].items():
            has_valid = False
            for entry in entries:
                path = entry.get("installPath", "")
                rel = path.replace(remote_home + "/.claude/plugins/cache/", "")
                if rel and rel in existing:
                    has_valid = True
                    break
            if has_valid:
                valid_plugins.add(name)
            else:
                broken_plugins.add(name)

    state["remote_plugin_names"] = valid_plugins
    state["remote_broken_plugins"] = broken_plugins
    return state


def gather_local_state() -> dict:
    """Gather complete Claude Code state from the local machine."""
    state = {"home": os.path.expanduser("~")}

    settings_path = os.path.join(CLAUDE_DIR, "settings.json")
    if os.path.exists(settings_path):
        with open(settings_path, "r", encoding="utf-8") as f:
            state["settings"] = json.load(f)
    else:
        state["settings"] = None

    plugins_path = os.path.join(CLAUDE_DIR, "plugins", "installed_plugins.json")
    if os.path.exists(plugins_path):
        with open(plugins_path, "r", encoding="utf-8") as f:
            state["installed_plugins"] = json.load(f)
    else:
        state["installed_plugins"] = None

    if state["settings"] and "enabledPlugins" in state["settings"]:
        state["enabled_plugins"] = set(state["settings"]["enabledPlugins"].keys())
    else:
        state["enabled_plugins"] = set()

    state["local_plugin_names"] = set()
    if state["installed_plugins"] and "plugins" in state["installed_plugins"]:
        state["local_plugin_names"] = set(state["installed_plugins"]["plugins"].keys())

    skills_dir = os.path.join(CLAUDE_DIR, "skills")
    state["skills"] = set(os.listdir(skills_dir)) if os.path.isdir(skills_dir) else set()

    agents_dir = os.path.join(CLAUDE_DIR, "agents")
    state["agents"] = set(os.listdir(agents_dir)) if os.path.isdir(agents_dir) else set()

    market_dir = os.path.join(CLAUDE_DIR, "plugins", "marketplaces")
    state["marketplaces"] = set(os.listdir(market_dir)) if os.path.isdir(market_dir) else set()

    return state


# ---------------------------------------------------------------------------
# Diff computation & display
# ---------------------------------------------------------------------------

def compute_diff(local: dict, remote: dict) -> dict:
    """Compute differences between local and remote state."""
    diff = {}

    # Skills
    local_skills = local["skills"] - {".DS_Store"}
    remote_skills = remote.get("skills", set()) - {".DS_Store"}
    diff["skills"] = {
        "local_only": local_skills - remote_skills,
        "remote_only": remote_skills - local_skills,
        "both": local_skills & remote_skills,
    }

    # Agents
    local_agents = local["agents"] - {".DS_Store"}
    remote_agents = remote.get("agents", set()) - {".DS_Store"}
    diff["agents"] = {
        "local_only": local_agents - remote_agents,
        "remote_only": remote_agents - local_agents,
        "both": local_agents & remote_agents,
    }

    # Plugins (broken remote plugins count as missing)
    local_plugins = local["local_plugin_names"]
    remote_plugins = remote.get("remote_plugin_names", set())
    remote_broken = remote.get("remote_broken_plugins", set())
    effective_remote = remote_plugins - remote_broken
    diff["plugins"] = {
        "local_only": local_plugins - effective_remote,
        "remote_only": effective_remote - local_plugins,
        "both": local_plugins & effective_remote,
        "remote_broken": remote_broken,
    }

    # Enabled plugins
    local_enabled = local["enabled_plugins"]
    remote_enabled = remote.get("enabled_plugins", set())
    diff["enabled_plugins"] = {
        "local_only": local_enabled - remote_enabled,
        "remote_only": remote_enabled - local_enabled,
    }

    # Marketplaces
    local_mkt = local["marketplaces"] - {".DS_Store"}
    remote_mkt = remote.get("marketplaces", set()) - {".DS_Store"}
    diff["marketplaces"] = {
        "local_only": local_mkt - remote_mkt,
        "remote_only": remote_mkt - local_mkt,
    }

    # Settings
    diff["settings_changed"] = local["settings"] != remote.get("settings")

    return diff


def print_diff(diff: dict) -> bool:
    """Print a human-readable diff summary.  Returns True if there are changes."""
    has_changes = False

    # Settings
    if diff["settings_changed"]:
        has_changes = True
        print("  [settings.json] changed (will smart-merge)")

    # Skills
    sk = diff["skills"]
    if sk["local_only"] or sk["remote_only"]:
        has_changes = True
        if sk["local_only"]:
            names = sorted(sk["local_only"])[:10]
            suffix = "..." if len(sk["local_only"]) > 10 else ""
            print(f"  [skills] local only ({len(sk['local_only'])}): {', '.join(names)}{suffix}")
        if sk["remote_only"]:
            names = sorted(sk["remote_only"])[:10]
            suffix = "..." if len(sk["remote_only"]) > 10 else ""
            print(f"  [skills] remote only ({len(sk['remote_only'])}): {', '.join(names)}{suffix}")

    # Agents
    ag = diff["agents"]
    if ag["local_only"] or ag["remote_only"]:
        has_changes = True
        if ag["local_only"]:
            print(f"  [agents] local only ({len(ag['local_only'])}): {', '.join(sorted(ag['local_only']))}")
        if ag["remote_only"]:
            print(f"  [agents] remote only ({len(ag['remote_only'])}): {', '.join(sorted(ag['remote_only']))}")

    # Plugins
    pl = diff["plugins"]
    if pl["local_only"] or pl["remote_only"] or pl.get("remote_broken"):
        has_changes = True
        if pl.get("remote_broken"):
            print(f"  [plugins] remote broken ({len(pl['remote_broken'])}): {', '.join(sorted(pl['remote_broken']))}")
        if pl["local_only"]:
            print(f"  [plugins] local only ({len(pl['local_only'])}): {', '.join(sorted(pl['local_only']))}")
        if pl["remote_only"]:
            print(f"  [plugins] remote only ({len(pl['remote_only'])}): {', '.join(sorted(pl['remote_only']))}")

    # Enabled plugins
    ep = diff["enabled_plugins"]
    if ep["local_only"] or ep["remote_only"]:
        if ep["local_only"]:
            print(f"  [enabledPlugins] local enabled ({len(ep['local_only'])}): {', '.join(sorted(ep['local_only']))}")
        if ep["remote_only"]:
            print(f"  [enabledPlugins] remote enabled ({len(ep['remote_only'])}): {', '.join(sorted(ep['remote_only']))}")

    # Marketplaces
    mk = diff["marketplaces"]
    if mk["local_only"] or mk["remote_only"]:
        has_changes = True
        if mk["local_only"]:
            print(f"  [marketplaces] local only: {', '.join(sorted(mk['local_only']))}")
        if mk["remote_only"]:
            print(f"  [marketplaces] remote only: {', '.join(sorted(mk['remote_only']))}")

    enabled_changed = bool(ep["local_only"] or ep["remote_only"])
    if not has_changes and not enabled_changed:
        print("  No differences; both machines are in sync.")

    return has_changes or enabled_changed


# ---------------------------------------------------------------------------
# Push / Pull internals
# ---------------------------------------------------------------------------

def _merge_and_write_plugin_registry(user, host, port, local_state, remote_state):
    """Merge and write installed_plugins.json to remote.

    Only keeps plugins whose installPath actually exists in the local cache.
    Fixes local-home -> remote-home in all paths.
    """
    local_home = local_state["home"]
    remote_home = remote_state["home"]
    local_plugins = local_state.get("installed_plugins") or {"version": 2, "plugins": {}}

    # Fix paths: local home -> remote home
    raw = json.dumps(local_plugins)
    fixed = raw.replace(local_home, remote_home)
    filtered = json.loads(fixed)

    # Keep only plugins that exist in local cache
    for name in list(filtered.get("plugins", {}).keys()):
        found = False
        for entry in local_plugins.get("plugins", {}).get(name, []):
            if os.path.exists(entry.get("installPath", "")):
                found = True
                break
        if not found:
            del filtered["plugins"][name]

    write_cmd = (
        f"cat > {remote_home}/.claude/plugins/installed_plugins.json << 'CCSYNC_EOF'\n"
        f"{json.dumps(filtered, indent=2, ensure_ascii=False)}\n"
        f"CCSYNC_EOF"
    )
    r = _ssh_exec(user, host, port, write_cmd)
    total = len(filtered.get("plugins", {}))
    if r.returncode == 0:
        print(f"    wrote installed_plugins.json: {total} plugins, paths fixed")
    else:
        print(f"    WARNING: {r.stderr.strip()}")


def _fix_remote_plugin_paths_only(user, host, port, local_home, remote_home):
    """Fix stale local-home paths in remote installed_plugins.json via SSH."""
    if local_home == remote_home:
        return
    fix_script = (
        f'PLUGIN_FILE="$HOME/.claude/plugins/installed_plugins.json"; '
        f'if [ -f "$PLUGIN_FILE" ]; then '
        f'if grep -q "{local_home}" "$PLUGIN_FILE"; then '
        f'sed -i.bak "s|{local_home}|{remote_home}|g" "$PLUGIN_FILE" && '
        f'rm -f "$PLUGIN_FILE.bak"; '
        f'echo "Fixed plugin paths: {local_home} -> {remote_home}"; '
        f'fi; fi'
    )
    r = _ssh_exec(user, host, port, fix_script)
    if r.returncode == 0 and r.stdout.strip():
        print(f"    {r.stdout.strip()}")


def _fix_and_write_known_marketplaces(user, host, port, local_state, remote_state):
    """Write known_marketplaces.json to remote with path fixes.

    Replaces local home with remote home in all paths.
    Removes directory-source marketplaces whose installLocation
    falls outside ~/.claude/ (they won't exist on the remote).
    """
    local_home = local_state["home"]
    remote_home = remote_state["home"]
    src_path = os.path.join(CLAUDE_DIR, "plugins", "known_marketplaces.json")
    if not os.path.exists(src_path):
        return

    with open(src_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # Fix paths and filter invalid marketplaces
    removed = []
    for name in list(data.keys()):
        entry = data[name]
        source = entry.get("source", {})
        # Directory-source marketplaces pointing outside ~/.claude/ won't exist on remote
        if source.get("source") == "directory":
            src_path_val = source.get("path", "")
            if not src_path_val.startswith(local_home + "/.claude/"):
                removed.append(name)
                del data[name]
                continue
        # Fix all path values
        raw = json.dumps(entry)
        fixed = raw.replace(local_home, remote_home)
        data[name] = json.loads(fixed)

    content = json.dumps(data, indent=2, ensure_ascii=False)
    write_cmd = (
        f"cat > {remote_home}/.claude/plugins/known_marketplaces.json << 'CCSYNC_EOF'\n"
        f"{content}\n"
        f"CCSYNC_EOF"
    )
    r = _ssh_exec(user, host, port, write_cmd)
    if r.returncode == 0:
        msg = f"wrote known_marketplaces.json: {len(data)} marketplaces"
        if removed:
            msg += f", filtered {len(removed)} directory-source: {', '.join(removed)}"
        print(f"    {msg}")
    else:
        print(f"    WARNING: {r.stderr.strip()}")


def _fix_remote_known_marketplaces_paths(user, host, port, local_home, remote_home):
    """Fix stale local-home paths in remote known_marketplaces.json via SSH."""
    if local_home == remote_home:
        return
    fix_script = (
        f'MKT_FILE="$HOME/.claude/plugins/known_marketplaces.json"; '
        f'if [ -f "$MKT_FILE" ]; then '
        f'if grep -q "{local_home}" "$MKT_FILE"; then '
        f'sed -i.bak "s|{local_home}|{remote_home}|g" "$MKT_FILE" && '
        f'rm -f "$MKT_FILE.bak"; '
        f'echo "Fixed marketplace paths: {local_home} -> {remote_home}"; '
        f'fi; fi'
    )
    r = _ssh_exec(user, host, port, fix_script)
    if r.returncode == 0 and r.stdout.strip():
        print(f"    {r.stdout.strip()}")


def _fix_local_plugin_paths(local_state: dict, remote_state: dict):
    """Fix installPath in local installed_plugins.json and known_marketplaces.json after pull."""
    local_home = local_state["home"]
    remote_home = remote_state["home"]
    if local_home == remote_home:
        return

    for filename in ["installed_plugins.json", "known_marketplaces.json"]:
        filepath = os.path.join(CLAUDE_DIR, "plugins", filename)
        if not os.path.exists(filepath):
            continue
        with open(filepath, "r", encoding="utf-8") as f:
            raw = f.read()
        fixed = raw.replace(remote_home, local_home)
        if fixed != raw:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(fixed)
            print(f"    Fixed {filename} paths: {remote_home} -> {local_home}")


# ---------------------------------------------------------------------------
# Push / Pull high-level
# ---------------------------------------------------------------------------

def push_to_remote(target: str, diff: dict, local_state: dict, remote_state: dict,
                   dry_run: bool = False) -> list:
    """Push changes to remote based on diff analysis.

    Returns a list of (name, cmd_list, returncode) tuples.
    """
    user, host, port = _parse_target(target)
    remote_claude = f"{user}@{host}:~/.claude/"
    results = []

    # 1. Sync skills (local-only -> remote)
    skills_to_sync = diff["skills"]["local_only"]
    if skills_to_sync:
        print(f"  syncing skills ({len(skills_to_sync)} new)...")
        cmd, rc = _rsync_single(
            os.path.join(CLAUDE_DIR, "skills") + "/",
            remote_claude + "skills/",
            port, is_dir=True, dry_run=dry_run,
        )
        results.append(("skills", cmd, rc))

    # 2. Sync agents
    agents_to_sync = diff["agents"]["local_only"]
    if agents_to_sync:
        print(f"  syncing agents ({len(agents_to_sync)} new)...")
        cmd, rc = _rsync_single(
            os.path.join(CLAUDE_DIR, "agents") + "/",
            remote_claude + "agents/",
            port, is_dir=True, dry_run=dry_run,
        )
        results.append(("agents", cmd, rc))

    # 3. Sync plugins (rsync cache/data/marketplaces + merged installed_plugins.json)
    plugins_to_add = diff["plugins"]["local_only"]
    plugins_broken = diff["plugins"].get("remote_broken", set())
    all_missing = plugins_to_add | plugins_broken

    if all_missing:
        print(f"  syncing plugins ({len(all_missing)} missing/broken)...")

        # Rsync plugin cache and data directories
        for subdir in ["cache", "data"]:
            src_dir = os.path.join(CLAUDE_DIR, "plugins", subdir)
            if os.path.isdir(src_dir):
                cmd, rc = _rsync_single(
                    src_dir + "/",
                    remote_claude + f"plugins/{subdir}/",
                    port, is_dir=True, dry_run=dry_run,
                )
                results.append((f"plugins/{subdir}", cmd, rc))

        # Rsync marketplaces
        src_mkt = os.path.join(CLAUDE_DIR, "plugins", "marketplaces")
        if os.path.isdir(src_mkt):
            cmd, rc = _rsync_single(
                src_mkt + "/",
                remote_claude + "plugins/marketplaces/",
                port, is_dir=True, dry_run=dry_run,
            )
            results.append(("plugins/marketplaces", cmd, rc))

        # Rsync blocklist
        for meta_file in ["blocklist.json"]:
            local_meta = os.path.join(CLAUDE_DIR, "plugins", meta_file)
            if os.path.exists(local_meta):
                cmd, rc = _rsync_single(
                    local_meta,
                    remote_claude + "plugins/" + meta_file,
                    port, dry_run=dry_run,
                )
                results.append((f"plugins/{meta_file}", cmd, rc))

        # Write known_marketplaces.json with path fix + directory-source filter
        if not dry_run:
            _fix_and_write_known_marketplaces(
                user, host, port, local_state, remote_state,
            )
        else:
            results.append(("plugins/known_marketplaces.json (fixed)", ["fix paths + filter"], None))

        # Merge and write installed_plugins.json with path fix
        if not dry_run:
            _merge_and_write_plugin_registry(user, host, port, local_state, remote_state)
        else:
            results.append(("plugins/installed_plugins.json (merged)", ["merge + fix paths"], None))

        # Run setup / install scripts for plugins that need them
        if not dry_run:
            plugin_analyses = analyze_all_plugins(local_state)
            needs_setup = [
                n for n, info in plugin_analyses.items()
                if n in all_missing and info["type"] != "file-only"
            ]
            if needs_setup:
                install_cmds = get_remote_install_commands(
                    {n: plugin_analyses[n] for n in needs_setup}, local_state,
                )
                for ic in install_cmds:
                    print(f"    [{ic['type']}] {ic['plugin']}...")
                    r = _ssh_exec(user, host, port, ic["cmd"], timeout=120)
                    if r.returncode == 0:
                        results.append((f"install:{ic['plugin']}", [ic["cmd"]], 0))
                    else:
                        print(f"      WARNING: {r.stderr.strip()[:200]}")
                        results.append((f"install:{ic['plugin']}", [ic["cmd"]], r.returncode))

    # 4. Fix stale paths when homes differ (even when no new plugins to sync)
    if not dry_run and local_state["home"] != remote_state["home"]:
        _fix_remote_plugin_paths_only(
            user, host, port, local_state["home"], remote_state["home"],
        )
        _fix_remote_known_marketplaces_paths(
            user, host, port, local_state["home"], remote_state["home"],
        )

    return results


def pull_from_remote(target: str, diff: dict, local_state: dict, remote_state: dict,
                     dry_run: bool = False) -> list:
    """Pull changes from remote based on diff analysis.

    Returns a list of (name, cmd_list, returncode) tuples.
    """
    user, host, port = _parse_target(target)
    remote_claude = f"{user}@{host}:~/.claude/"
    results = []

    # 1. Sync skills (remote-only -> local)
    skills_to_pull = diff["skills"]["remote_only"]
    if skills_to_pull:
        print(f"  syncing skills ({len(skills_to_pull)} new)...")
        cmd, rc = _rsync_single(
            remote_claude + "skills/",
            os.path.join(CLAUDE_DIR, "skills") + "/",
            port, is_dir=True, dry_run=dry_run,
        )
        results.append(("skills", cmd, rc))

    # 2. Sync agents
    agents_to_pull = diff["agents"]["remote_only"]
    if agents_to_pull:
        print(f"  syncing agents ({len(agents_to_pull)} new)...")
        cmd, rc = _rsync_single(
            remote_claude + "agents/",
            os.path.join(CLAUDE_DIR, "agents") + "/",
            port, is_dir=True, dry_run=dry_run,
        )
        results.append(("agents", cmd, rc))

    # 3. Sync plugins (remote-only -> local)
    plugins_to_pull = diff["plugins"]["remote_only"]
    if plugins_to_pull:
        print(f"  syncing plugins ({len(plugins_to_pull)} new)...")
        for subdir in ["cache", "data", "marketplaces"]:
            src = remote_claude + f"plugins/{subdir}/"
            local_dir = os.path.join(CLAUDE_DIR, "plugins", subdir) + "/"
            cmd, rc = _rsync_single(
                src, local_dir,
                port, is_dir=True, dry_run=dry_run,
            )
            results.append((f"plugins/{subdir}", cmd, rc))

        for meta_file in ["installed_plugins.json", "known_marketplaces.json", "blocklist.json"]:
            src = remote_claude + "plugins/" + meta_file
            local_meta = os.path.join(CLAUDE_DIR, "plugins", meta_file)
            cmd, rc = _rsync_single(src, local_meta, port, dry_run=dry_run)
            results.append((f"plugins/{meta_file}", cmd, rc))

        # Fix local paths (installed_plugins + known_marketplaces)
        if not dry_run:
            _fix_local_plugin_paths(local_state, remote_state)

    return results


# ---------------------------------------------------------------------------
# History sync
# ---------------------------------------------------------------------------

def _encode_home(home: str) -> str:
    """Encode a home path the same way Claude Code encodes project dirs.

    Claude Code replaces both '/' and '.' with '-' and prepends '-'.
    E.g. /Users/yuansheng -> -Users-yuansheng
         /home/dss        -> -home-dss
    """
    return "-" + home.lstrip("/").replace("/", "-").replace(".", "-")


def push_history(target: str, local_state: dict, remote_state: dict,
                 dry_run: bool = False) -> list:
    """Sync session history (projects dir) to remote with path remapping.

    Remaps project directory names from local-home encoding to remote-home
    encoding so that Claude Code on the remote can find the sessions.
    """
    user, host, port = _parse_target(target)
    local_home = local_state["home"]
    remote_home = remote_state["home"]
    local_prefix = _encode_home(local_home)
    remote_prefix = _encode_home(remote_home)

    local_projects = os.path.join(CLAUDE_DIR, "projects")
    if not os.path.isdir(local_projects):
        return []

    results = []
    print(f"  syncing session history (path remap: {local_home} -> {remote_home})...")

    for entry in sorted(os.listdir(local_projects)):
        local_dir = os.path.join(local_projects, entry)
        if not os.path.isdir(local_dir) and not entry.endswith(".jsonl"):
            continue

        if entry.endswith(".jsonl"):
            # Session transcript file at project root
            # Map the filename prefix
            if entry.startswith(local_prefix + "-"):
                remote_name = remote_prefix + entry[len(local_prefix):]
            else:
                remote_name = entry
            src = os.path.join(local_projects, entry)
            dst = f"{user}@{host}:~/.claude/projects/{remote_name}"
            cmd, rc = _rsync_single(src, dst, port, dry_run=dry_run,
                                    excludes=[".DS_Store"])
            results.append((f"projects/{remote_name}", cmd, rc))
        elif os.path.isdir(local_dir):
            # Project directory with sessions
            if entry.startswith(local_prefix + "-"):
                remote_name = remote_prefix + entry[len(local_prefix):]
            else:
                remote_name = entry
            src = local_dir + "/"
            dst = f"{user}@{host}:~/.claude/projects/{remote_name}/"
            cmd, rc = _rsync_single(src, dst, port, is_dir=True, dry_run=dry_run,
                                    excludes=[".DS_Store", "tool-results"])
            results.append((f"projects/{remote_name}/", cmd, rc))

    return results


def pull_history(target: str, local_state: dict, remote_state: dict,
                 dry_run: bool = False) -> list:
    """Sync session history from remote to local with path remapping."""
    user, host, port = _parse_target(target)
    local_home = local_state["home"]
    remote_home = remote_state["home"]
    local_prefix = _encode_home(local_home)
    remote_prefix = _encode_home(remote_home)

    # Get remote project directory listing
    r = _ssh_exec(user, host, port,
                  f"ls -1 {remote_state['home']}/.claude/projects/ 2>/dev/null")
    if r.returncode != 0 or not r.stdout.strip():
        return []

    results = []
    print(f"  syncing session history (path remap: {remote_home} -> {local_home})...")

    local_projects = os.path.join(CLAUDE_DIR, "projects")
    os.makedirs(local_projects, exist_ok=True)

    for entry in r.stdout.strip().split("\n"):
        entry = entry.strip()
        if not entry or entry == ".DS_Store":
            continue

        # Determine if it's a directory or a .jsonl file
        if entry.endswith(".jsonl"):
            if entry.startswith(remote_prefix + "-"):
                local_name = local_prefix + entry[len(remote_prefix):]
            else:
                local_name = entry
            src = f"{user}@{host}:~/.claude/projects/{entry}"
            dst = os.path.join(local_projects, local_name)
            cmd, rc = _rsync_single(src, dst, port, dry_run=dry_run)
            results.append((f"projects/{local_name}", cmd, rc))
        else:
            # Assume directory
            if entry.startswith(remote_prefix + "-"):
                local_name = local_prefix + entry[len(remote_prefix):]
            else:
                local_name = entry
            src = f"{user}@{host}:~/.claude/projects/{entry}/"
            dst = os.path.join(local_projects, local_name) + "/"
            cmd, rc = _rsync_single(src, dst, port, is_dir=True, dry_run=dry_run,
                                    excludes=[".DS_Store", "tool-results"])
            results.append((f"projects/{local_name}/", cmd, rc))

    return results


# ---------------------------------------------------------------------------
# Post-sync verification
# ---------------------------------------------------------------------------

def verify_remote(user: str, host: str, port: int, remote_state: dict,
                  local_state: dict) -> list:
    """Verify remote state after push. Returns list of issue dicts."""
    issues = []
    remote_home = remote_state["home"]
    local_home = local_state["home"]

    # 1. Check for stale local-home paths in any JSON config
    for filename in ["settings.json", "plugins/installed_plugins.json",
                     "plugins/known_marketplaces.json"]:
        check_cmd = (
            f'FILE="{remote_home}/.claude/{filename}"; '
            f'if [ -f "$FILE" ] && grep -q "{local_home}" "$FILE"; then '
            f'echo "STALE"; fi'
        )
        return issues


# ---------------------------------------------------------------------------
# Folder sync
# ---------------------------------------------------------------------------
        if r.returncode == 0 and "STALE" in r.stdout:
            issues.append({
                "type": "stale-path",
                "file": f"~/.claude/{filename}",
                "detail": f"Still contains {local_home}",
            })

    # 2. Check each installed plugin's cache dir exists on remote
    local_plugins = local_state.get("installed_plugins") or {"plugins": {}}
    for name, entries in local_plugins.get("plugins", {}).items():
        for entry in entries:
            install_path = entry.get("installPath", "")
            if not install_path:
                continue
            rel = install_path.replace(local_home + "/.claude/", "")
            remote_path = f"{remote_home}/.claude/{rel}"
            check = f'test -d "{remote_path}" && echo OK || echo MISSING'
            r = _ssh_exec(user, host, port, check)
            if r.returncode == 0 and "MISSING" in r.stdout:
                issues.append({
                    "type": "missing-cache",
                    "plugin": name,
                    "path": f"~/.claude/{rel}",
                })
                break  # one missing report per plugin

    # 3. Check marketplace directories exist
    for mkt_name in local_state.get("marketplaces", set()):
        if mkt_name == ".DS_Store":
            continue
        check = f'test -d "{remote_home}/.claude/plugins/marketplaces/{mkt_name}" && echo OK || echo MISSING'
        r = _ssh_exec(user, host, port, check)
        if r.returncode == 0 and "MISSING" in r.stdout:
            issues.append({
                "type": "missing-marketplace",
                "marketplace": mkt_name,
            })

    return issues


def print_verification(issues: list):
    """Print verification results."""
    if not issues:
        print("  verification passed: no issues found")
        return

    by_type = {}
    for issue in issues:
        t = issue["type"]
        by_type.setdefault(t, []).append(issue)

    if "stale-path" in by_type:
        for issue in by_type["stale-path"]:
            print(f"  WARNING: {issue['file']} still has stale path ({issue['detail']})")

    if "missing-cache" in by_type:
        names = sorted(i["plugin"] for i in by_type["missing-cache"])
        print(f"  WARNING: {len(names)} plugin(s) cache missing on remote: {', '.join(names[:10])}")

    if "missing-marketplace" in by_type:
        names = sorted(i["marketplace"] for i in by_type["missing-marketplace"])
        print(f"  WARNING: {len(names)} marketplace(s) missing on remote: {', '.join(names)}")


# ---------------------------------------------------------------------------
# Folder sync
# ---------------------------------------------------------------------------

def push_folder(target: str, local_path: str, remote_path: Optional[str] = None,
                dry_run: bool = False):
    """Push a local folder to remote via rsync."""
    user, host, port = _parse_target(target)
    local_path = os.path.abspath(local_path)
    if not os.path.isdir(local_path):
        raise ValueError(f"Not a directory: {local_path}")
    if remote_path is None:
        remote_path = local_path
    dst = f"{user}@{host}:{remote_path}/"
    cmd, rc = _rsync_single(local_path + "/", dst, port, is_dir=True, dry_run=dry_run)
    return ("folder", cmd, rc)


def pull_folder(target: str, remote_path: str, local_path: Optional[str] = None,
                dry_run: bool = False):
    """Pull a remote folder to local via rsync."""
    user, host, port = _parse_target(target)
    if local_path is None:
        local_path = remote_path
    src = f"{user}@{host}:{remote_path}/"
    cmd, rc = _rsync_single(src, local_path + "/", port, is_dir=True, dry_run=dry_run)
    return ("folder", cmd, rc)
