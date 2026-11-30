/**
 * Draw an API-format ("prompt" format) workflow in the editor.
 *
 * Comi (and any API-format import) stores a slot's workflowJson as the flat
 * `{ "<id>": { class_type, inputs, _meta } }` map ComfyUI's /prompt takes.
 * ComfyUI's `app.loadGraphData()` only understands the LiteGraph UI format
 * (`nodes` / `links`), so handing it an API map installs an EMPTY graph -
 * the blank grid ("N: 0") on ComfyUI 0.18.1 and 0.20.1.
 *
 * The ONE master for API -> graph conversion is ComfyUI's own frontend: it
 * knows every node's widgets, slots and widget->input conversion from its
 * registered node definitions. We do NOT re-implement that knowledge; we run
 * ComfyUI's own runtime (`LiteGraph.createNode`, `LGraph.arrange`,
 * `LGraph.serialize`) with the SAME algorithm as ComfyUI's
 * `ComfyApp.loadApiJson(apiData, fileName)`. Quoted from the installed bundles
 * (identical in comfyui_frontend_package 1.42.8 / ComfyUI 0.18.1,
 * dialogService-Dh-90Qer.js, and 1.42.15 / ComfyUI 0.20.1,
 * dialogService-BCXn3cfK.js):
 *
 *   loadApiJson(e,t){useWorkflowService().beforeLoadNewGraph();
 *     let n=Object.values(e).filter(e=>!G.registered_node_types[e.class_type]);
 *     n.length&&this.showMissingNodesError(n.map(e=>e.class_type));
 *     let r=Object.keys(e);Q.rootGraph.clear();
 *     for(let t of r){let n=e[t],r=G.createNode(n.class_type);
 *       r&&(r.id=isNaN(+t)?t:+t,r.title=n._meta?.title??r.title,Q.rootGraph.add(r))}
 *     let processNodeInputs=t=>{let n=e[t],r=Q.rootGraph.getNodeById(t);
 *       if(r)for(let e in n.inputs??{}){let t=n.inputs[e];
 *         if(t instanceof Array){let[n,i]=t,a=Q.rootGraph.getNodeById(n);if(!a)continue;
 *           let o=r.inputs?.findIndex(t=>t.name===e)??-1;
 *           if(o===-1)try{let t=r.widgets?.find(t=>t.name===e),n=r.convertWidgetToInput;
 *             t&&n?.(t)&&(o=r.inputs?.findIndex(t=>t.name===e)??-1)}catch{}
 *           o!==-1&&a.connect(i,r,o)}
 *         else{let n=r.widgets?.find(t=>t.name===e);n&&(n.value=t,n.callback?.(t))}}};
 *     for(let e of r)processNodeInputs(e);Q.rootGraph.arrange();
 *     for(let e of r)processNodeInputs(e);Q.rootGraph.arrange(),
 *     useWorkflowService().afterLoadNewGraph(t,this.rootGraph.serialize())}
 *   (G = window.LiteGraph, Q = app; both bundles also publish
 *    window.LiteGraph / window.LGraph via useGlobalLitegraph.)
 *
 * We cannot CALL loadApiJson: it clears `app.rootGraph` (the user's active
 * tab), opens a NEW workflow tab via afterLoadNewGraph(fileName) (breaking the
 * single reused Comcon tab and re-growing ComfyUI's drafts store), and pops the missing-nodes dialog. So the conversion below builds the graph
 * OFF-SCREEN in a fresh `new LGraph()` and returns the serialized UI-format
 * graph, which the caller then loads through the single Comcon tab exactly like
 * any UI-format workflow. Unknown class types are skipped (as loadApiJson does)
 * and REPORTED, never a silent blank.
 *
 * What it DOES touch, stated exactly: `app.rootGraph`, the tabs and
 * the dialogs are never touched, but ComfyUI's runtime is not side-effect free.
 * Node constructors and extension `nodeCreated` hooks run (as in loadApiJson),
 * and `LGraph.add()` registers each widget in ComfyUI's global widgetValue store
 * under the graph's id. A fresh LGraph has the zero UUID, whose store bucket
 * `LGraph.clear()` never releases - so the off-screen graph gets its own id from
 * ComfyUI's `LiteGraph.uuidv4` (createUuidv4: randomUUID, else getRandomValues -
 * works on a non-secure http:// LAN origin too), and is `clear()`ed right after
 * serialize(), which releases that bucket.
 *
 * Differences from loadApiJson, all deliberate:
 *   - per-node failures (a throwing constructor / add / input pass) are caught
 *     and REPORTED (`undrawn` with an `error`, `inputErrors`) instead of
 *     aborting the whole load; a whole-conversion failure still
 *     throws and the caller turns it into an honest message;
 *   - `convertWidgetToInput` is called UNBOUND, exactly as the bundle does
 *     (`n=r.convertWidgetToInput; ... n?.(t)`).
 *
 * Import-free (deps injected) so node --test can drive it with a mock runtime.
 */

/**
 * The API-format map inside `graph`, or null when `graph` is not API format.
 *
 * Contract with the editor frontend (workflow-parser.ts `isApiFormatGraph` +
 * its `{ prompt: {...} }` unwrap): a plain object with NO `nodes` array whose
 * values are all objects carrying a string `class_type`; a `{ prompt: {...} }`
 * wrapper (the /prompt POST body shape) is unwrapped first. Both sides are
 * pinned by the shared golden corpus
 * comcon-node/tests/golden/api_format_detection.json.
 * @param {any} graph
 * @returns {Record<string, any> | null}
 */
export function unwrapApiWorkflow(graph) {
    if (!graph || typeof graph !== "object" || Array.isArray(graph)) return null;
    const candidate =
        graph.prompt && typeof graph.prompt === "object" && !Array.isArray(graph.prompt)
            ? graph.prompt
            : graph;
    if (Array.isArray(candidate.nodes)) return null; // UI format
    const entries = Object.values(candidate);
    if (entries.length === 0) return null;
    const ok = entries.every(
        (e) => e != null && typeof e === "object" && !Array.isArray(e) && typeof e.class_type === "string",
    );
    return ok ? candidate : null;
}

/**
 * Convert an API-format map into a serialized LiteGraph UI-format graph,
 * off-screen, with ComfyUI's own runtime.
 *
 * @param {Record<string, any>} api  the API map (already unwrapped)
 * @param {{ LiteGraph: any, LGraph: any }} runtime  window.LiteGraph / window.LGraph
 * @returns {{ graph: object, drawn: number,
 *   undrawn: Array<{id: string, class_type: string, error?: string}>,
 *   inputErrors: Array<{id: string, class_type: string, input: string|null, error: string}> }}
 *   `undrawn` without `error` = not registered on this ComfyUI; with `error` =
 *   registered but its constructor / add threw. Throws only when the runtime is
 *   missing or the graph-level layout / serialize fails.
 */
export function apiWorkflowToGraph(api, runtime) {
    const LiteGraph = runtime && runtime.LiteGraph;
    const LGraph = runtime && runtime.LGraph;
    if (!LiteGraph || typeof LiteGraph.createNode !== "function" || typeof LGraph !== "function") {
        throw new Error("API-format workflow: ComfyUI's LiteGraph runtime is not available");
    }
    const registered = LiteGraph.registered_node_types || {};
    const graph = new LGraph();
    // Never the zero-UUID store bucket (see the header).
    graph.id = newGraphId(LiteGraph);
    const ids = Object.keys(api);
    const undrawn = [];
    const inputErrors = [];
    let drawn = 0;
    for (const id of ids) {
        const entry = api[id];
        const type = entry.class_type;
        if (!Object.prototype.hasOwnProperty.call(registered, type)) {
            undrawn.push({ id, class_type: type });
            continue;
        }
        // One node whose constructor / add throws is reported as
        // undrawn; it never aborts the other nodes.
        try {
            const node = LiteGraph.createNode(type);
            if (!node) {
                undrawn.push({ id, class_type: type, error: "createNode returned nothing" });
                continue;
            }
            node.id = isNaN(+id) ? id : +id;
            node.title = entry._meta?.title ?? node.title;
            graph.add(node);
            drawn += 1;
        } catch (err) {
            undrawn.push({ id, class_type: type, error: errorText(err) });
        }
    }

    const processNodeInputs = (id) => {
        const entry = api[id];
        const node = graph.getNodeById(isNaN(+id) ? id : +id);
        if (!node) return;
        const inputs = entry.inputs ?? {};
        for (const name in inputs) {
            const value = inputs[name];
            if (Array.isArray(value)) {
                const [fromId, fromSlot] = value;
                const from = graph.getNodeById(isNaN(+fromId) ? fromId : +fromId);
                if (!from) continue;
                let slot = node.inputs?.findIndex((s) => s.name === name) ?? -1;
                if (slot === -1) {
                    try {
                        const w = node.widgets?.find((w2) => w2.name === name);
                        const convert = node.convertWidgetToInput;
                        // Unbound, as in the bundle: `n?.(t)`.
                        if (w && convert?.(w)) {
                            slot = node.inputs?.findIndex((s) => s.name === name) ?? -1;
                        }
                    } catch (err) {
                        // loadApiJson swallows this; we keep its outcome (the
                        // link is not drawn, the node still is) but REPORT it.
                        inputErrors.push({ id, class_type: entry.class_type, input: name, error: errorText(err) });
                    }
                }
                if (slot !== -1) from.connect(fromSlot, node, slot);
            } else {
                const w = node.widgets?.find((w2) => w2.name === name);
                if (w) {
                    w.value = value;
                    w.callback?.(value);
                }
            }
        }
    };
    const processAll = () => {
        for (const id of ids) {
            try {
                processNodeInputs(id);
            } catch (err) {
                inputErrors.push({ id, class_type: api[id].class_type, input: null, error: errorText(err) });
            }
        }
    };
    processAll();
    graph.arrange();
    processAll();
    graph.arrange();
    const serialized = graph.serialize();
    // Release the widgetValue store bucket of the off-screen graph.
    graph.clear();
    return { graph: serialized, drawn, undrawn, inputErrors };
}

/** ComfyUI's own id generator (`LiteGraph.uuidv4` = createUuidv4 in 1.42.8 and
 *  1.42.15); a getRandomValues v4 when a runtime lacks it. Never the zero UUID. */
function newGraphId(LiteGraph) {
    if (typeof LiteGraph.uuidv4 === "function") return LiteGraph.uuidv4();
    const b = new Uint8Array(16);
    globalThis.crypto.getRandomValues(b);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

function errorText(err) {
    return err && typeof err.message === "string" ? err.message : String(err);
}
