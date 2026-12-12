"""Shared local filesystem capacity decisions; no Web or job DB dependency."""

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import shutil


@dataclass(frozen=True)
class CapacityPolicy:
    warning_bytes: int = 5 * 1024**3
    warning_percent: float = 10
    hold_bytes: int = 1024**3
    hold_percent: float = 2
    critical_bytes: int = 256 * 1024**2
    warning_inode_percent: float = 5
    hold_inode_percent: float = 1


DEFAULT = CapacityPolicy()


def inspect_capacity(path, additional_bytes=0, policy=DEFAULT):
    if type(additional_bytes) is not int or additional_bytes < 0:
        raise ValueError("additional_bytes must be a non-negative integer")
    result = {
        "status": "unknown",
        "additional_bytes": additional_bytes,
        "policy": asdict(policy),
        "total_bytes": None,
        "available_bytes": None,
        "available_percent": None,
        "inode_available_percent": None,
        "hold_reserve_bytes": None,
        "shortfall_bytes": None,
    }
    try:
        path = Path(path)
        if hasattr(os, "statvfs"):
            info = os.statvfs(path)
            total = info.f_blocks * info.f_frsize
            available = info.f_bavail * info.f_frsize
            inode_percent = 100 * info.f_favail / info.f_files if info.f_files else None
            readonly = bool(getattr(info, "f_flag", 0) & getattr(os, "ST_RDONLY", 1))
        else:
            total, _, available = shutil.disk_usage(path)
            inode_percent, readonly = None, False
        if total <= 0 or available < 0:
            return result
    except OSError:
        return result
    return capacity_from_sample(total_bytes=total,available_bytes=available,inode_available_percent=inode_percent,
                                readonly=readonly,additional_bytes=additional_bytes,policy=policy)


def capacity_from_sample(*,total_bytes,available_bytes,inode_available_percent,readonly,additional_bytes=0,policy=DEFAULT):
    """Use the same reserve decision for a validated local or remote sample."""
    import math
    if type(additional_bytes) is not int or additional_bytes<0:
        raise ValueError("additional_bytes must be a non-negative integer")
    result=dict(status="unknown",additional_bytes=additional_bytes,policy=asdict(policy),total_bytes=None,
                available_bytes=None,available_percent=None,inode_available_percent=None,hold_reserve_bytes=None,shortfall_bytes=None)
    if (type(total_bytes) is not int or total_bytes<=0 or type(available_bytes) is not int
            or not 0<=available_bytes<=total_bytes or type(readonly) is not bool
            or inode_available_percent is not None and (type(inode_available_percent) not in (int,float)
                or not math.isfinite(inode_available_percent) or not 0<=inode_available_percent<=100)):
        return result
    total,available,inode_percent=total_bytes,available_bytes,inode_available_percent
    percent = 100 * available / total
    reserve = max(policy.hold_bytes, int(total * policy.hold_percent / 100))
    status = "ok"
    if (
        available <= policy.warning_bytes
        or percent <= policy.warning_percent
        or inode_percent is not None
        and inode_percent <= policy.warning_inode_percent
    ):
        status = "warning"
    if available - additional_bytes <= reserve or (
        inode_percent is not None and inode_percent <= policy.hold_inode_percent
    ):
        status = "hold"
    if available <= policy.critical_bytes:
        status = "critical"
    if readonly:
        status = "read_only"
    return {
        **result,
        "status": status,
        "total_bytes": total,
        "available_bytes": available,
        "available_percent": percent,
        "inode_available_percent": inode_percent,
        "hold_reserve_bytes": reserve,
        "shortfall_bytes": max(0, reserve + additional_bytes - available + 1),
    }
