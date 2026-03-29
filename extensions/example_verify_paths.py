"""Example extension: verify no stale source-home paths remain on remote after push.

This is the most common issue after cross-machine sync — JSON config files
on the remote still contain the source machine's home directory path.
"""
import os


def register():
    """Called at load time. Returns metadata dict."""
    return {
        "name": "verify-stale-paths",
        "description": "Post-push verification: check for stale source-home paths in remote JSON",
        "hooks": ["post_push"],
    }


def post_push(user, host, port, local_state, remote_state, results):
    """Hook called after push completes.

    Checks all JSON files in remote ~/.claude/ for stale local-home paths.
    Returns list of files with stale paths (empty = all clean).
    """
    local_home = local_state["home"]
    if local_home == remote_state["home"]:
        return []  # Same machine, no path issues possible

    # Check for stale paths in remote JSON files
    check_cmd = (
        f'grep -rl "{local_home}" '
        f'$HOME/.claude/settings.json '
        f'$HOME/.claude/plugins/*.json '
        f'$HOME/.claude/plugins/marketplaces/*/config.json '
        f'2>/dev/null || true'
    )
    from sync import _ssh_exec
    r = _ssh_exec(user, host, port, check_cmd)
    if r.returncode == 0 and r.stdout.strip():
        stale_files = [f for f in r.stdout.strip().split("\n") if f]
        return stale_files
    return []
