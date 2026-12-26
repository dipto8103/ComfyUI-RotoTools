// ComfyUI-RotoTools: the big step view of ComfyUI's App Mode.
// App Mode shows a workflow without nodes and wires: a narrow column of settings and a large middle for the result. Our panels
// (videos, pick, live preview, review) need that large middle. A workflow that carries `extra.rototools_app` gets them there, one
// step at a time. They are the very same panels as on the nodes, only moved: nothing is copied, so graph and app never differ.
//
//   "rototools_app": {
//     "steps":    [{ "title": "Pick", "node": 141, "widget": "roto_pick_view", "hint": "..." }, ...],
//     "names":    { "141": "Finding and following your pick" },     // what the status line says while that node runs
//     "readout":  131, "folder": [117, "value"],                    // shown under the review: size check, save folder
//     "advanced": [[141, "confidence"], ...]                        // settings behind "More settings" in the column
//   }
import { app } from "../../../scripts/app.js";
import { api } from "../../../scripts/api.js";

const CSS = `
.rta { position:absolute; inset:0; z-index:20; display:flex; flex-direction:column; box-sizing:border-box; padding:0 10px 10px;
       background:linear-gradient(var(--comfy-menu-bg, #171718) 0 0), var(--bg-color, #171718); color:var(--fg-color, #ddd); font:13px Inter, sans-serif; }
.rta-top { display:flex; align-items:center; gap:6px; min-height:58px; flex:0 0 auto; }
.rta-steps { display:flex; gap:6px; flex:1 1 auto; justify-content:center; min-width:0; }
.rta-step { display:flex; align-items:center; gap:8px; flex:0 1 160px; min-width:0; padding:5px 10px; border-radius:8px; cursor:pointer;
            text-align:left; color:inherit; font:inherit; background:rgba(127,127,127,.12); border:1px solid transparent; }
.rta-step:hover { border-color:rgba(127,127,127,.5); }
.rta-step.on { background:#2d5a8a; border-color:#5d93cc; color:#fff; }
.rta-step b { flex:0 0 auto; width:22px; height:22px; line-height:22px; border-radius:50%; text-align:center; font-size:12px;
              background:rgba(127,127,127,.3); }
.rta-step.on b { background:rgba(255,255,255,.25); }
.rta-step span { min-width:0; line-height:1.2; font-weight:600; }
.rta-step small { display:block; font-weight:400; font-size:11px; opacity:.75; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.rta-line { display:flex; align-items:center; gap:10px; min-height:38px; flex:0 0 auto; padding:0 2px 6px; }
.rta-hint { flex:1 1 auto; min-width:0; line-height:1.3; opacity:.85; white-space:pre-line; }
.rta-line button { flex:0 0 auto; padding:5px 12px; border-radius:6px; cursor:pointer; font:inherit; color:#fff; background:#2d5a8a;
                   border:1px solid #4a7fb5; }
.rta-line .rta-stop { background:#7a2f2f; border-color:#b55; }
.rta-switch { display:flex; flex:0 0 auto; border-radius:6px; overflow:hidden; border:1px solid rgba(127,127,127,.45); }
.rta-switch button { border:0; border-radius:0; background:transparent; color:inherit; }
.rta-switch button.on { background:#2d5a8a; color:#fff; }
.rta [hidden] { display:none !important; }
.rta-run { flex:0 0 auto; padding:5px 10px; border-radius:6px; background:#4a3b12; color:#ffd766; max-width:45%;
           white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.rta-pane { flex:1 1 auto; min-height:0; display:none; border-radius:8px; overflow:hidden; background:#111; }
.rta-pane.on { display:flex; }
.rta-pane > * { flex:1 1 auto; min-width:0; width:100% !important; height:100% !important; }
.rta-pane .rtp-bar, .rta-pane .rtb-bar { padding:8px; gap:6px 10px; font-size:13px; }
.rta-pane .rtp-bar button, .rta-pane .rtb-bar button { padding:5px 12px; }
.rta-pane .rtp-chip { padding:3px 10px; font-size:13px; }
body.rta-on .pysssss-image-feed { display:none !important; }   /* the review shows the result here; back in the graph */
.rta-pane .rr-hist { flex:0 0 78px; }        /* the shots reviewed before: always one row in view */
.rta-pane .vr-viewport { flex:1 1 0; aspect-ratio:auto; }
.rta-col { display:flex !important; flex-direction:column; }
.rta-col > * { flex:0 0 auto; order:0; }
.rta-col > .rta-more { order:1; margin:14px 12px 4px; padding:5px 10px; border-radius:6px; cursor:pointer; text-align:left; font:inherit;
                       font-size:13px; color:inherit; background:rgba(127,127,127,.12); border:0; }
.rta-col > .rta-adv { order:2; }
.rta-col [data-testid='app-mode-widget-description'] { height:auto; padding:0 12px 4px; font-size:12px; line-height:1.3; }
.rta-col [data-testid='app-mode-widget-description'] * { white-space:normal; overflow:visible; }
.rta-col:not(.rta-open) > .rta-adv { display:none; }
`;

const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
};
const graph = () => app.rootGraph ?? app.graph;
const nodeOf = (id) => graph()?.getNodeById?.(id);
const widgetOf = (id, name) => nodeOf(id)?.widgets?.find((w) => w.name === name);
const setWidget = (w, v) => { if (w && w.value !== v) { w.value = v; w.callback?.(v); } };
const rootId = (id) => String(id ?? "").split(/[:.]/)[0];       // "113:29" (inside a subgraph) -> "113"

let view = null;                    // the mounted step view
const run = { id: null, node: null, step: "", text: "", queue: 0 };    // queue: jobs in ComfyUI, the running one too
let follow = true;                  // go to Live / Review by itself, until the user picks a step during a run

function build(panel, cfg) {
    if (!document.getElementById("rototools-app-css")) {
        const s = el("style", null, CSS);
        s.id = "rototools-app-css";
        document.head.appendChild(s);
    }
    const root = el("div", "rta"), top = el("div", "rta-top"), steps = el("div", "rta-steps"), line = el("div", "rta-line");
    const hint = el("div", "rta-hint"), busy = el("div", "rta-run"), stop = el("button", "rta-stop", "■ Stop"), drop = el("button"), all = el("button");
    const sw = el("div", "rta-switch"), auto = el("button", null, "Automatic"), mine = el("button", null, "Only what I pick");
    auto.title = "LTX rotos the main person by itself";
    mine.title = "Only who or what you click is rotoed";
    stop.title = "Stop the video that is running now. Videos waiting in the queue still run";
    drop.title = "Take everything that is waiting out of the queue. The video that is running now is finished";
    sw.append(auto, mine);
    line.append(sw, hint, all, busy, drop, stop);
    top.append(steps);
    root.append(top, line);
    const v = { root, panel, graph: graph(), top, at: -1, steps: [] };

    cfg.steps.forEach((s, i) => {
        const node = nodeOf(s.node), widget = widgetOf(s.node, s.widget);
        if (!widget?.element) return;
        const b = el("button", "rta-step"), name = el("span", null, s.title), sub = el("small", null, " ");
        name.append(sub);
        b.append(el("b", null, String(v.steps.length + 1)), name);
        b.title = s.hint || "";
        const pane = el("div", "rta-pane"), step = { ...s, i: v.steps.length, node, widget, b, sub, pane, home: null };
        b.addEventListener("click", () => { if (run.id) follow = false; v.go(step.i); });
        steps.append(b);
        root.append(pane);
        v.steps.push(step);
    });

    // a panel lives in one place only. The hidden graph may take it back when its node is redrawn: fetch it again
    v.take = () => {
        for (const s of v.steps) {
            const e = s.widget.element;
            if (e.parentElement === s.pane) continue;
            if (e.parentElement) s.home = e.parentElement;
            s.pane.replaceChildren(e);
        }
    };
    const watch = new MutationObserver(() => { if (view === v && root.isConnected) v.take(); });

    v.go = (i) => {
        if (!v.steps[i]) return;
        v.at = i;
        v.steps.forEach((s, k) => { s.b.classList.toggle("on", k === i); s.pane.classList.toggle("on", k === i); });
        v.refresh();
    };
    v.find = (name) => v.steps.findIndex((s) => s.widget.name === name);

    const picker = v.steps.find((s) => s.widget.name === "roto_pick_view");
    const mode = picker?.node.widgets.find((w) => w.name === "manual_pick");
    const setMode = (on) => { setWidget(mode, on); v.refresh(); };
    auto.addEventListener("click", () => setMode(false));
    mine.addEventListener("click", () => setMode(true));
    // clicking somebody in the picture means "this one": a click must not be ignored because the switch is on Automatic
    picker?.pane.addEventListener("click", (e) => { if (e.target.tagName === "CANVAS" && picker.node.rotoPick?.st.data) setMode(true); });

    // videos that are still to do; without "skip done" ComfyUI's own number of runs decides
    const todo = (node) => {
        const items = node.rototools?.state.data?.items ?? [], W = (n) => node.widgets.find((w) => w.name === n)?.value;
        const key = (p) => String(p).trim().replace(/\//g, "\\").toLowerCase();
        const out = new Set(String(W("excluded") || "").split(/\r?\n/).map(key));
        const inn = items.filter((i) => !out.has(key(i.path)));
        return { all: inn.length, left: W("skip_if_zip_exists") ? inn.filter((i) => !i.done).length : 0 };
    };
    all.addEventListener("click", () => {
        const s = v.steps[v.at], n = todo(s.node).left - run.queue;
        if (n > 0) { follow = true; app.queuePrompt(0, n); }
    });
    stop.addEventListener("click", () => app.extensionManager.command.execute("Comfy.Interrupt"));
    drop.addEventListener("click", () => api.fetchApi("/queue", { method: "POST", headers: { "Content-Type": "application/json" }, body: '{"clear":true}' }));

    v.refresh = () => {
        const s = v.steps[v.at], bar = panel.querySelector("[class*='top-2'][class*='left-2']");
        top.style.paddingLeft = (bar?.offsetWidth ? bar.offsetWidth + 14 : 0) + "px";     // ComfyUI's own buttons sit there
        // bars of other node packs at the bottom of the window (image feed, progress) would cover the Run button
        const low = document.getElementById("comfyui-body-bottom")?.offsetHeight || 0, page = panel.closest(".absolute.size-full");
        if (page && page.style.paddingBottom !== low + "px") page.style.paddingBottom = low + "px";
        v.page = page;
        // the save folder is a node of its own: the batch panel does not hear that it changed, and its "done" marks depend on it
        const save = cfg.folder && widgetOf(...cfg.folder)?.value;
        if (v.save !== undefined && v.save !== save) for (const p of v.steps) p.node.rototools?.scanSoon();
        v.save = save;
        for (const p of v.steps) {
            let t = "";
            if (p.widget.name === "video_batch_preview") {
                const n = todo(p.node);
                t = n.all ? `${n.all} video${n.all > 1 ? "s" : ""}${n.left ? `, ${n.left} to do` : ""}` : "add some";
            } else if (p === picker) {
                let c = [];
                try { c = JSON.parse(p.node.widgets.find((w) => w.name === "clicks")?.value || "[]").filter((x) => x[2]); } catch { /* typed by hand */ }
                const k = String(p.node.widgets.find((w) => w.name === "keep")?.value || "").trim();
                t = !mode?.value ? "automatic" : c.length ? `${c.length} clicked` : k ? `number ${k}` : "everybody found";
            } else if (p.widget.name === "preview") t = run.id ? "running" : "during a run";
            else t = p.node.vrPlayer?.s?.history?.length ? "results" : "after a run";
            if (p.sub.textContent !== t) p.sub.textContent = t;
        }
        let h = s?.hint || "";
        if (s === picker) h = !mode?.value ? s.hint_off || h : !picker.node.widgets.find((w) => w.name === "wait_for_go")?.value ? h :
            "Press Load video or Run, click who to roto in the picture, then press the big green GO button.";
        if (s?.widget.name === "vr_player") {
            const read = run.text || app.nodeOutputs?.[String(cfg.readout)]?.text?.[0];
            if (read) h = read.split("\n").filter((x) => !/^W /.test(x)).join("  ·  ") + (save ? `\nSave folder: ${save}` : "");
        }
        sw.hidden = s !== picker || !mode;
        auto.classList.toggle("on", !mode?.value);
        mine.classList.toggle("on", !!mode?.value);
        const waits = mode?.value && picker.node.widgets.find((w) => w.name === "wait_for_go")?.value;      // one video at a time
        const n = s?.widget.name === "video_batch_preview" && !waits ? todo(s.node).left - run.queue : 0;      // not asked for yet
        if (s?.widget.name === "video_batch_preview" && waits) h += (h ? "\n" : "") + "Run finds the people in the next video and stops at Pick. Nothing is rotoed before you press the green GO button there.";
        const own = picker && mode?.value && picker.node.widgets.some((w) => (w.name === "clicks" || w.name === "keep") && String(w.value || "").trim());
        all.title = own ? "Careful: what you picked in one video is used for all of them. The person with that number can be somebody else there"
            : "Run every video that is not done and not left out, one after the other";
        if (n > 1 && own) h = "Your pick belongs to one video. With several people in the videos, press Run for one video at a time and pick again.";
        if (hint.textContent !== h) hint.textContent = h;
        all.hidden = n < (run.queue ? 1 : 2);
        all.textContent = run.queue ? `+ Queue ${n} more` : `▶ Run all ${n}`;
        const wait = Math.max(run.queue - 1, 0);
        drop.hidden = !wait;
        drop.textContent = `✕ Clear ${wait} waiting`;
        busy.hidden = stop.hidden = !run.id;
        const at = cfg.names?.[run.node] || nodeOf(Number(run.node))?.title || "Working";
        busy.textContent = busy.title = `${at}${run.step ? " · " + run.step : " …"}`;
    };

    // the settings column: the rarely used ones behind one button
    v.column = () => {
        const col = document.querySelector("[data-testid='linear-widgets']");
        if (!col || !cfg.advanced?.length) return;
        const adv = new Set(cfg.advanced.map(([id, n]) => `:${id}:${encodeURIComponent(n)}`));
        let any = false;
        for (const it of col.querySelectorAll("[data-widget-key]")) {
            const is = [...adv].some((a) => it.dataset.widgetKey.endsWith(a));
            it.classList.toggle("rta-adv", is);
            any ||= is;
        }
        col.classList.toggle("rta-col", any);
        let more = col.querySelector(":scope > .rta-more");
        if (any && !more) {
            more = el("button", "rta-more", "▸ More settings");
            more.addEventListener("click", () => {
                more.textContent = (col.classList.toggle("rta-open") ? "▾" : "▸") + " More settings";
            });
            col.append(more);
        }
        v.col = col;
    };

    v.close = () => {
        watch.disconnect();
        for (const s of v.steps) {      // Nodes 2.0 fetches its panels itself; the classic canvas gets them back here
            const e = s.widget.element;
            if (e.parentElement === s.pane && s.home?.isConnected) s.home.replaceChildren(e);
        }
        if (v.page) v.page.style.paddingBottom = "";
        v.col?.querySelector(":scope > .rta-more")?.remove();
        v.col?.classList.remove("rta-col", "rta-open");
        v.col?.querySelectorAll(".rta-adv").forEach((e) => e.classList.remove("rta-adv"));
        document.body.classList.remove("rta-on");
        root.remove();
    };

    panel.append(root);
    document.body.classList.add("rta-on");
    v.take();
    for (const s of v.steps) watch.observe(s.pane, { childList: true });
    return v;
}

// App Mode comes and goes with the workflow tab and the Graph / App switch, and tells extensions nothing about it
function tick() {
    const panel = document.querySelector("[data-testid='linear-center-panel']");
    const cfg = graph()?.extra?.rototools_app;
    const want = panel && Array.isArray(cfg?.steps) && app.extensionManager?.workflow?.activeWorkflow?.activeMode?.startsWith?.("builder") !== true;
    const same = view && want && view.panel === panel && view.root.isConnected && view.graph === graph() &&
        view.steps.every((s) => nodeOf(s.node.id) === s.node && s.node.widgets?.includes(s.widget));
    if (view && !same) { view.close(); view = null; }
    if (!want) return;
    if (!view) {
        const v = build(panel, cfg);
        view = v;
        v.go(run.id && v.find("preview") >= 0 ? v.find("preview") : 0);
    }
    view.take();
    view.column();
    view.refresh();
}

app.registerExtension({
    name: "rototools.App",
    setup() {
        const on = (type, fn) => api.addEventListener(type, (e) => {
            try { fn(e.detail); view?.refresh(); } catch (err) { console.error("[RotoTools] app view", type, err); }
        });
        const goTo = (name) => { if (follow && view) { const i = view.find(name); if (i >= 0 && view.at !== i) view.go(i); } };
        const end = () => { Object.assign(run, { id: null, node: null, step: "" }); };
        on("execution_start", (d) => { Object.assign(run, { id: d?.prompt_id ?? "?", node: null, step: "" }); });
        on("executing", (d) => {
            const id = typeof d === "object" && d ? d.display_node ?? d.node : d;
            if (id == null) return end();
            run.id ??= "?";
            if (rootId(id) !== run.node) Object.assign(run, { node: rootId(id), step: "" });
        });
        on("progress", (d) => { if (d?.max > 1) run.step = `${d.value} / ${d.max}`; });
        on("executed", (d) => {
            const id = rootId(d?.display_node ?? d?.node);
            if (id === String(graph()?.extra?.rototools_app?.readout)) run.text = d.output?.text?.[0] ?? "";
            if (d?.output?.a_frames?.length) goTo("vr_player");
            if (d?.output?.rotopick?.[0]?.waiting) goTo("roto_pick_view");
        });
        on("kj_preview_override", () => goTo("preview"));
        for (const t of ["execution_success", "execution_error", "execution_interrupted"]) on(t, end);
        // nothing left in the queue: the next run may lead through the steps again
        on("status", (d) => { run.queue = d?.exec_info?.queue_remaining ?? run.queue; if ((d?.exec_info?.queue_remaining ?? 1) === 0) { follow = true; end(); } });
        api.fetchApi("/queue").then((x) => x.json()).then((q) => { run.queue = q.queue_running.length + q.queue_pending.length; }).catch(() => {});
        setInterval(() => { if (!document.hidden) tick(); }, 400);
    },
});
