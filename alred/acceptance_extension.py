"""Optional, installation-owned site acceptance rules for a source deployment."""
from __future__ import annotations

from importlib.machinery import SourceFileLoader
from pathlib import Path
import sys

# Only this fixed sibling of the source package is a trusted extension location.
# Neither Project files, environment variables nor the working directory select it.
ROOT = Path(__file__).resolve().parent.parent / "private-extensions" / "acceptance"


def installed():
    marker = ROOT / "extension-v1"
    return not getattr(sys, "frozen", False) and marker.resolve() == marker and marker.is_file()


def load_private(name):
    """Load a provisioned implementation under its original Python module name."""
    if not installed():
        return False
    module = sys.modules[name]
    canonical = module.__spec__.name
    parts = canonical.split(".")
    if parts[:-1] not in (["alred"], ["alred", "webui"], ["alred", "health"]) or not parts[-1].startswith("lab_"):
        raise ImportError("invalid acceptance extension module")
    path = ROOT.joinpath(*parts).with_suffix(".py")
    if path.resolve() != path or not path.is_file():
        raise ImportError("incomplete site acceptance extension: " + canonical)
    SourceFileLoader(name, str(path)).exec_module(module)
    return True


def unavailable(*args, **kwargs):
    from .desired_state import fail

    fail("この作業には非公開のラボ受入拡張と固定した証跡が必要です。", "DESIRED_INCOMPLETE")


def private_pins(names):
    return any(name.startswith(("ds05a_", "ds07_")) or name == "residual_fixture" for name in names)


def stage_present(root):
    path = root / "lab-stage"
    return path.exists() or path.is_symlink()


def require_ordinary(root, plan=None):
    if stage_present(root) or (plan is not None and private_pins(plan.get("artifacts", {}).get("approval_artifacts", {}))):
        unavailable()
