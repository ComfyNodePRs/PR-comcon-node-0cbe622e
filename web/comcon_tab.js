/**
 * comcon_tab.js - the ONE ComfyUI workflow tab Comcon owns per page.
 *
 * Loading into whatever tab is active (`loadGraphData(graph, true, true,
 * store.activeWorkflow)`) would overwrite the user's own tab, and with no active
 * workflow yet (a page that had just opened) ComfyUI's afterLoadNewGraph(null)
 * mints a fresh "Unsaved Workflow (N)" temporary, so tabs pile up.
 * Comcon must NEVER overwrite a user's work.
 *
 * Ownership is PROVEN BY THE GRAPH ITSELF, never by in-memory flags or by ComfyUI's isModified bit.
 * When Comcon loads a graph into its tab it stamps the root graph:
 *
 *     graph.extra.comcon_preview = { owner: "comcon", tab: <workflow path>,
 *                                    content_hash: <graphContentHash(graph)>,
 *                                    load: <id of this Comcon load> }
 *
 * (`load` is kept by a normalisation re-stamp and replaced by the next load:
 * comconLoadLineage, used by comcon_sync.js's push gate so a low-resolution
 * capture never replaces the hi-res one of the same load.)
 *
 * computed AFTER the load from `rootGraph.serialize()` - the same serializer
 * ComfyUI's changeTracker, drafts and save use. A tab is Comcon's (reusable,
 * adoptable, may be marked clean) ONLY IF ALL hold:
 *   1. it is still temporary      (Save / Save As makes it persisted: theirs),
 *   2. its name still matches "Comcon preview[ (N)].json" (a rename: theirs),
 *   3. the stamp is there, owner "comcon", and stamp.tab is THIS tab's path
 *      (a Duplicate of our tab copies the stamp but gets another path: theirs),
 *   4. its CURRENT content hashes to stamp.content_hash (any edit: theirs),
 *   5. no change is in progress (changeTracker.changeCount > 0 = a drag or an
 *      edit mid-gesture: theirs for this decision).
 * Otherwise the tab belongs to the user: never loaded into, never marked
 * clean, never closed; the next load creates a new Comcon tab.
 *
 * Why the graph and not a flag: ComfyUI 1.42.x keeps the SAME ComfyWorkflow
 * object across Save and rename (a memory "ours" ref survives both), and on a
 * page reload restoreWorkflowTabsState() rebuilds every temporary tab from its
 * draft with createTemporary(name, draft) -> initialState = draft, so
 * isModified is FALSE even when the draft holds the user's edits (and every
 * in-memory flag is gone). The stamp travels inside the graph - in the draft,
 * across the reload, into a save - and the hash says whether the content is
 * still exactly what Comcon put there.
 *
 * What counts as an edit (the hash input) mirrors ComfyUI's own
 * ChangeTracker.graphEqual (identical in 1.42.8 and 1.42.15): nodes, links,
 * floatingLinks, reroutes, groups, definitions, subgraphs, and extra MINUS
 * `ds`. Deliberately excluded:
 *   - extra.ds (canvas pan offset + zoom scale): view state, not content -
 *     ComfyUI does not call it a modification either; our own fit-to-view and
 *     the user panning / zooming the preview never make the tab "theirs";
 *   - extra.comcon_preview (the stamp itself);
 *   - top-level id / revision / version / last_node_id / last_link_id / state:
 *     bookkeeping graphEqual also ignores;
 *   - selection: not part of serialize() at all.
 * Arrays are hashed in order (graphEqual compares a few inner arrays as sets);
 * a pure reorder therefore reads as an edit - the safe direction (a new tab),
 * never an overwrite.
 *
 * Post-load normalisation vs a user edit (seen on a 453-node workflow):
 * after loadGraphData, the on-screen draws recompute node sizes (e.g. 140 ->
 * 38 wide) and extensions add extra keys (use_everywhere's extra.ue_links),
 * asynchronously, so the content drifts from the load-time stamp WITHOUT
 * anyone touching it. A user cannot edit a tab without input while that tab is
 * active, so the page counts trusted user input (pointer / key / paste / drop /
 * input) PER ACTIVE TAB (installUserInputWatch). Within this page's life a
 * content drift on a Comcon tab that received NO user input since its stamp is
 * normalisation ("drift"): still Comcon's, and settleComconTab() re-stamps the
 * settled content after the fit + capture. A drift after ANY user input in that
 * tab is the user's edit: theirs. After a reload there is no input record, so
 * adoption needs the strict hash match (the draft ComfyUI persisted).
 *
 * API surface (read from both installed bundles, not assumed): ComfyUI
 * 0.18.1 = comfyui_frontend_package 1.42.8, ComfyUI 0.20.1 = 1.42.15. The
 * store is `app.extensionManager.workflow` (activeWorkflow, openWorkflows,
 * isOpen, isActive, createNewTemporary). ComfyWorkflow: path, key,
 * isTemporary (size === -1), isModified, content (JSON string; the only state
 * of a restored tab that has not been opened yet: changeTracker null),
 * activeState (= changeTracker.activeState), changeTracker {activeState,
 * initialState, changeCount, checkState, reset(state)}. app.rootGraph is the
 * root LGraph (app.graph may be a subgraph the user entered).
 * Feature-detected per call; a frontend without the store API gets a plain
 * single-canvas load (still stamped, so the Layer-3 push can prove it).
 *
 * Import-free (no ComfyUI `app`) so node --test can drive it with a mock that
 * models ComfyUI's real restore / save / rename semantics
 * (tests/comcon_tab.test.mjs).
 */

import { comconLog } from "./comcon_log.js";

export const COMCON_TAB_NAME = "Comcon preview";
export const COMCON_TAB_FILENAME = `${COMCON_TAB_NAME}.json`;
export const COMCON_STAMP_KEY = "comcon_preview";
export const COMCON_OWNER = "comcon";
// "Comcon preview.json" or ComfyUI's unconflicted "Comcon preview (2).json".
const COMCON_TAB_KEY_RE = /^Comcon preview(?: \(\d+\))?\.json$/;
// ChangeTracker.graphEqual's field list (1.42.8 == 1.42.15).
const HASHED_FIELDS = ["nodes", "links", "floatingLinks", "reroutes", "groups", "definitions", "subgraphs"];
const EXTRA_EXCLUDED = new Set(["ds", COMCON_STAMP_KEY]);

// ---------------------------------------------------------------------------
// Trusted user input since a stamp (normalisation vs edit, see header)
// ---------------------------------------------------------------------------

// Input on Comcon's own UI and on page chrome that cannot edit a graph is NOT
// counted - clicking the Comcon panel button / its overlay, the sidebar's icon
// strip or the workflow tab bar during the ~1 s post-capture settle must not
// hand a merely-normalised Comcon tab over to the user (one extra tab per
// load). Everything else still counts
// (canvas, DOM widgets, node library, properties panel, menus, context menus,
// keys with nothing focused): those can edit a graph, and over-counting only
// ever costs an extra tab, never an overwrite. Browser UI (address bar, tab
// strip) raises no page events at all. Selectors read from both bundles
// (1.42.8 / 1.42.15: side-tool-bar-container, workflow-tabs[-container]) and
// comcon_panel.js (#cc-btn, .cc-overlay).
export const NON_GRAPH_INPUT_SELECTOR =
    "#cc-btn, .cc-overlay, .side-tool-bar-container, .workflow-tabs-container, .workflow-tabs";
/** True when the event's target (or any ancestor / shadow host on its path)
 *  is page chrome that cannot edit a graph (see NON_GRAPH_INPUT_SELECTOR). */
export function isNonGraphInput(e) {
    let path = [];
    try { path = e && typeof e.composedPath === "function" ? e.composedPath() : []; } catch (_) { path = []; }
    if ((!path || !path.length) && e && e.target) {
        path = [];
        for (let n = e.target; n; n = n.parentNode || n.host || null) path.push(n);
    }
    for (const n of path || []) {
        if (!n || typeof n.matches !== "function") continue;
        try { if (n.matches(NON_GRAPH_INPUT_SELECTOR)) return true; } catch (_) { /* not an element */ }
    }
    return false;
}

let _inputWatchInstalled = false;
// tab path ("" = no active tab / single canvas) -> trusted user inputs seen
// while that tab was the active one
const _inputSeqByTab = new Map();
// tab path -> its _inputSeqByTab value when Comcon stamped it
const _stampedAtInput = new Map();
function _inputSeq(path) { return _inputSeqByTab.get(path) || 0; }
/** Count trusted user input on the page, attributed to the tab active at that
 *  moment (capture phase, passive). Idempotent. Wheel is not counted: it only
 *  pans / zooms (extra.ds, excluded anyway). */
export function installUserInputWatch(target, getActivePath) {
    if (_inputWatchInstalled || !target || typeof target.addEventListener !== "function") return false;
    const bump = (e) => {
        if (e && e.isTrusted === false) return;
        if (isNonGraphInput(e)) return;
        let path = "";
        try { path = String((getActivePath && getActivePath()) ?? ""); } catch (_) { path = ""; }
        _inputSeqByTab.set(path, _inputSeq(path) + 1);
    };
    for (const t of ["pointerdown", "mousedown", "keydown", "paste", "drop", "input"]) {
        try { target.addEventListener(t, bump, { capture: true, passive: true }); } catch (_) {}
    }
    _inputWatchInstalled = true;
    return true;
}
/** Comcon stamped this tab on this page and no user input reached it since.
 *  `wf` null = the no-tab-API single canvas (key ""). */
function _untouchedSinceStamp(wf) {
    const path = wf ? String(wf.path ?? "") : "";
    return _stampedAtInput.has(path) && _stampedAtInput.get(path) === _inputSeq(path);
}

let _loadSeq = 0;
function _newLoadId() {
    _loadSeq += 1;
    return Date.now().toString(36) + "-" + _loadSeq.toString(36) + "-" + Math.random().toString(36).slice(2, 8);
}

/**
 * The identity of ONE Comcon load of a tab - "<tab path>|<load id>" from the stamp - or null when `graph` carries
 * no Comcon stamp. A drift re-stamp (ComfyUI / extension normalisation, no
 * user input) keeps the load id, so every capture of a still-owned Comcon tab
 * after the load's hi-res capture has the SAME lineage: the same content,
 * normalised. comcon_sync.js never lets a lower-resolution capture of the same
 * lineage replace a higher one under the same workflow_id.
 */
export function comconLoadLineage(graph) {
    const stamp = graph && graph.extra && graph.extra[COMCON_STAMP_KEY];
    if (!stamp || typeof stamp !== "object" || stamp.owner !== COMCON_OWNER) return null;
    if (typeof stamp.load !== "string" || !stamp.load) return null;
    return String(stamp.tab ?? "") + "|" + stamp.load;
}

// ---------------------------------------------------------------------------
// Content hash
// ---------------------------------------------------------------------------

/** JSON with object keys sorted (key order is not content). JSON semantics:
 *  undefined / functions dropped from objects, null in arrays. */
function _canonical(v) {
    if (v === null || typeof v !== "object") {
        if (typeof v === "number") return Number.isFinite(v) ? JSON.stringify(v) : "null";
        if (v === undefined || typeof v === "function" || typeof v === "symbol") return undefined;
        return JSON.stringify(v);
    }
    if (typeof v.toJSON === "function") return _canonical(v.toJSON());
    if (Array.isArray(v)) {
        return "[" + v.map((x) => { const c = _canonical(x); return c === undefined ? "null" : c; }).join(",") + "]";
    }
    const parts = [];
    for (const k of Object.keys(v).sort()) {
        const c = _canonical(v[k]);
        if (c !== undefined) parts.push(JSON.stringify(k) + ":" + c);
    }
    return "{" + parts.join(",") + "}";
}

/** 64-bit (2 x 32) string hash. Synchronous on purpose: crypto.subtle does not
 *  exist on an http:// LAN origin. */
function _hash64(str) {
    let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (let i = 0; i < str.length; i++) {
        const ch = str.charCodeAt(i);
        h1 = Math.imul(h1 ^ ch, 2654435761);
        h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (h2 >>> 0).toString(16).padStart(8, "0") + (h1 >>> 0).toString(16).padStart(8, "0");
}

/** Hash of a serialized graph's CONTENT (see the header for what is in/out). */
export function graphContentHash(graph) {
    if (!graph || typeof graph !== "object") return null;
    const picked = {};
    for (const f of HASHED_FIELDS) picked[f] = graph[f];
    const extra = {};
    if (graph.extra && typeof graph.extra === "object") {
        for (const k of Object.keys(graph.extra)) if (!EXTRA_EXCLUDED.has(k)) extra[k] = graph.extra[k];
    }
    picked.extra = extra;
    return _hash64(_canonical(picked));
}

// ---------------------------------------------------------------------------
// Store helpers
// ---------------------------------------------------------------------------

/** The store API the owned-tab path needs. Returns {ok, reason}. */
export function detectWorkflowTabApi(store) {
    if (!store || typeof store !== "object") return { ok: false, reason: "no-workflow-store" };
    if (typeof store.createNewTemporary !== "function") return { ok: false, reason: "no-createNewTemporary" };
    let open;
    try { open = store.openWorkflows; } catch (_) { open = undefined; }
    if (!open || typeof open[Symbol.iterator] !== "function") return { ok: false, reason: "no-openWorkflows" };
    return { ok: true, reason: "" };
}

function _openList(store) {
    try { return Array.from(store.openWorkflows || []); } catch (_) { return []; }
}

function _isOpen(store, wf) {
    if (!wf) return false;
    try {
        if (typeof store.isOpen === "function") return !!store.isOpen(wf);
    } catch (_) { /* fall through to the list scan */ }
    return _openList(store).some((w) => w === wf || (w && wf.path && w.path === wf.path));
}

function _isActive(store, wf) {
    if (!wf || !store) return false;
    try {
        if (typeof store.isActive === "function") return !!store.isActive(wf);
    } catch (_) { /* fall through */ }
    const aw = store.activeWorkflow;
    return !!aw && (aw === wf || (!!wf.path && aw.path === wf.path));
}

function _keyOf(wf) {
    if (!wf) return "";
    if (typeof wf.key === "string" && wf.key) return wf.key;
    const p = typeof wf.path === "string" ? wf.path : "";
    return p.slice(p.lastIndexOf("/") + 1);
}

function _rootGraph(app) {
    return (app && (app.rootGraph || app.graph)) || null;
}

function _serializeRoot(app) {
    const g = _rootGraph(app);
    if (!g || typeof g.serialize !== "function") return null;
    try { return g.serialize(); } catch (_) { return null; }
}

/** Named like ours AND temporary (necessary, NOT sufficient: see
 *  proveComconOwnership). A saved workflow the user called "Comcon preview" is
 *  persisted (isTemporary false) and is never ours. */
export function isComconTabCandidate(wf) {
    return !!wf && wf.isTemporary !== false && COMCON_TAB_KEY_RE.test(_keyOf(wf));
}

/**
 * The tab's CURRENT serialized graph, read where ComfyUI keeps it:
 *   - active tab: rootGraph.serialize() (live; widget values included), unless
 *     a change is in progress (changeCount > 0) -> {graph: null, "mid-edit"};
 *   - inactive, loaded: changeTracker.activeState (what ComfyUI would restore
 *     and what its drafts hold);
 *   - inactive, never opened since a reload (changeTracker null): the JSON in
 *     `content` (= the draft it was restored from).
 */
export function readTabGraph(app, store, wf) {
    if (!wf) return { graph: null, reason: "no-tab" };
    const ct = wf.changeTracker || null;
    if (_isActive(store, wf)) {
        if (ct && Number(ct.changeCount) > 0) return { graph: null, reason: "mid-edit" };
        const g = _serializeRoot(app);
        return g ? { graph: g, reason: "" } : { graph: null, reason: "no-graph" };
    }
    const state = (ct && ct.activeState) || wf.activeState || null;
    if (state && typeof state === "object") return { graph: state, reason: "" };
    if (typeof wf.content === "string" && wf.content) {
        try { return { graph: JSON.parse(wf.content), reason: "" }; } catch (_) { return { graph: null, reason: "bad-content" }; }
    }
    return { graph: null, reason: "no-graph" };
}

/** Does `graph` carry a valid Comcon stamp for tab path `tabPath` whose hash
 *  still matches its content? (`tabPath` null = the no-tab-API single canvas.) */
export function graphProvesComcon(graph, tabPath) {
    const stamp = graph && graph.extra && graph.extra[COMCON_STAMP_KEY];
    if (!stamp || typeof stamp !== "object" || stamp.owner !== COMCON_OWNER) return { owned: false, reason: "no-stamp" };
    if (typeof stamp.content_hash !== "string" || !stamp.content_hash) return { owned: false, reason: "no-stamp" };
    if ((stamp.tab ?? null) !== (tabPath ?? null)) return { owned: false, reason: "other-tab" };
    if (graphContentHash(graph) !== stamp.content_hash) return { owned: false, reason: "edited" };
    return { owned: true, reason: "" };
}

/**
 * The ownership proof (header rules 1-5). Returns {owned, reason}; reason is
 * one of saved | renamed | mid-edit | no-graph | no-stamp | other-tab | edited.
 */
export function proveComconOwnership(app, store, wf) {
    const { graph, ...proof } = _prove(app, store, wf);
    return proof;
}

/** proveComconOwnership + the graph it read (one serialize per decision). */
function _prove(app, store, wf) {
    if (!wf) return { owned: false, reason: "no-tab", graph: null };
    if (wf.isTemporary === false) return { owned: false, reason: "saved", graph: null };
    if (!COMCON_TAB_KEY_RE.test(_keyOf(wf))) return { owned: false, reason: "renamed", graph: null };
    const { graph, reason } = readTabGraph(app, store, wf);
    if (!graph) return { owned: false, reason, graph: null };
    const proof = graphProvesComcon(graph, wf.path ?? null);
    // Normalisation drift (see header): changed, but no user input reached
    // this tab since Comcon stamped it on this page.
    if (!proof.owned && proof.reason === "edited" && _untouchedSinceStamp(wf)) {
        return { owned: true, reason: "", drifted: true, graph };
    }
    return { ...proof, graph };
}

/**
 * Pick the tab this load goes into. `state.ref` is only a PREFERENCE (the tab
 * we loaded last); it is re-proven every time like any other candidate.
 * @returns {{workflow, mode: "reused"|"adopted"|"created", released, releasedReason}}
 */
export function resolveComconTab(app, store, state) {
    let released = null;
    let releasedReason = "";
    const ref = state.ref;
    if (ref && _isOpen(store, ref)) {
        const proof = proveComconOwnership(app, store, ref);
        if (proof.owned) return { workflow: ref, mode: "reused", released, releasedReason };
        // It is the user's now (saved / renamed / edited): hand it over.
        released = ref;
        releasedReason = proof.reason;
    }
    state.ref = null;
    const adopt = _openList(store).find(
        (w) => w && w !== released && isComconTabCandidate(w) && proveComconOwnership(app, store, w).owned,
    );
    if (adopt) {
        state.ref = adopt;
        return { workflow: adopt, mode: "adopted", released, releasedReason };
    }
    const created = store.createNewTemporary(COMCON_TAB_FILENAME);
    state.ref = created;
    return { workflow: created, mode: "created", released, releasedReason };
}

/**
 * Stamp the graph Comcon just loaded (root graph of the canvas) as Comcon's,
 * bound to tab `wf` (null = no tab API). Call right after loadGraphData, with
 * no await in between, so no user input can land between load and stamp.
 * Returns the content hash.
 */
export function stampComconGraph(app, wf, loadId = null) {
    const root = _rootGraph(app);
    const serialized = _serializeRoot(app);
    if (!root || !serialized) return null;
    const hash = graphContentHash(serialized);
    // A new load gets a new load id; a re-stamp (normalisation drift) keeps the
    // load id of the stamp it refreshes (comconLoadLineage).
    const prev = serialized.extra && serialized.extra[COMCON_STAMP_KEY];
    const keep = prev && typeof prev === "object" && prev.owner === COMCON_OWNER && typeof prev.load === "string" && prev.load
        ? prev.load : null;
    const load = loadId || keep || _newLoadId();
    try {
        if (!root.extra || typeof root.extra !== "object") root.extra = {};
        root.extra[COMCON_STAMP_KEY] = { owner: COMCON_OWNER, tab: wf ? (wf.path ?? null) : null, content_hash: hash, load };
    } catch (_) { return null; }
    const key = wf ? String(wf.path ?? "") : "";
    _stampedAtInput.set(key, _inputSeq(key));
    return hash;
}

/**
 * After the fit + hi-res capture (and a few frames): the graph is settled.
 * Decide whether the tab is still Comcon's and mark it clean, or leave it as
 * the user's.
 *   - proof holds -> clean;
 *   - drifted (changed, NO user input in this tab since the stamp) -> ComfyUI /
 *     extension normalisation: re-stamp the settled content, clean;
 *   - otherwise (user input + change, saved, renamed, mid-gesture) -> theirs:
 *     untouched, false.
 * @returns {boolean} true = still Comcon's (and clean)
 */
export function settleComconTab(app, store, wf) {
    if (!wf) return false;
    const proof = proveComconOwnership(app, store, wf);
    if (!proof.owned) return false;
    if (proof.drifted) {
        if (!_isActive(store, wf) || !stampComconGraph(app, wf)) return false;
    }
    return markComconTabClean(app, store, wf);
}

/**
 * Mark our tab as not modified so ComfyUI never asks "save changes?" for it -
 * ONLY while the ownership proof holds. If the user edited it (during a slow
 * load or capture, or ever since), it is left exactly as it is (modified,
 * theirs) and false is returned.
 * reset(state) makes the current stamped content ComfyUI's initial state
 * (checkState is skipped while a change is in progress; reset(state) makes
 * the result independent of that), and isModified is cleared (ComfyWorkflow.load() sets it when a stale
 * draft existed; reset() alone leaves it).
 */
export function markComconTabClean(app, store, wf) {
    if (!wf) return false;
    if (!proveComconOwnership(app, store, wf).owned) return false;
    const ct = wf.changeTracker;
    if (ct && typeof ct.reset === "function" && _isActive(store, wf)) {
        // checkState() first: it folds the stamped content into activeState
        // and emits ComfyUI's own graphChanged, which is what makes ComfyUI
        // persist this tab's draft WITH the stamp (so the tab is still provably
        // ours after a page reload). Then reset() makes it the initial state.
        try { if (typeof ct.checkState === "function") ct.checkState(); } catch (_) {}
        const g = _serializeRoot(app);
        try { ct.reset(g || undefined); } catch (_) {}
    }
    try { wf.isModified = false; } catch (_) {}
    return wf.isModified !== true;
}

// Drift re-stamps allowed per Comcon load of a tab (see refreshComconStamp).
const MAX_DRIFT_RESTAMPS = 3;
const _driftRestamps = new Map(); // tab path -> re-stamps since Comcon's load

/**
 * Keep the stamp of the ACTIVE Comcon tab in step with late normalisation.
 * use_everywhere adds extra.ue_links / extra.reroutes AFTER
 * the settle (it reacts to the graphChanged our clean emits), so the draft
 * ComfyUI persists carried the drifted content under the load-time hash and a
 * clean reload could not adopt the tab (one extra tab per reload). Called by
 * the Layer-3 tick: an untouched, drifted Comcon tab is re-stamped and marked
 * clean (ComfyUI then persists its draft with the matching stamp). Bounded to
 * MAX_DRIFT_RESTAMPS per load so an extension that changes the graph on every
 * graphChanged cannot make this a loop. Returns true when it re-stamped.
 */
export function refreshComconStamp(app, store) {
    if (!detectWorkflowTabApi(store).ok) return false;
    const wf = store.activeWorkflow;
    if (!wf || !isComconTabCandidate(wf)) return false;
    const proof = proveComconOwnership(app, store, wf);
    if (!proof.owned || !proof.drifted) return false;
    const key = String(wf.path ?? "");
    const n = _driftRestamps.get(key) || 0;
    if (n >= MAX_DRIFT_RESTAMPS) return false;
    _driftRestamps.set(key, n + 1);
    if (!stampComconGraph(app, wf)) return false;
    markComconTabClean(app, store, wf);
    return true;
}

/**
 * Layer-3 safety net: the serialized graph of the ACTIVE tab, but only when
 * that tab is PROVEN Comcon's (never a user tab, never a Comcon tab the user
 * edited). Without the tab API (single canvas) the stamp must prove the canvas.
 * @returns {object|null}
 */
export function ownedActiveComconGraph(app, store) {
    if (detectWorkflowTabApi(store).ok) {
        const wf = store.activeWorkflow;
        if (!wf) return null;
        const proof = _prove(app, store, wf);
        return proof.owned ? proof.graph : null;
    }
    const g = _serializeRoot(app);
    if (!g) return null;
    const proof = graphProvesComcon(g, null);
    if (proof.owned) return g;
    // Same normalisation rule as a tab: drifted with no user input since the
    // stamp (the load's own hi-res capture is routed through here).
    return proof.reason === "edited" && _untouchedSinceStamp(null) ? g : null;
}

/**
 * Wait (bounded) for the workflow store. A page that opens with a load already
 * pending (the editor's open-comfy-tab flow) runs our first poll before
 * ComfyUI has set `app.extensionManager` up; loading then would go through
 * afterLoadNewGraph(null) and mint an extra "Unsaved Workflow (N)" tab.
 */
export async function waitForWorkflowStore(getStore, { waitMs = 15000, stepMs = 100, sleep, now = Date.now } = {}) {
    const sleep_ = sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
    const t0 = now();
    let store = getStore();
    while (!detectWorkflowTabApi(store).ok && now() - t0 < waitMs) {
        await sleep_(stepMs);
        store = getStore();
    }
    return store;
}

/**
 * Load `graphData` into the Comcon-owned tab (the single SSOT entry point for
 * both editor load paths in comcon_sync.js): resolve (proof) -> load -> stamp
 * -> mark clean.
 * @returns {Promise<{workflow: object|null, mode: string}>}
 */
export async function loadIntoComconTab({ app, getStore, state, graphData, loadOptions, log_ = comconLog, waitOptions }) {
    const store = await waitForWorkflowStore(getStore, waitOptions);
    const api = detectWorkflowTabApi(store);
    if (!api.ok) {
        // A frontend without the multi-tab store: loadGraphData replaces its one
        // canvas; there is no tab to own. Stamped so Layer 3 can prove it.
        log_.diag("workflow-tab API unavailable (" + api.reason + "); plain canvas load");
        await app.loadGraphData(graphData, true, true, null, loadOptions);
        stampComconGraph(app, null, _newLoadId());
        return { workflow: null, mode: "no-tab-api" };
    }
    const { workflow, mode, released, releasedReason } = resolveComconTab(app, store, state);
    if (released) {
        log_.diag("Comcon tab " + _keyOf(released) + " is the user's now (" + releasedReason
            + ") - left untouched, using another");
    }
    await app.loadGraphData(graphData, true, true, workflow, loadOptions);
    stampComconGraph(app, workflow, _newLoadId());
    _driftRestamps.delete(String(workflow.path ?? ""));
    markComconTabClean(app, store, workflow);
    log_.diag("loaded into Comcon tab (" + mode + ") " + _keyOf(workflow)
        + " open_tabs=" + _openList(store).length);
    return { workflow, mode };
}
