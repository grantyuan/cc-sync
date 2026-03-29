"""JSON smart merge for Claude Code settings."""

import json
import os
import shutil
from datetime import datetime

BACKUP_DIR = os.path.expanduser("~/.claude/backups/cc-sync")


def _deep_merge(base: dict, override: dict) -> dict:
    """Deep merge override into base. Override values take priority."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        elif key in result and isinstance(result[key], list) and isinstance(value, list):
            merged = result[key] + value
            seen = set()
            deduped = []
            for item in merged:
                ident = json.dumps(item, sort_keys=True) if isinstance(item, (dict, list)) else item
                if ident not in seen:
                    seen.add(ident)
                    deduped.append(item)
            result[key] = deduped
        else:
            result[key] = value
    return result


def _backup_file(path: str) -> None:
    """Backup a file to the backup directory."""
    if not os.path.exists(path):
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    basename = os.path.basename(path)
    dest = os.path.join(BACKUP_DIR, f"{basename}.{timestamp}")
    shutil.copy2(path, dest)


def merge_settings(local_path: str, remote_data: dict, direction: str) -> dict:
    """Merge local and remote settings.json.

    Args:
        local_path: Path to local settings.json
        remote_data: Parsed remote settings.json content
        direction: 'push' (local priority) or 'pull' (remote priority)
    """
    local_data = {}
    if os.path.exists(local_path):
        with open(local_path, "r", encoding="utf-8") as f:
            local_data = json.load(f)

    if direction == "push":
        base, override = remote_data, local_data
    else:
        base, override = local_data, remote_data

    # Fields that use deep merge + list union
    deep_merge_fields = {
        "env", "permissions",
    }

    # Fields where the priority side overwrites entirely
    overwrite_fields = {
        "model", "language", "defaultMode",
        "skipDangerousModePermissionPrompt", "teammateMode",
    }

    # Fields to SKIP during merge (machine-specific, don't sync these)
    skip_fields = {
        "hooks", "PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop",
        "mcpServers", "enabledPlugins", "extraKnownMarketplaces",
    }

    result = {}
    all_keys = set(local_data.keys()) | set(remote_data.keys())

    for key in all_keys:
        local_val = local_data.get(key)
        remote_val = remote_data.get(key)

        if key in skip_fields:
            # Keep priority side's value, don't merge machine-specific configs
            result[key] = override.get(key, base.get(key))
        elif key in deep_merge_fields:
            if local_val is None:
                result[key] = remote_val
            elif remote_val is None:
                result[key] = local_val
            elif isinstance(local_val, dict) and isinstance(remote_val, dict):
                result[key] = _deep_merge(local_val, remote_val)
                if direction == "push":
                    result[key] = _deep_merge(result[key], local_val)
                else:
                    result[key] = _deep_merge(result[key], remote_val)
            else:
                result[key] = override.get(key, base.get(key))
        elif key in overwrite_fields:
            result[key] = override.get(key, base.get(key))
        else:
            result[key] = override.get(key, base.get(key))

    return result


def save_merged(local_path: str, merged: dict) -> None:
    """Backup original and save merged result."""
    _backup_file(local_path)
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    with open(local_path, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
        f.write("\n")
