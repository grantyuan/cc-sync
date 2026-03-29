# cc-sync

> Sync Claude Code configs between computers via SSH/rsync.

## Features

- **Bidirectional sync** — push (local → remote) and pull (remote → local)
- **Smart settings merge** — deep merge with machine-specific field preservation (hooks, mcpServers)
- **Plugin sync** — rsync plugin cache/data/marketplaces with path remapping
- **Plugin install detection** — auto-detect bun/npm/setup.sh requirements and run on remote
- **Path fixing** — automatically remap home paths between machines (installed_plugins.json, known_marketplaces.json)
- **Directory-source filtering** — filter marketplaces pointing outside `~/.claude/` that won't exist on remote
- **History sync** — sync session history with project-path remapping (`--history` flag)
- **Pre-sync analysis** — gather remote state via SSH, compute diff, show changes before executing
- **Post-sync verification** — check for stale paths and broken plugins on remote
- **Dry-run mode** — preview all changes without executing

## Requirements

- Python 3.6+
- rsync
- SSH access to target machine

## Installation

```bash
# Clone and run directly
cd ~/work
git clone https://github.com/grantyuan/cc-sync.git
cd cc-sync

# Or copy the three files: cc_sync.py, sync.py, merge.py
```

## Usage

```bash
cd ~/work/cc-sync

# Push all configs to remote
python cc_sync.py push user@host[:port]

# Push with session history
python cc_sync.py push user@host:port --history

# Pull all configs from remote
python cc_sync.py pull user@host:port

# Preview only (no changes)
python cc_sync.py push user@host:port --dry-run

# Check diff with remote
python cc_sync.py status user@host:port
```

## What Gets Synced

| Item | Push | Pull | Notes |
|------|------|------|-------|
| `settings.json` | Smart merge | Smart merge | Preserves hooks, mcpServers |
| `skills/` | rsync | rsync | Full directory sync |
| `agents/` | rsync | rsync | Full directory sync |
| `plugins/cache/` | rsync | rsync | Plugin files |
| `plugins/data/` | rsync | rsync | Plugin data |
| `plugins/marketplaces/` | rsync | rsync | Marketplace definitions |
| `installed_plugins.json` | Path-fixed write | Path-fixed write | Remaps home paths |
| `known_marketplaces.json` | Path-fixed + filtered | Path-fixed | Filters directory-source, remaps paths |
| `blocklist.json` | rsync | rsync | |
| Session history | rsync + remap | rsync + remap | `--history` flag, remaps project dir names |

## Path Remapping

When home directories differ between machines (e.g., `/Users/you` on Mac vs `/home/user` on Linux):

- All `installPath` fields in `installed_plugins.json` are remapped
- All `installLocation`/`source.path` in `known_marketplaces.json` are remapped
- Project directory names in `~/.claude/projects/` are remapped for history sync
- Directory-source marketplaces pointing outside `~/.claude/` are filtered out during push

## Smart Merge (settings.json)

- **Deep merge**: `env`, `permissions` — union of both sides
- **Priority overwrite**: `model`, `language`, `defaultMode` — source side wins
- **Skip/preserve**: `hooks`, `mcpServers`, `enabledPlugins`, `extraKnownMarketplaces` — machine-specific, not synced

## Backups

All modified files are backed up to `~/.claude/backups/cc-sync/` with timestamps.

## License

MIT
