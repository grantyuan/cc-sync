"""Extension loader for cc-sync.

Auto-discovers and loads Python modules from the extensions/ directory.
Each extension module can register hooks that run at various sync lifecycle points.
"""

import importlib.util
import os
import sys

EXTENSIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extensions")

# Valid hook names that extensions can implement
VALID_HOOKS = {"pre_push", "post_push", "pre_pull", "post_pull", "verify"}


def discover_extensions():
    """Find all .py files in the extensions/ directory (excluding __init__.py)."""
    if not os.path.isdir(EXTENSIONS_DIR):
        return []
    exts = []
    for fname in sorted(os.listdir(EXTENSIONS_DIR)):
        if fname.endswith(".py") and not fname.startswith("_"):
            exts.append(os.path.join(EXTENSIONS_DIR, fname))
    return exts


def load_extension(filepath):
    """Load a single extension module from file path.

    Returns the module, or None on failure.
    """
    name = os.path.splitext(os.path.basename(filepath))[0]
    try:
        spec = importlib.util.spec_from_file_location(f"ccsync_ext_{name}", filepath)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Validate it has register()
        if not hasattr(mod, "register"):
            print(f"  WARNING: extension {name} missing register(), skipping")
            return None
        meta = mod.register()
        if not isinstance(meta, dict) or "name" not in meta:
            print(f"  WARNING: extension {name} register() must return dict with 'name', skipping")
            return None
        return mod
    except Exception as e:
        print(f"  WARNING: failed to load extension {name}: {e}")
        return None


def load_all_extensions():
    """Load all valid extensions. Returns list of (module, metadata) tuples."""
    loaded = []
    for path in discover_extensions():
        mod = load_extension(path)
        if mod:
            meta = mod.register()
            loaded.append((mod, meta))
    return loaded


def run_hook(hook_name, *args, **kwargs):
    """Run a named hook across all loaded extensions.

    Args:
        hook_name: One of VALID_HOOKS (pre_push, post_push, etc.)
        *args, **kwargs: Passed through to the extension hook function.

    Returns:
        List of (ext_name, result) tuples from extensions that implemented the hook.
    """
    if hook_name not in VALID_HOOKS:
        return []
    results = []
    for mod, meta in load_all_extensions():
        hook_fn = getattr(mod, hook_name, None)
        if hook_fn and callable(hook_fn):
            try:
                result = hook_fn(*args, **kwargs)
                results.append((meta["name"], result))
            except Exception as e:
                print(f"  WARNING: extension {meta['name']} hook {hook_name} failed: {e}")
    return results
