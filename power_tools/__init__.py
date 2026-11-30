"""
comcon-node/power_tools/
========================
comcon-node power-tools foundation.

Safe substrate for machine mutation: a per-folder free-disk probe and a
fail-closed containment-zone write-path resolver; the download logic is built
on top of it.
"""
from .disk import free_disk_by_folder
from .containment import resolve_model_write_path, ContainmentError

__all__ = ["free_disk_by_folder", "resolve_model_write_path", "ContainmentError"]
