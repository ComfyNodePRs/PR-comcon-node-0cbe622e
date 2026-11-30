"""
comcon-node/power_tools/node_allowlist.py
=========================================
The node-shipped model allowlist and the download rules the node enforces on
its own.

TRUST ANCHOR. comcon-node/power_tools/allowlist.json
ships inside the comcon-node release. The node refuses any POWERTOOL_DOWNLOAD
whose (name, url, sha256, size_bytes, folder_type) is not EXACTLY one of its
entries. The backend's model_sources table may only narrow this list (disable a
row), never extend it: a compromised backend can at worst ask for a file
already shipped in a reviewed node release. The file is read ONCE per
process; there is no remote update path. Adding a model = a node release.

Fail closed: a missing, unreadable or malformed file, or ANY entry that breaks
the rules below, yields an EMPTY list (every download refused) plus a diag error.

Mirrors (the backend is the master for the shared facts; the node is the
enforcer on the worker):
  * ALLOWED_MODEL_SUFFIXES  == backend/core/allowlist.py ALLOWED_MODEL_SUFFIXES
  * ALLOWED_SOURCE_HOSTS    == backend/core/allowlist.py ALLOWED_MODEL_HOSTS
  * every allowlist.json entry passes backend allowlist.model_source_row_violation
  * model_name_violation (minus the suffix check) == backend
    allowlist.model_file_name_violation (one name corpus through both
    in backend/tests/test_machine_downloads_fable_fixes.py)
  * entry_digest == backend allowlist.node_entry_digest (the node
    reports shipped_entry_digests() in WORKER_HELLO "model_allowlist"; golden
    vector pinned on both sides)
Detector: backend/tests/test_machine_downloads_m5_node_allowlist.py (reads this
file's AST and comcon-node/power_tools/allowlist.json).

REDIRECT_HOST_SUFFIXES is node-only (the backend never fetches): huggingface.co
answers a /resolve/ URL with a 302 to its CDN (us.aws.cdn.hf.co, cdn-lfs*.hf.co,
cas-bridge.xethub.hf.co, ...). A redirect target must be https on a host that
equals one of these suffixes or ends with "." + one of them. Defined ONCE here.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

try:  # package import (normal runtime)
    from .containment import ALLOWED_MODEL_TYPES
except ImportError:  # pragma: no cover - direct script execution
    from containment import ALLOWED_MODEL_TYPES

diag = logging.getLogger("comcon_node.power_tools.node_allowlist")

ALLOWED_MODEL_SUFFIXES = (".safetensors", ".gguf")
ALLOWED_SOURCE_HOSTS = frozenset({"huggingface.co"})
REDIRECT_HOST_SUFFIXES = ("huggingface.co", "hf.co")

DEFAULT_ALLOWLIST_PATH = Path(__file__).resolve().parent / "allowlist.json"

ENTRY_KEYS = frozenset({"name", "url", "sha256", "size_bytes", "folder_type"})

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PINNED_PATH_RE = re.compile(r"^/[^/]+/[^/]+/resolve/[0-9a-f]{40}/([^/]+)$")
# Characters Windows refuses in a file name (":" would also open an NTFS
# alternate data stream), plus control characters (checked separately).
_WINDOWS_ILLEGAL = frozenset('<>:"|?*')
_WINDOWS_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % i for i in range(1, 10)]
    + ["LPT%d" % i for i in range(1, 10)]
)


def model_name_violation(name: object) -> Optional[str]:
    """Deny reason when name is not a bare, safe, allowed model file name."""
    if not isinstance(name, str) or not name or len(name) > 255:
        return "invalid_model_name"
    if "/" in name or "\\" in name or ".." in name or name.startswith("."):
        return "invalid_model_name"
    if any(ord(c) < 32 or ord(c) == 127 or c in _WINDOWS_ILLEGAL for c in name):
        return "invalid_model_name"
    if name != name.strip() or name.endswith("."):
        return "invalid_model_name"
    if name.split(".", 1)[0].strip().upper() in _WINDOWS_RESERVED:
        return "invalid_model_name"
    if not name.lower().endswith(ALLOWED_MODEL_SUFFIXES):
        return "model_file_type_not_allowed"
    return None


def _https_parts(url: object):
    """urlsplit for a whitespace-free https URL without credentials, else None."""
    if not isinstance(url, str) or not url or any(c.isspace() for c in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https":
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return parts, port


def source_url_violation(url: object) -> Optional[str]:
    """Deny reason when url is not an https huggingface.co model-file URL."""
    got = _https_parts(url)
    if got is None:
        return "source_url_not_allowed"
    parts, port = got
    if port is not None:
        return "source_url_not_allowed"
    if (parts.hostname or "") not in ALLOWED_SOURCE_HOSTS:
        return "source_host_not_allowed"
    if not parts.path.lower().endswith(ALLOWED_MODEL_SUFFIXES):
        return "model_file_type_not_allowed"
    return None


def redirect_url_violation(url: object) -> Optional[str]:
    """Deny reason when a redirect target is not https on an allowed HF host."""
    got = _https_parts(url)
    if got is None:
        return "redirect_not_allowed"
    parts, port = got
    if port not in (None, 443):
        return "redirect_not_allowed"
    host = (parts.hostname or "").lower()
    if not any(host == s or host.endswith("." + s) for s in REDIRECT_HOST_SUFFIXES):
        return "redirect_host_not_allowed"
    return None


def entry_violation(entry: object) -> Optional[str]:
    """Deny reason when one allowlist.json entry breaks the download rule."""
    if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
        return "entry_shape"
    reason = model_name_violation(entry["name"]) or source_url_violation(entry["url"])
    if reason:
        return reason
    # Shipped entries are pinned: /<owner>/<repo>/resolve/<40-hex commit>/<name>,
    # so the bytes behind the URL cannot change under the sha256 (a branch name
    # such as "main" is refused), and the URL names the file that lands on disk.
    m = _PINNED_PATH_RE.match(urlsplit(entry["url"]).path)
    if not m or m.group(1) != entry["name"]:
        return "url_not_commit_pinned"
    sha = entry["sha256"]
    if not isinstance(sha, str) or not _SHA256_RE.match(sha):
        return "invalid_sha256"
    size = entry["size_bytes"]
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        return "size_bytes_out_of_range"
    if entry["folder_type"] not in ALLOWED_MODEL_TYPES:
        return "folder_type_not_allowed"
    return None


_cache: dict = {}
_cache_lock = threading.Lock()


def _read(path: Path) -> tuple:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        diag.error("[Comcon] model allowlist missing at %s: every download refused", path)
        return ()
    except Exception:
        diag.exception("[Comcon] model allowlist unreadable at %s: every download refused", path)
        return ()
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, list):
        diag.error("[Comcon] model allowlist has no models list: every download refused")
        return ()
    names = set()
    for i, entry in enumerate(models):
        reason = entry_violation(entry)
        if reason is None and entry["name"].lower() in names:
            reason = "duplicate_name"
        if reason:
            diag.error(
                "[Comcon] model allowlist entry %d invalid (%s): every download refused",
                i, reason,
            )
            return ()
        names.add(entry["name"].lower())
    return tuple(dict(e) for e in models)


def load_node_allowlist(path: Optional[Path] = None) -> tuple:
    """The shipped allowlist entries, read ONCE per path per process."""
    p = Path(path) if path is not None else DEFAULT_ALLOWLIST_PATH
    key = str(p)
    with _cache_lock:
        if key not in _cache:
            _cache[key] = _read(p)
        return _cache[key]


def entry_digest(entry: dict) -> str:
    """sha256 hex over the compact JSON array [name, url, sha256,
    size_bytes, folder_type] of ONE entry (sha lower-cased). MIRROR of the
    backend recipe allowlist.node_entry_digest."""
    import hashlib

    sha = entry.get("sha256")
    sha = sha.lower() if isinstance(sha, str) else sha
    blob = json.dumps(
        [entry.get("name"), entry.get("url"), sha, entry.get("size_bytes"),
         entry.get("folder_type")],
        separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("ascii")).hexdigest()


def shipped_entry_digests(path: Optional[Path] = None) -> list:
    """The sorted digests of the entries this node ships ([] when the file is
    missing or invalid: then every download is refused anyway). Sent in
    WORKER_HELLO as "model_allowlist" so the backend can refuse a target whose
    node did not ship the curated row before the user approves."""
    return sorted(entry_digest(e) for e in load_node_allowlist(path))


def find_entry(entries, *, name, url, sha256, size_bytes, folder_type) -> Optional[dict]:
    """The entry EXACTLY matching all five fields (sha compared lower-case), or None."""
    sha = sha256.lower() if isinstance(sha256, str) else None
    for e in entries:
        if (
            e.get("name") == name
            and e.get("url") == url
            and e.get("sha256") == sha
            and type(e.get("size_bytes")) is type(size_bytes)
            and e.get("size_bytes") == size_bytes
            and e.get("folder_type") == folder_type
        ):
            return e
    return None
