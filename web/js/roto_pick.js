// ComfyUI-RotoTools: the picker on "Roto Pick (SAM 3.1)".
// Find runs only this node; SAM's finds come back as one picture + a map of object numbers. Clicking an object
// puts it in / takes it out of `keep` (no new run needed); clicking where nothing was found adds a click point,
// which the next Find turns into an object.
import { app } from "../../../scripts/app.js";
import { api } from "../../../scripts/api.js";

const NODE = "RotoPick";
const COLORS = [[255, 70, 70], [60, 200, 90], [80, 130, 255], [255, 200, 40], [235, 90, 235], [40, 210, 220],
    [255, 145, 50], [165, 105, 255], [150, 235, 90], [255, 160, 190]];
const CSS = `
.rtp { display:flex; flex-direction:column; width:100%; height:100%; box-sizing:border-box; font:12px sans-serif;
       color:#ddd; background:#1b1b1b; border-radius:6px; overflow:hidden; }
.rtp-bar { display:flex; flex-wrap:wrap; align-items:center; gap:4px 8px; padding:4px 6px; background:#252525; flex:0 0 auto; }
.rtp-bar button { background:#383838; color:#ddd; border:1px solid #555; border-radius:4px; cursor:pointer; padding:1px 8px; }
.rtp-bar .rtp-find { background:#2d5a8a; border-color:#4a7fb5; font-weight:bold; }
.rtp-bar button:disabled { opacity:.5; cursor:wait; }
.rtp-bar input[type=range] { flex:1 1 90px; min-width:70px; }
.rtp-info { flex:1 1 200px; min-width:0; line-height:1.25; }
.rtp-view { flex:1 1 auto; min-height:120px; position:relative; background:#000; }
.rtp-view canvas { position:absolute; inset:0; width:100%; height:100%; object-fit:contain; cursor:pointer; }
.rtp-view.busy canvas { opacity:.45; }
.rtp-msg { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; text-align:center;
           padding:16px; color:#999; pointer-events:none; }
.rtp-chips { display:flex; flex-wrap:wrap; gap:4px; padding:4px 6px; background:#202020; flex:0 0 auto; max-height:76px; overflow-y:auto; }
.rtp-chip { border:1px solid #555; border-radius:10px; padding:1px 8px; cursor:pointer; background:#2a2a2a; color:#888; }
.rtp-chip.on { color:#fff; background:#333; }
`;

const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
};

// "1, 3-5" -> [1,3,4,5]
export function parseKeep(text) {
    const out = new Set();
    for (const part of String(text || "").split(/[,;\s]+/)) {
        const m = part.match(/^(\d+)(?:-(\d+))?$/);
        if (m) for (let i = +m[1]; i <= +(m[2] ?? m[1]) && out.size < 300; i++) out.add(i);
    }
    return [...out].sort((a, b) => a - b);
}

function setupNode(node) {
    if (!document.getElementById("rototools-pick-css")) {
        const s = el("style");
        s.id = "rototools-pick-css";
        s.textContent = CSS;
        document.head.appendChild(s);
    }
    const W = (n) => node.widgets?.find((x) => x.name === n);
    const set = (n, v) => { const w = W(n); if (w && w.value !== v) { w.value = v; w.callback?.(v); node.graph?.setDirtyCanvas?.(true, true); } };
    const cw = W("clicks"), of = W("only_find");
    for (const w of [cw, of]) if (w) { w.hidden = true; w.options = w.options || {}; w.options.hidden = true; w.computeSize = () => [0, -4]; }

    const root = el("div", "rtp"), bar = el("div", "rtp-bar"), view = el("div", "rtp-view"), chips = el("div", "rtp-chips");
    const find = el("button", "rtp-find", "🔍 Find");
    find.title = "Look through the whole clip for the words in `find` (only this node runs). Everybody gets a number, also who comes in later";
    const all = el("button", null, "All"), noClicks = el("button", null, "Clear clicks");
    all.title = "Roto everything that was found";
    noClicks.title = "Forget the points you clicked";
    const slider = el("input");
    slider.type = "range";
    slider.min = 0;
    slider.title = "Move through the clip; click a person on any frame";
    const info = el("span", "rtp-info", "");
    const canvas = el("canvas"), msg = el("div", "rtp-msg", "Type what to roto in `find`, then press Find.");
    bar.append(find, all, noClicks, slider, info);
    view.append(canvas, msg);
    root.append(bar, view, chips);
    const st = { data: null, views: [], v: 0, img: null, ids: null, w: 0, h: 0, centers: [], sizes: [], stale: false, added: 0 };

    const clicks = () => { try { return JSON.parse(cw?.value || "[]"); } catch { return []; } };
    const chosen = () => {
        const n = st.data?.names.length ?? 0, k = parseKeep(W("keep")?.value).filter((i) => i <= n);
        return new Set(k.length || String(W("keep")?.value || "").trim() ? k : Array.from({ length: n }, (_, i) => i + 1));
    };

    function draw() {
        if (!st.img) return;
        const on = chosen(), g = canvas.getContext("2d"), { w, h } = st;
        canvas.width = w;
        canvas.height = h;
        g.drawImage(st.img, 0, 0, w, h);
        const o = g.getImageData(0, 0, w, h), d = o.data;
        for (let p = 0, i = 0; p < st.ids.length; p++, i += 4) {
            const id = st.ids[p];
            if (id && on.has(id)) {
                const c = COLORS[(id - 1) % COLORS.length];
                for (let k = 0; k < 3; k++) d[i + k] = d[i + k] * 0.5 + c[k] * 0.5;
            } else {      // not picked: LTX will not see it as a subject
                const f = id ? 0.55 : 0.8;
                for (let k = 0; k < 3; k++) d[i + k] *= f;
            }
        }
        g.putImageData(o, 0, 0);
        const fs = Math.max(13, Math.round(h / 24));
        g.font = `bold ${fs}px sans-serif`;
        g.textAlign = "center";
        g.textBaseline = "middle";
        st.centers.forEach((c, i) => {
            if (!c) return;
            const id = i + 1;
            g.fillStyle = on.has(id) ? `rgb(${COLORS[i % COLORS.length].join(",")})` : "rgba(70,70,70,.85)";
            g.beginPath();
            g.arc(c[0], c[1], fs * 0.8, 0, 7);
            g.fill();
            g.fillStyle = "#fff";
            g.fillText(String(id), c[0], c[1] + 1);
        });
        for (const [x, y, yes, at] of clicks()) {
            if (at !== undefined && at !== st.at) continue;
            g.strokeStyle = yes ? "#5f5" : "#f55";
            g.lineWidth = 3;
            g.beginPath();
            g.arc(x * w, y * h, 7, 0, 7);
            g.stroke();
        }
        chips.textContent = "";
        st.data.names.forEach((t, i) => {
            const from = st.data.first?.[i] ?? 0;
            const c = el("span", "rtp-chip" + (on.has(i + 1) ? " on" : ""), `${i + 1} ${t}${from > st.data.at ? " · from " + (from + 1) : ""}`);
            c.title = "Click: pick / leave out, and show the frame where it is seen best";
            c.style.borderColor = on.has(i + 1) ? `rgb(${COLORS[i % COLORS.length].join(",")})` : "";
            c.addEventListener("click", () => { best(i + 1); toggle(i + 1); });
            chips.append(c);
        });
        const n = st.data.names.length;
        const missed = st.data.names.map((_, i) => i + 1).filter((i) => !on.has(i) && (st.data.first?.[i - 1] ?? 0) > st.data.at);
        info.textContent = st.stale ? "Changed: press Find to update." :
            n ? `${on.size} of ${n} picked${st.data.kind ? " · " + st.data.kind.split(" (")[0] : ""} · frame ${st.at + 1} / ${st.data.total}` +
                (missed.length ? ` · not picked, comes in later: ${missed.join(", ")}` : "") +
                (st.data.cuts?.length ? ` · ⚠ CUT at frame ${st.data.cuts.map((c) => c + 1).join(", ")}: numbers can change person there, use one clip per shot` : "") :
                "Nothing found: try another word or a lower confidence.";
    }

    function toggle(id) {
        const n = st.data.names.length, typed = String(W("keep")?.value || "").trim();
        let k = chosen();
        if (!typed) k = new Set([id]);          // everything was picked: the first click picks just this one
        else if (k.has(id)) k.delete(id);
        else k.add(id);
        if (k.size === 0 || k.size === n) set("keep", "");
        else set("keep", [...k].sort((a, b) => a - b).join(","));
        draw();
    }

    // the slider: the nearest of the frames that came with Find
    function look(frame) {
        const k = st.views.reduce((b, v, i) => Math.abs(v.at - frame) < Math.abs(st.views[b].at - frame) ? i : b, 0);
        Object.assign(st, { v: k }, st.views[k]);
    }
    function best(id) {
        if (st.centers[id - 1]) return;
        const v = st.views.reduce((b, x) => (x.sizes[id] || 0) > (b?.sizes[id] || 0) ? x : b, null);
        if (v) { look(v.at); slider.value = v.at; st.moved = true; }
    }

    const url = (f) => api.apiURL(`/view?filename=${encodeURIComponent(f.filename)}&type=temp&subfolder=`);
    const loadImg = (f) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url(f); });
    async function show(d) {
        view.classList.remove("busy");
        find.disabled = false;
        if (d.off) { msg.textContent = "Switched OFF: LTX decides what to roto, as before."; msg.style.display = ""; return; }
        try {
            const views = await Promise.all((d.views ?? [d]).map(async (v) => {
                const [img, map] = await Promise.all([loadImg(v.frame), loadImg(v.ids)]);
                const c = el("canvas");
                c.width = map.naturalWidth;
                c.height = map.naturalHeight;
                const g = c.getContext("2d", { willReadFrequently: true });
                g.drawImage(map, 0, 0);
                const px = g.getImageData(0, 0, c.width, c.height).data, ids = new Uint8Array(c.width * c.height);
                const sx = [], sy = [], ct = [];
                for (let i = 0; i < ids.length; i++) {
                    const k = ids[i] = px[i * 4];
                    if (k) { sx[k] = (sx[k] || 0) + i % c.width; sy[k] = (sy[k] || 0) + Math.floor(i / c.width); ct[k] = (ct[k] || 0) + 1; }
                }
                return { at: v.at, img, ids, w: c.width, h: c.height, sizes: ct,
                    centers: d.names.map((_, i) => ct[i + 1] ? [sx[i + 1] / ct[i + 1], sy[i + 1] / ct[i + 1]] : null) };
            }));
            Object.assign(st, { data: d, views, stale: false });
            slider.max = Math.max(d.total - 1, 0);
            const was = views.length > 1 && st.moved ? Number(slider.value) : d.at;      // stay where the user was looking
            st.moved = false;
            look(was);
            slider.value = st.at;
            msg.style.display = "none";
            draw();
        } catch (e) {
            console.error("[RotoTools] pick preview", e);
            msg.textContent = "Preview not available, press Find.";
            msg.style.display = "";
        }
    }

    canvas.addEventListener("click", (e) => {
        if (!st.data) return;
        const r = canvas.getBoundingClientRect(), k = Math.min(r.width / st.w, r.height / st.h);
        const x = (e.clientX - r.left - (r.width - st.w * k) / 2) / k, y = (e.clientY - r.top - (r.height - st.h * k) / 2) / k;
        if (x < 0 || y < 0 || x >= st.w || y >= st.h) return;
        const id = st.ids[Math.floor(y) * st.w + Math.floor(x)];
        if (id && !e.shiftKey && !e.altKey) return toggle(id);
        const pts = clicks();
        pts.push([+(x / st.w).toFixed(4), +(y / st.h).toFixed(4), e.altKey ? 0 : 1, st.at]);
        if (!e.altKey) st.added++;
        set("clicks", JSON.stringify(pts));
        st.stale = true;
        draw();
    });
    canvas.title = "Click an object: pick it / leave it out.  Click empty space (or Shift-click anywhere): add that thing.  " +
        "Alt-click: this spot does not belong to the thing clicked last.";
    // ComfyUI hands results to the nodes only for jobs it queued itself, so wait for this one here
    async function result(job, me) {
        for (let gone = 0; gone < 3;) {
            await new Promise((r) => setTimeout(r, 400));
            const h = (await (await api.fetchApi(`/history/${job}`)).json())[job];
            if (h) {
                const bad = h.status?.messages?.find((m) => m[0] === "execution_error");
                if (bad) throw new Error(bad[1].exception_message);
                return h.outputs?.[me]?.rotopick?.[0];
            }
            const q = await (await api.fetchApi("/queue")).json();
            gone = [...q.queue_running, ...q.queue_pending].some((x) => x[1] === job) ? 0 : gone + 1;
        }
    }
    find.addEventListener("click", async () => {
        view.classList.add("busy");
        find.disabled = true;
        info.textContent = "Looking through the clip…";
        // A job of its own with only this node and what feeds it. Not app.queuePrompt(): other node packs wrap that and
        // lose the "only this node" part (the whole workflow ran), and it moves the batch on to the next shot.
        try {
            const { output, workflow } = await app.graphToPrompt();
            const me = Object.keys(output).find((k) => k === String(node.id) || k.endsWith(":" + node.id));
            const part = {}, todo = me ? [me] : [];
            while (todo.length) {
                const id = todo.pop();
                if (part[id] || !output[id]) continue;
                part[id] = output[id];
                for (const v of Object.values(output[id].inputs)) if (Array.isArray(v) && v.length === 2) todo.push(String(v[0]));
            }
            if (!me) throw new Error("the node is switched off (bypassed or muted)");
            part[me] = { ...part[me], inputs: { ...part[me].inputs, only_find: true } };
            const job = (await api.queuePrompt(-1, { output: part, workflow })).prompt_id;
            const d = await result(job, me);
            if (!d) throw new Error("no shot came in (all done or left out?)");
            // something was added by a click while only some were picked: pick the new one too
            const k = parseKeep(W("keep")?.value), extra = d.names.map((t, i) => t === "clicked" ? i + 1 : 0).filter(Boolean);
            if (k.length && st.added) set("keep", [...new Set([...k, ...extra.slice(-st.added)])].sort((x, y) => x - y).join(","));
            st.added = 0;
            await show(d);
        } catch (e) {
            console.error("[RotoTools] find", e);
            node.rotoPick.failed();
            info.textContent = "Find did not work: " + (e?.response?.error?.message || e?.message || e);
        }
    });
    all.addEventListener("click", () => { set("keep", ""); draw(); });
    noClicks.addEventListener("click", () => {
        const k = parseKeep(W("keep")?.value), gone = (i) => st.data?.names[i - 1] === "clicked";
        if (k.some(gone)) set("keep", k.filter((i) => !gone(i)).join(","));      // their numbers go too
        set("clicks", ""); st.added = 0; st.stale = !!st.data; draw();
    });
    slider.addEventListener("input", () => { if (st.views.length > 1) { look(Number(slider.value)); st.moved = true; draw(); } });
    slider.addEventListener("change", () => {       // only one frame is known (a surface, or the result of a Run)
        if (st.views.length < 2) { set("pick_frame", Number(slider.value)); st.stale = true; draw(); }
    });
    for (const n of ["find", "keep", "pick_frame", "confidence", "also_hide"]) {
        const w = W(n);
        if (!w) continue;
        const cb = w.callback;
        w.callback = function () { const r = cb?.apply(this, arguments); if (n !== "keep") st.stale = !!st.data; draw(); return r; };
    }

    const widget = node.addDOMWidget("roto_pick_view", "rototools_pick", root, { serialize: false, hideOnZoom: false, getMinHeight: () => 260 });
    widget.serialize = false;
    node.rotoPick = { show, draw, toggle, st, failed: () => { view.classList.remove("busy"); find.disabled = false; } };
    node.setSize([Math.max(node.size[0], 520), Math.max(node.size[1], 680)]);
}

app.registerExtension({
    name: "rototools.RotoPick",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE) return;
        const created = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () { const r = created?.apply(this, arguments); setupNode(this); return r; };
        const executed = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (m) { const r = executed?.apply(this, arguments); if (m?.rotopick?.[0]) this.rotoPick?.show(m.rotopick[0]); return r; };
    },
    setup() {
        api.addEventListener("execution_error", () => { for (const n of app.graph?._nodes ?? []) n.rotoPick?.failed(); });
    },
});
