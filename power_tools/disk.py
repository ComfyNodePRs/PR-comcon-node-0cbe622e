"""
comcon-node/power_tools/disk.py
===============================
Per-folder free-disk probe.

free_disk_by_folder() reports free space in MB for each ComfyUI model folder
type, resolved through the existing ``folder_paths`` API plus stdlib
``shutil.disk_usage`` (NO new dependency). It mirrors the probe already used by
core/telemetry.py so the power-tools view of free space agrees with telemetry.
Missing folder_paths, or a folder type with no existing directory, yields a null
for that type rather than a fabricated zero, so a caller can tell "unknown" from
"empty".
"""
from __future__ import annotations

import os
import shutil
from typing import Optional

# ComfyUI model folder types probed for free space. Kept in sync with the set in
# core/telemetry.py _compute_free_disk_mb_by_folder and with
# power_tools/containment.ALLOWED_MODEL_TYPES.
MODEL_FOLDER_TYPES = (
    "checkpoints", "loras", "vae", "controlnet", "clip",
    "clip_vision", "unet", "diffusion_models", "embeddings",
    "upscale_models", "gguf",
)


def _free_mb(path: str) -> Optional[int]:
    """Free space in whole MB for the filesystem holding path, or None."""
    try:
        if not path or not os.path.isdir(path):
            return None
        return int(shutil.disk_usage(path).free / (1024 * 1024))
    except Exception:
        return None


def free_disk_by_folder() -> dict:
    """Return {model_type: free_mb_or_None} for every known model folder type.

    Best-effort and fail-soft: when folder_paths is unavailable every type maps
    to None; when a specific type has no existing directory it maps to None. A
    present value is the free MB on the filesystem backing the first existing
    directory registered for that type.
    """
    try:
        import folder_paths
    except Exception:
        return {ftype: None for ftype in MODEL_FOLDER_TYPES}

    result: dict = {}
    for ftype in MODEL_FOLDER_TYPES:
        free_mb: Optional[int] = None
        try:
            paths = folder_paths.get_folder_paths(ftype)
        except Exception:
            paths = None
        for p in paths or ():
            probed = _free_mb(p)
            if probed is not None:
                free_mb = probed
                break  # first existing path for this type is representative
        result[ftype] = free_mb
    return result
