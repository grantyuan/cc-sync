---
name: cc-sync
description: |
  Sync Claude Code configs (settings, skills, plugins, agents, history) between
  computers via SSH. Triggers when user says "sync config", "push/pull config",
  "sync history", or mentions syncing to a remote machine.
  Includes post-sync verification and iterative code improvement.

triggers:
  - "同步配置到/从..." (sync config to/from...)
  - "推送配置到..." (push config to...)
  - "拉取远程配置" (pull remote config from...)
  - "sync config to/from..."
  - Any mention of syncing Claude Code settings/skills/plugins between machines
  - "同步历史" or "sync history to..." (also sync session records)
  - Mention of a target in user@host format with sync intent
  - Post-sync verification failures trigger code improvement loop
  - (continuously improve sync.py and cc_sync.py to handle uncovered issues)
  - (any mention of "验证失败" or "验证错误" or "插件加载失败" after sync)
  should be treated as a code improvement task)
---

# cc-sync: Claude Code Config Sync (v0.4.0)

Sync Claude Code settings, skills, plugins, agents, session history between two computers via SSH. Includes post-sync verification with automatic code improvement.

## Installation

```bash
# Clone from GitHub
git clone git@github.com:grantyuan/cc-sync.git ~/work/cc-sync

# Verify
cd ~/work/cc-sync && python cc_sync.py --version

# Optional: add alias to shell
echo 'alias cc-sync="python ~/work/cc-sync/cc_sync.py"' >> ~/.zshrc
source ~/.zshrc
```

## Tool Location

The tool lives where you cloned it (e.g. `~/work/cc-sync/`). All commands must be run from that directory.

## Commands

```
push      Push local configs to remote
pull      Pull remote configs to local
status    Show diff between local and remote
--history Also sync session history (projects dir)
--dry-run Preview only, don't execute
```

## How to Parse User Input

### Direction
"同步到", "推送到", "push", "同步配置到" → push
"拉取", "从远程同步", "pull", "从...拉取" → pull
If direction is ambiguous, default to push.

### Target
Parse user@host[:port] from the message. Examples:
"同步到 myserver" → ask for full target.

### Scope
"配置", "设置" → sync settings, skills, plugins, agents
"历史", "session", "会话" → also sync session history with --history flag
Specific items → sync only those items

### Verification
After sync, run verification to check for issues.

### Code Improvement
If verification finds issues, update sync.py / cc_sync.py to fix them. Common issues:
- Stale local-home paths in remote JSON configs
- Missing plugin cache files on remote
- Directory-source marketplaces pointing outside ~/.claude/
- bun/npm PATH issues for remote install scripts
- Settings merge corrupting hooks/MCP configs

## Workflow

1. Parse target and direction from user's request.
2. Run the appropriate cc-sync command:
```bash
cd ~/work/cc-sync

# Push all configs
python cc_sync.py push user@host:port

# Push with session history
python cc_sync.py push user@host:port --history

# Pull all configs
python cc_sync.py pull user@host:port

# Preview only (no changes made)
python cc_sync.py push user@host:port --dry-run

# Status check
python cc_sync.py status user@host:port
```
3. **After push**: Run verification step (see below).
4. **If verification finds issues**: Read the current sync.py and cc_sync.py, analyze the root cause, and fix the code to prevent future occurrences.

**Extension loading**: Any `.py` file placed in the `extensions/` folder is auto-loaded at startup. When you discover new sync issues during verification, create a fix module in `extensions/` with a `register()` function. The main code calls all `register()` hooks during push/pull. This keeps improvements separate from core logic.

## Verification Checklist

After a push sync completes, check the following on the remote machine:

```bash
# 1. Check for stale source-machine home paths in remote JSON configs
# Replace LOCAL_HOME with your actual local home path
ssh <target> 'grep -r "LOCAL_HOME" ~/.claude/settings.json ~/.claude/plugins/*.json 2>/dev/null'

# 2. Check plugin cache directories exist
ssh <target> 'ls ~/.claude/plugins/cache/ 2>/dev/null'

# 3. Verify installed_plugins.json has no broken references
ssh <target> 'python3 -c "
import json,sys,os
d=json.load(open(os.path.expanduser(\"~/.claude/plugins/installed_plugins.json\")))
broken=[n for n,e in d[\"plugins\"].items() if not any(os.path.isdir(x[\"installPath\"]) for x in e)]
print(f\"Broken: {n}\")"'

# 4. Verify known_marketplaces.json has no stale paths
ssh <target> 'grep "LOCAL_HOME" ~/.claude/plugins/known_marketplaces.json 2>/dev/null'
```

## Code Improvement Protocol

When verification fails (stale paths, broken plugins, missing files):

1. **Read sync.py** — understand the current push/pull flow
2. **Identify the gap** — what step missed the path fix / filtering / verification
3. **Fix the code** — either update sync.py/cc_sync.py directly, or create an extension module in `extensions/`
4. **Test** — run `--dry-run` to verify the fix works
5. **Re-sync** — push again and re-verify

### Creating Extensions

Place fix modules in `extensions/` with this structure:

```python
"""Extension: fix for <issue description>."""
from sync import _ssh_exec

def register():
    """Called at load time. Returns metadata dict."""
    return {
        "name": "fix-stale-paths",
        "hooks": ["post_push"],
    }

def post_push(user, host, port, local_state, remote_state, results):
    """Hook called after push completes."""
    # Fix logic here
    pass
```

Available hooks: `pre_push`, `post_push`, `pre_pull`, `post_pull`, `verify`

## Important Notes

- Always `cd` to the cc-sync directory before running the tool
- For first-time sync, use `--dry-run` first to preview what will happen
- The tool handles symlink resolution automatically (copies actual files via --copy-links)
- Settings are smart-merged (not just overwritten), preserving machine-specific configs (hooks, mcpServers)
- Backups are saved to `~/.claude/backups/cc-sync/`
- After pull, restart Claude Code for changes to take effect
- known_marketplaces.json is written with path fixing and directory-source filtering (not just rsynced raw)
- installed_plugins.json is written with path fixing and local-cache-only plugin filtering
- Post-sync verification checks for stale paths and broken plugins on remote
- Extensions in `extensions/` folder are auto-loaded — use them for incremental improvements
