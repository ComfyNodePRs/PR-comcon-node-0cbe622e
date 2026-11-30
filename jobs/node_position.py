"""Node position ("<label> - node N of M") for a Comcon-queued prompt.

The monitor thread in
jobs/pipeline.py already listens to ComfyUI's /ws for the prompt it queued and
turns each ``progress`` event into the step POST (/api/worker/job/{id}/progress).
That channel is THE master of live execution progress for a Comcon job: it runs
in the node's Python process, keyed on the backend job id the node itself
dispatched, with no browser tab needed.

There is no second channel through a ComfyUI browser tab: with no tab open on
the worker (the normal case: the user works in comcon.run, not in ComfyUI) the
label would never appear. This module derives the three fields from the
``executing`` events the monitor already sees and the API-format prompt the
node already queued, and they ride the existing step POST.

Pure: no I/O, no ComfyUI import, so it is unit-tested directly.
"""

from __future__ import annotations

from typing import Optional

# Labels come from the user's workflow (node titles). Bound what we forward.
NODE_LABEL_MAX_LEN = 120

# A model
# loader is the slow, no-step phase users mistake for a stall, so it is named
# honestly "Loading model". Classified by the REAL class_type, never the
# user-editable title.
MODEL_LOADER_LABEL = "Loading model"
MODEL_LOADER_CLASS_TYPES = frozenset({
    "CheckpointLoaderSimple",
    "CheckpointLoader",
    "unCLIPCheckpointLoader",
    "UNETLoader",
    "CLIPLoader",
    "DualCLIPLoader",
    "TripleCLIPLoader",
    "VAELoader",
    "LoraLoader",
    "LoraLoaderModelOnly",
    "ControlNetLoader",
    "UpscaleModelLoader",
})


def _label_for(entry: object, node_id: str) -> str:
    if isinstance(entry, dict):
        if entry.get("class_type") in MODEL_LOADER_CLASS_TYPES:
            return MODEL_LOADER_LABEL
        meta = entry.get("_meta")
        if isinstance(meta, dict):
            title = meta.get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()[:NODE_LABEL_MAX_LEN]
        cls = entry.get("class_type")
        if isinstance(cls, str) and cls.strip():
            return cls.strip()[:NODE_LABEL_MAX_LEN]
    return str(node_id)[:NODE_LABEL_MAX_LEN]


class NodePositionTracker:
    """Ordinal of the node ComfyUI is executing for ONE prompt run.

    ``node_total`` is the number of nodes in the API-format prompt the node
    queued. ``node_index`` is 1-based and advances once per DISTINCT node that
    ComfyUI reports executing (cached nodes are never reported, so a run may
    finish below ``node_total`` -- that is the honest count of executed nodes).
    """

    def __init__(self, workflow: Optional[dict]):
        self._workflow = workflow if isinstance(workflow, dict) else {}
        self.node_total = sum(
            1 for v in self._workflow.values()
            if isinstance(v, dict) and "class_type" in v
        )
        self.node_index = 0
        self.node_label = ""
        self._current: Optional[str] = None

    def on_executing(self, node_id: object) -> bool:
        """Record an ``executing`` (or node-bearing ``progress``) event.

        Returns True when the executing node CHANGED (a new position to report).
        A None node id is ComfyUI's end-of-run marker: nothing to report.
        """
        if node_id is None:
            self._current = None
            return False
        nid = str(node_id)
        if nid == self._current:
            return False
        self._current = nid
        self.node_index += 1
        self.node_label = _label_for(self._workflow.get(nid), nid)
        return True

    def fields(self) -> dict:
        """The node-position fields for the progress POST, or {} before the first node."""
        if self.node_index <= 0 or self.node_total <= 0:
            return {}
        return {
            "node_index": self.node_index,
            "node_total": max(self.node_total, self.node_index),
            "node_label": self.node_label,
        }
