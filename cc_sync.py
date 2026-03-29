#!/usr/bin/env python3
"""cc-sync: Sync Claude Code configs between computers via SSH."""

import argparse
import json
import os
import sys

from merge import merge_settings, save_merged
from ext_loader import load_all_extensions, run_hook
from sync import (
    CLAUDE_DIR,
    compute_diff,
    gather_local_state,
    gather_remote_state,
    pull_folder,
    pull_from_remote,
    print_diff,
    push_folder,
    push_to_remote,
    push_history,
    pull_history,
    _parse_target,
    _ssh_exec,
)

VERSION = "0.4.0"


def _push_settings_preserving_remote(user, host, port, merged, remote_settings):
    """Write merged settings to remote but keep remote's machine-specific fields."""
    preserve_fields = {
        "hooks", "PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop",
        "mcpServers",
    }
    final = dict(merged)
    for field in preserve_fields:
        if field in remote_settings:
            final[field] = remote_settings[field]
        elif field in final:
            del final[field]

    content = json.dumps(final, indent=2, ensure_ascii=False)
    write_cmd = f"cat > ~/.claude/settings.json << 'CCSYNC_EOF'\n{content}\nCCSYNC_EOF"
    r = _ssh_exec(user, host, port, write_cmd)
    if r.returncode != 0:
        print(f"    WARNING: failed to write settings: {r.stderr.strip()}")


def cmd_push(args):
    """Push local configs to remote with pre-sync analysis."""
    target = args.target
    dry_run = args.dry_run

    print(f"=== cc-sync push → {target} ===\n")

    print("[1/4] 采集本地状态...")
    local = gather_local_state()
    print(f"  skills: {len(local['skills'])} 个, agents: {len(local['agents'])} 个, plugins: {len(local['local_plugin_names'])} 个")

    print("[2/4] 采集远程状态 (SSH)...")
    user, host, port = _parse_target(target)
    remote = gather_remote_state(user, host, port)
    print(f"  skills: {len(remote.get('skills', set()))} 个, agents: {len(remote.get('agents', set()))} 个, plugins: {len(remote.get('remote_plugin_names', set()))} 个")

    print("[3/4] 分析差异...")
    diff = compute_diff(local, remote)
    has_changes = print_diff(diff)

    if not has_changes:
        print("\n无变化需要同步。")
        return

    print(f"\n[4/4] 开始同步{' (dry-run)' if dry_run else ''}...")

    # Load extensions
    exts = load_all_extensions()
    if exts:
        print(f"  loaded {len(exts)} extensions: {', '.join(m['name'] for _, m in exts)}")

    # Pre-push hook
    if not dry_run:
        run_hook("pre_push", user, host, port, local, remote)

    # Merge settings
    if diff["settings_changed"]:
        remote_settings = remote.get("settings") or {}
        local_path = os.path.join(CLAUDE_DIR, "settings.json")
        if not dry_run:
            merged = merge_settings(local_path, remote_settings, "push")
            save_merged(local_path, merged)
            _push_settings_preserving_remote(user, host, port, merged, remote_settings)
            print("  settings.json: 已合并并推送 (保留远程 hooks/MCP)")
        else:
            print("  settings.json: 将合并 (dry-run)")

    results = push_to_remote(target, diff, local, remote, dry_run=dry_run)

    # History sync
    if args.history:
        hist_results = push_history(target, local, remote, dry_run=dry_run)
        results.extend(hist_results)

    print("\n--- 结果 ---")
    for name, cmd, rc in results:
        if rc is None:
            print(f"  {name}: DRY-RUN")
        elif rc == 0:
            print(f"  {name}: OK")
        else:
            print(f"  {name}: FAILED (rc={rc})")

    if not dry_run:
        # Post-push extension hook
        hook_results = run_hook("post_push", user, host, port, local, remote, results)
        if hook_results:
            print("\n--- Extension Results ---")
            for ext_name, ext_result in hook_results:
                print(f"  [{ext_name}] {ext_result}")
        print("\n完成。远程机器需重启 Claude Code 生效。")


def cmd_pull(args):
    """Pull remote configs to local with pre-sync analysis."""
    target = args.target
    dry_run = args.dry_run

    print(f"=== cc-sync pull ← {target} ===\n")

    print("[1/4] 采集远程状态 (SSH)...")
    user, host, port = _parse_target(target)
    remote = gather_remote_state(user, host, port)
    print(f"  skills: {len(remote.get('skills', set()))} 个, agents: {len(remote.get('agents', set()))} 个, plugins: {len(remote.get('remote_plugin_names', set()))} 个")

    print("[2/4] 采集本地状态...")
    local = gather_local_state()
    print(f"  skills: {len(local['skills'])} 个, agents: {len(local['agents'])} 个, plugins: {len(local['local_plugin_names'])} 个")

    print("[3/4] 分析差异...")
    diff = compute_diff(local, remote)
    has_changes = print_diff(diff)

    if not has_changes:
        print("\n无变化需要同步。")
        return

    print(f"\n[4/4] 开始同步{' (dry-run)' if dry_run else ''}...")

    # Load extensions
    exts = load_all_extensions()
    if exts:
        print(f"  loaded {len(exts)} extensions: {', '.join(m['name'] for _, m in exts)}")

    # Pre-pull hook
    if not dry_run:
        run_hook("pre_pull", user, host, port, local, remote)

    if diff["settings_changed"]:
        remote_settings = remote.get("settings") or {}
        local_path = os.path.join(CLAUDE_DIR, "settings.json")
        if not dry_run:
            merged = merge_settings(local_path, remote_settings, "pull")
            preserve_fields = {"hooks", "PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop", "mcpServers"}
            for field in preserve_fields:
                if field in local.get("settings", {}):
                    merged[field] = local["settings"][field]
            save_merged(local_path, merged)
            print("  settings.json: 已合并 (远程优先，保留本地 hooks/MCP)")
        else:
            print("  settings.json: 将合并 (dry-run)")

    results = pull_from_remote(target, diff, local, remote, dry_run=dry_run)

    if args.history:
        hist_results = pull_history(target, local, remote, dry_run=dry_run)
        results.extend(hist_results)

    print("\n--- 结果 ---")
    for name, cmd, rc in results:
        if rc is None:
            print(f"  {name}: DRY-RUN")
        elif rc == 0:
            print(f"  {name}: OK")
        else:
            print(f"  {name}: FAILED (rc={rc})")

    if not dry_run:
        # Post-pull extension hook
        hook_results = run_hook("post_pull", user, host, port, local, remote, results)
        if hook_results:
            print("\n--- Extension Results ---")
            for ext_name, ext_result in hook_results:
                print(f"  [{ext_name}] {ext_result}")
        print("\n完成。请重启 Claude Code 生效。")


def cmd_status(args):
    """Show detailed diff between local and remote."""
    target = args.target

    print(f"=== cc-sync status: {target} ===\n")

    print("采集本地状态...")
    local = gather_local_state()

    print("采集远程状态 (SSH)...")
    user, host, port = _parse_target(target)
    remote = gather_remote_state(user, host, port)

    print("\n差异分析:")
    diff = compute_diff(local, remote)
    print_diff(diff)


def main():
    parser = argparse.ArgumentParser(
        prog="cc-sync",
        description="Sync Claude Code configs between computers via SSH",
    )
    parser.add_argument("--version", action="version", version=f"cc-sync {VERSION}")
    subparsers = parser.add_subparsers(dest="command", help="Subcommand")

    push_p = subparsers.add_parser("push", help="Push configs to remote")
    push_p.add_argument("target", help="user@host[:port]")
    push_p.add_argument("--dry-run", action="store_true", help="Preview only")
    push_p.add_argument("--history", action="store_true",
                        help="Also sync session history (projects dir)")
    push_p.set_defaults(func=cmd_push)

    pull_p = subparsers.add_parser("pull", help="Pull configs from remote")
    pull_p.add_argument("target", help="user@host[:port]")
    pull_p.add_argument("--dry-run", action="store_true", help="Preview only")
    pull_p.add_argument("--history", action="store_true",
                        help="Also sync session history (projects dir)")
    pull_p.set_defaults(func=cmd_pull)

    status_p = subparsers.add_parser("status", help="Show diff with remote")
    status_p.add_argument("target", help="user@host[:port]")
    status_p.set_defaults(func=cmd_status)

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
