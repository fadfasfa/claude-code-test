"""Adopt only newer verified bundle roles while the installed runtime is stopped."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import shutil
import stat
from tempfile import NamedTemporaryFile

from hextech.modules.data.catalog.versioned import sha256_file
from hextech.modules.data.generation import DataSnapshotClient
from hextech.modules.data.generation.release_store import (
    catalog_paths, checked_file, closure, closure_paths, independent_roots, read_head, update_head,
)
from tooling.build.recognition_contract import recognition_catalog_view


def role_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("role timestamp requires timezone")
    return parsed


def _copy_verified_file(source: Path, target: Path, relative: Path) -> None:
    origin = checked_file(source, relative)
    destination = target / relative
    digest, size = sha256_file(origin), origin.stat().st_size
    for path in (destination, *destination.parents):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("deployment closure refuses reparse paths")
    if destination.exists():
        checked_file(target, relative, digest=digest, size=size)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=destination.parent, prefix=".deploy-seed-", delete=False) as output:
            temporary = Path(output.name)
            with origin.open("rb") as input_file:
                shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
        checked_file(target, temporary.relative_to(target), digest=digest, size=size)
        if os.name == "nt":
            # Windows rename is exclusive when the destination already exists.
            os.rename(temporary, destination)
        elif not destination.exists():
            os.replace(temporary, destination)
        else:
            checked_file(target, relative, digest=digest, size=size)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def adopt_verified_bundle_roles(seed_runtime: Path, target_runtime: Path) -> tuple[bool, bool]:
    """Adopt newer statistics and recognition in one v4 head replacement."""
    if not (target_runtime / "snapshots/current.v4.json").exists():
        return False, False
    source, target = independent_roots(seed_runtime, target_runtime)
    source_snapshots, target_snapshots = source / "snapshots", target / "snapshots"
    for runtime in (source, target):
        checked_file(runtime, "snapshots/current.v4.json")
    source_head, target_head = (read_head(path) for path in (source_snapshots, target_snapshots))
    source_view = DataSnapshotClient(source_snapshots).open_generation(source_head["current_generation_id"])
    target_view = DataSnapshotClient(target_snapshots).open_generation(target_head["current_generation_id"])
    source_catalog, *_ = closure(source, source_view.manifest)
    target_catalog, *_ = closure(target, target_view.manifest)
    source_stats = tuple(map(role_timestamp, (source_view.manifest.created_at, source_catalog.manifest.created_at)))
    target_stats = tuple(map(role_timestamp, (target_view.manifest.created_at, target_catalog.manifest.created_at)))
    newer_stats = all(current <= seed for current, seed in zip(target_stats, source_stats, strict=True))
    if not newer_stats and any(current < seed for current, seed in zip(target_stats, source_stats, strict=True)):
        raise ValueError("runtime and bundle statistics release/Catalog chronology disagree")
    adopt_stats = newer_stats and source_stats != target_stats
    source_recognition = recognition_catalog_view(source, source_head)
    target_recognition = recognition_catalog_view(target, target_head)
    adopt_recognition = role_timestamp(target_recognition.manifest.created_at) < role_timestamp(source_recognition.manifest.created_at)

    if not (adopt_stats or adopt_recognition):
        return False, False
    paths = set()
    if adopt_stats:
        paths.update(closure_paths(source, source_view.manifest))
        paths.add(Path("snapshots/generations") / source_view.manifest.generation_id / "manifest.json")
    if adopt_recognition:
        paths.update(catalog_paths(source, source_head["recognition_catalog"]))
    for relative in sorted(paths):
        _copy_verified_file(source, target, relative)

    if adopt_stats:
        adopted = DataSnapshotClient(target_snapshots).open_generation(source_view.manifest.generation_id)
        closure(target, adopted.manifest)
    if adopt_recognition:
        catalog_paths(target, source_head["recognition_catalog"])
    if read_head(target_snapshots) != target_head:
        raise ValueError("runtime release head changed during deployment")
    update_head(target_snapshots,
                current_generation_id=source_view.manifest.generation_id if adopt_stats else None,
                recognition_catalog=source_head["recognition_catalog"] if adopt_recognition else None)
    return adopt_stats, adopt_recognition
