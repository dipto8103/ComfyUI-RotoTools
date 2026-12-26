// ComfyUI-RotoTools: the picker on "Roto Pick (SAM 3.1)".
// Load video shows every frame (no SAM, seconds): scrub, click a person on any frame, Go. Find runs only this node too and
// numbers everybody in the clip. Each frame comes as a picture + a map of object numbers. Clicking an object puts it in /
// takes it out of `keep` (no new run needed); clicking where nothing was found adds a click point, which the next Find or
// Go turns into an object and follows to the start and to the end of the clip.
// "Wait for Go" ticked: ComfyUI's own Run stops at this node and shows who is there. Only the Go button lets a job through to LTX.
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
.rtp-go { flex:0 0 auto; display:block; width:calc(100% - 12px); min-height:46px; margin:6px; padding:6px 12px; border-radius:8px;
          border:2px solid #7be495; background:#23994a; color:#fff; font:bold 18px/1.2 sans-serif; cursor:pointer; }
.rtp-go:hover { background:#2bb558; }
.rtp-go:disabled { background:#2d322e; border-color:#4a524c; color:#a9b3ab; font-size:14px; cursor:default; }
.rtp-go.ready { animation:rtp-ready 1.6s ease-in-out infinite; }
@keyframes rtp-ready { 50% { box-shadow:0 0 0 4px rgba(123,228,149,.45); } }
@media (prefers-reduced-motion: reduce) { .rtp-go.ready { animation:none; box-shadow:0 0 0 3px rgba(123,228,149,.45); } }
.rtp-bar label { display:flex; align-items:center; gap:4px; cursor:pointer; white-space:nowrap; }
.rtp-bar button:disabled { opacity:.5; cursor:wait; }
.rtp-bar input[type=range] { flex:1 1 90px; min-width:70px; }
.rtp-frame { min-width:74px; text-align:center; font-weight:bold; color:#fff; }
.rtp:focus { outline:none; }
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
    const cw = W("clicks"), of = W("only_find"), wg = W("wait_for_go"), gw = W("go"), vw = W("clip");
    for (const w of [cw, of, wg, gw, vw]) if (w) { w.hidden = true; w.options = w.options || {}; w.options.hidden = true; w.computeSize = () => [0, -4]; }

    const root = el("div", "rtp"), bar = el("div", "rtp-bar"), view = el("div", "rtp-view"), chips = el("div", "rtp-chips");
    const load = el("button", "rtp-find", "🎞 Load video");
    load.title = "Show every frame of the video, without searching. Then move to any frame and click the person to roto";
    const find = el("button", "rtp-find", "🔍 Find");
    find.title = "Look through the whole clip for the words in `find` (only this node runs). Everybody gets a number, also who comes in later";
    const goBtn = el("button", "rtp-go", "▶ Go");
    goBtn.title = "Roto what is picked now. Nothing is rotoed before you press this";
    const wait = el("label"), tick = el("input");
    tick.type = "checkbox";
    wait.title = "On: Run only shows who is in the video and stops, until you press Go. Off: Run rotos straight away, " +
        "with the same words, numbers and clicks for every video (for big batches)";
    wait.append(tick, "Wait for Go");
    const all = el("button", null, "All"), noClicks = el("button", null, "Clear clicks");
    all.title = "Roto everything that was found";
    noClicks.title = "Forget the points you clicked";
    const slider = el("input");
    slider.type = "range";
    slider.min = 0;
    slider.step = 1;
    slider.title = "Move through the video, frame by frame (or the arrow keys); click a person on any frame";
    const back = el("button", null, "◀"), next = el("button", null, "▶"), where = el("span", "rtp-frame", "");
    back.title = "One frame back (left arrow; with Shift 10)";
    next.title = "One frame on (right arrow; with Shift 10)";
    const info = el("span", "rtp-info", "");
    const canvas = el("canvas"), msg = el("div", "rtp-msg", "Press Load video, move to any frame and click the person to roto, then press Go. Or press Find to number everybody.");
    bar.append(load, find, wait, all, noClicks, back, slider, next, where, info);
    view.append(canvas, msg);
    root.append(bar, goBtn, view, chips);      // Go is a wide bar of its own, always in sight above the picture
    root.tabIndex = -1;
    const st = { data: null, at: 0, want: 0, img: null, ids: null, w: 0, h: 0, centers: [], stale: false, moved: false, sent: false,
        ok: false, fresh: false, done: false,      // done: the video of this pick is finished, the next job would take another video
        // the video the numbers and clicks belong to: kept in the workflow, so that a pick saved with it is not used on another video
        get clip() { return vw?.value || ""; },
        set clip(v) { if (vw) vw.value = v; } };

    const clicks = () => { try { return JSON.parse(cw?.value || "[]"); } catch { return []; } };
    const only = () => clicks().filter((c) => c[2] && c[4] === 1);       // clicked before anything was searched: just these
    const chosen = () => {
        if (only().length && st.data?.chosen && !st.data.frames) return new Set(st.data.chosen);
        const n = st.data?.names.length ?? 0, k = parseKeep(W("keep")?.value).filter((i) => i <= n);
        return new Set(k.length || String(W("keep")?.value || "").trim() ? k : Array.from({ length: n }, (_, i) => i + 1));
    };

    function draw() {
        if (!st.img) return;
        const plain = st.data.frames, on = chosen(), g = canvas.getContext("2d"), { w, h } = st;
        canvas.width = w;
        canvas.height = h;
        g.drawImage(st.img, 0, 0, w, h);
        const o = g.getImageData(0, 0, w, h), d = o.data;
        for (let p = 0, i = 0; !plain && p < w * h; p++, i += 4) {
            const id = st.ids ? st.ids[p] : 0;
            if (id && on.has(id)) {
                const c = COLORS[(id - 1) % COLORS.length];
                for (let k = 0; k < 3; k++) d[i + k] = d[i + k] * 0.5 + c[k] * 0.5;
            } else {      // not picked: LTX will not see it as a subject
                const f = id ? 0.55 : 0.8;
                for (let k = 0; k < 3; k++) d[i + k] *= f;
            }
        }
        if (!plain) g.putImageData(o, 0, 0);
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
        const n = st.data.names.length, pts = clicks().filter((c) => c[2]), cuts = st.data.cuts ?? [];
        const missed = st.data.names.map((_, i) => i + 1).filter((i) => !on.has(i) && (st.data.first?.[i - 1] ?? 0) > st.data.at);
        const fr = (c) => (c[3] ?? st.data.at) + 1;
        where.textContent = `${st.want + 1} / ${st.data.total}`;
        syncGo();
        info.textContent = (st.sent ? "Roto is running with the pick you gave Go for. Changes now count for the next one. " : "") +
            (st.stale && !plain ? "Changed: press Find to see it, or just Go." :
            plain ? (pts.length ? `${pts.length} clicked (frame ${pts.map(fr).join(", ")}). Press Go: followed to the start and the end. Find shows the masks first.` :
                "Move to any frame and click the person to roto, then press Go.") :
                n ? `${st.data.waiting && !st.sent ? "Waiting for you: click who to roto, then press Go · " : ""}${on.size} of ${n} picked${st.data.kind ? " · " + st.data.kind.split(" (")[0] : ""}` +
                    (missed.length ? ` · not picked, comes in later: ${missed.join(", ")}` : "") :
                    "Nothing found: try another word or a lower confidence.") +
            (cuts.length ? ` · ⚠ CUT at frame ${cuts.map((c) => c + 1).join(", ")}: a person can be lost or mixed up there, use one clip per shot` : "");
    }

    // Go says what it will do, and is off when there is nothing to do it with
    function syncGo() {
        const d = st.data, n = d?.names.length ?? 0, clicked = clicks().some((c) => c[2]);
        tick.checked = !!wg?.value;
        const busy = view.classList.contains("busy"), off = W("manual_pick")?.value === false;
        goBtn.disabled = st.sent || st.done || busy || off || !d || !(clicked || (!d.frames && n));
        goBtn.classList.toggle("ready", !goBtn.disabled);
        goBtn.textContent = off ? "Automatic is on: press Run" : st.sent ? "Roto is running …" : busy ? "Looking at the video …" :
            st.done ? "✓ Done. Press Run for the next video" :
            !d ? "▶ GO   (first press Load video, Find or Run)" : goBtn.disabled ? "▶ GO   (first click who to roto in the picture)" :
                d.frames || st.stale ? "▶ GO: roto what I clicked" : `▶ GO: roto ${chosen().size} of ${n}`;
    }

    // the clicks the last run has turned into numbers become plain numbers in `keep`
    function settle(d) {
        if (!d?.clicks || !clicks().some((c) => c[4])) return;
        const stale = st.stale;
        set("pick_frame", d.at);                 // the numbers were given from this frame
        st.stale = stale;                        // so what is shown is still right
        set("keep", d.chosen.length === d.names.length ? "" : d.chosen.join(","));
        set("clicks", d.clicks.length ? JSON.stringify(d.clicks) : "");
    }

    function toggle(id) {
        if (!st.stale) settle(st.data);
        const n = st.data.names.length, typed = String(W("keep")?.value || "").trim();
        let k = chosen();
        if (!typed) k = new Set([id]);          // everything was picked: the first click picks just this one
        else if (k.has(id)) k.delete(id);
        else k.add(id);
        if (k.size === 0 || k.size === n) set("keep", "");
        else set("keep", [...k].sort((a, b) => a - b).join(","));
        draw();
    }

    const maps = new Map();                      // decoded number maps, the last 60 frames looked at
    function best(id) {
        const at = st.data.best?.[id - 1];
        if (!st.centers[id - 1] && at != null) go(at);
    }

    const url = (f) => api.apiURL(`/view?filename=${encodeURIComponent(f.filename)}&type=temp&subfolder=`);
    const loadImg = (f) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url(f); });
    async function decode(v, names) {
        const img = await (v.pic ??= loadImg(v.frame).catch((e) => { v.pic = null; throw e; }));
        if (maps.has(v)) return maps.get(v);
        const [w, h] = st.data.size, c = el("canvas"), out = { img, w, h, ids: null, centers: names.map(() => null) };
        if (v.ids) {
            const map = await loadImg(v.ids);
            c.width = w;
            c.height = h;
            const g = c.getContext("2d", { willReadFrequently: true });
            g.drawImage(map, 0, 0);
            const px = g.getImageData(0, 0, w, h).data, sx = [], sy = [], ct = [];
            out.ids = new Uint8Array(w * h);
            for (let i = 0; i < out.ids.length; i++) {
                const k = out.ids[i] = px[i * 4];
                if (k) { sx[k] = (sx[k] || 0) + i % w; sy[k] = (sy[k] || 0) + Math.floor(i / w); ct[k] = (ct[k] || 0) + 1; }
            }
            out.centers = names.map((_, i) => ct[i + 1] ? [sx[i + 1] / ct[i + 1], sy[i + 1] / ct[i + 1]] : null);
        }
        maps.set(v, out);
        if (maps.size > 60) maps.delete(maps.keys().next().value);
        return out;
    }
    // show this frame; while the slider is dragged fast only the last one asked for is drawn
    async function go(frame) {
        const d = st.data;
        if (!d) return;
        st.want = Math.min(Math.max(Math.round(frame), 0), d.total - 1);
        slider.value = st.want;
        where.textContent = `${st.want + 1} / ${d.total}`;
        if (st.going) return st.going;
        st.going = (async () => {
            try {
                for (let at = -1; at !== st.want;) {
                    if (st.data !== d) return;
                    at = st.want;
                    const v = await decode(d.views[at], d.names);
                    if (st.data !== d) return;
                    Object.assign(st, v, { at });
                    draw();
                }
            } finally { st.going = null; }
        })();
        return st.going;
    }
    async function show(d) {
        view.classList.remove("busy");
        load.disabled = find.disabled = false;
        // numbers and clicks belong to one video: when another one is shown, start with a clean pick
        // (clicks from a workflow saved before 0.7.1 do not say which video they were made on: those go too).
        // The node does the same with the job itself, see _other_clip
        if (d.waiting || d.frames || d.looked) { st.fresh = true; st.done = false; }
        if (d.other || (d.waiting || d.frames) && (st.clip ? d.clip !== st.clip : clicks().length)) {
            const old = clicks().length > 0;
            set("keep", "");
            set("clicks", "");
            d = old ? { ...d, clicks: null } : d;
        }
        if (d.clip) st.clip = d.clip;
        syncGo();
        if (d.off) { msg.textContent = "Switched OFF: LTX decides what to roto, as before."; msg.style.display = ""; return; }
        try {
            const stay = st.moved && st.data?.total === d.total ? st.want : d.at;        // stay where the user was looking
            while (st.going) { const g = st.going; st.data = null; await g.catch(() => {}); }
            maps.clear();
            Object.assign(st, { data: d, stale: false });
            slider.max = Math.max(d.total - 1, 0);
            await go(stay);
            msg.style.display = "none";
            (async () => {                       // fetch the other pictures ahead, a few at a time: smooth scrubbing
                for (let i = 0; i < d.views.length && st.data === d; i += 6) {
                    await Promise.all(d.views.slice(i, i + 6).map((v) => (v.pic ??= loadImg(v.frame)).catch(() => { v.pic = null; })));
                }
            })();
        } catch (e) {
            console.error("[RotoTools] pick preview", e);
            msg.textContent = "Preview not available, press Load video or Find.";
            msg.style.display = "";
        }
    }

    canvas.addEventListener("click", (e) => {
        if (!st.data) return;
        const r = canvas.getBoundingClientRect(), k = Math.min(r.width / st.w, r.height / st.h);
        const x = (e.clientX - r.left - (r.width - st.w * k) / 2) / k, y = (e.clientY - r.top - (r.height - st.h * k) / 2) / k;
        if (x < 0 || y < 0 || x >= st.w || y >= st.h) return;
        root.focus({ preventScroll: true });
        const id = st.ids?.[Math.floor(y) * st.w + Math.floor(x)];
        if (id && !e.shiftKey && !e.altKey) return toggle(id);
        let pts = clicks();
        const at = st.at, again = pts.findIndex((c) => c[2] && c[3] === at && Math.hypot(c[0] * st.w - x, c[1] * st.h - y) < 12);
        if (again >= 0 && !e.altKey) {           // clicked on its own mark: take it back, with its "not this" points
            let end = again + 1;
            while (end < pts.length && !pts[end][2]) end++;
            pts.splice(again, end - again);
        } else {
            // before a search: roto what is clicked and nothing else (1); after it: this one too (2)
            const first = st.data.frames || only().length > 0;
            if (first && !only().length) { set("keep", ""); pts = []; }
            pts.push([+(x / st.w).toFixed(4), +(y / st.h).toFixed(4), e.altKey ? 0 : 1, at, first ? 1 : 2, first && !e.shiftKey ? 0 : 1]);
        }
        set("clicks", pts.length ? JSON.stringify(pts) : "");
        st.stale = true;
        draw();
    });
    canvas.title = "Click a person or thing on any frame: it is followed to the start and to the end. Click again to take it out.  " +
        "Shift-click: only the exact thing under the mouse (a hat, not the whole person).  " +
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
    // A job of its own with only this node and what feeds it. Not app.queuePrompt(): other node packs wrap that and
    // lose the "only this node" part (the whole workflow ran), and it moves the batch on to the next shot.
    async function look(change) {
        const { output, workflow } = await app.graphToPrompt();
        const me = Object.keys(output).find((k) => k === String(node.id) || k.endsWith(":" + node.id));
        if (!me) throw new Error("the node is switched off (bypassed or muted)");
        output[me] = change(output[me]);
        const part = {}, todo = [me];
        while (todo.length) {
            const id = todo.pop();
            if (part[id] || !output[id]) continue;
            part[id] = output[id];
            for (const v of Object.values(output[id].inputs)) if (Array.isArray(v) && v.length === 2) todo.push(String(v[0]));
        }
        const d = await result((await api.queuePrompt(-1, { output: part, workflow })).prompt_id, me);
        if (!d) throw new Error("no shot came in (all done or left out?)");
        return d;
    }
    async function press(text, name, job) {
        view.classList.add("busy");
        load.disabled = find.disabled = true;
        syncGo();
        info.textContent = text;
        try { await job(); } catch (e) {
            console.error("[RotoTools]", name, e);
            node.rotoPick.failed();
            info.textContent = name + " did not work: " + (e?.response?.error?.message || e?.message || e);
        }
    }
    load.addEventListener("click", () => press("Loading the video…", "Load video", async () => {
        const d = await look((n) => ({ class_type: "RotoPickFrames", inputs: { images: n.inputs.images }, _meta: n._meta }));
        st.moved = st.moved && st.data?.total === d.total;
        await show(d);
    }));
    find.addEventListener("click", () => press("Looking through the clip…", "Find", async () => {
        const sent = cw?.value, d = await look((n) => ({ ...n, inputs: { ...n.inputs, only_find: true } }));
        if (cw?.value === sent && !d.other) settle(d);
        await show({ ...d, looked: true });
    }));
    // The whole workflow, through ComfyUI's own queue, so that every node shows its result. `go` is true in this one job only:
    // the widget itself stays off, so neither a saved workflow nor the Run button can start a roto by itself
    if (gw) gw.serializeValue = () => st.pass === true;
    goBtn.addEventListener("click", async () => {
        syncGo();
        if (goBtn.disabled) return;
        st.sent = st.pass = true;
        st.ok = st.fresh = false;
        draw();
        try {
            if (await app.queuePrompt(0, 1) === false) throw new Error("ComfyUI did not take the job");
        } catch (e) {
            console.error("[RotoTools] Go", e);
            st.sent = false;
            draw();
            info.textContent = "Go did not work: " + (e?.message || e);
        } finally { st.pass = false; }
    });
    tick.addEventListener("change", () => { set("wait_for_go", tick.checked); draw(); });
    all.addEventListener("click", () => { set("keep", ""); draw(); });
    noClicks.addEventListener("click", () => {
        const k = parseKeep(W("keep")?.value), gone = (i) => st.data?.names[i - 1] === "clicked";
        if (k.some(gone)) set("keep", k.filter((i) => !gone(i)).join(","));      // their numbers go too
        set("clicks", ""); st.stale = !!st.data; draw();
    });
    const step = (by) => { st.moved = true; go(st.want + by); };
    slider.addEventListener("input", () => { st.moved = true; go(Number(slider.value)); });
    back.addEventListener("click", (e) => step(e.shiftKey ? -10 : -1));
    next.addEventListener("click", (e) => step(e.shiftKey ? 10 : 1));
    root.addEventListener("keydown", (e) => {
        const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
        if (!by) return;
        e.preventDefault();
        e.stopPropagation();                     // ComfyUI would move the selected node
        step(by * (e.shiftKey ? 10 : 1));
    });
    for (const n of ["find", "keep", "pick_frame", "confidence", "also_hide", "manual_pick", "wait_for_go"]) {
        const w = W(n);
        if (!w) continue;
        const cb = w.callback;
        w.callback = function () { const r = cb?.apply(this, arguments); if (!["keep", "manual_pick", "wait_for_go"].includes(n)) st.stale = !!st.data; draw(); syncGo(); return r; };
    }

    const widget = node.addDOMWidget("roto_pick_view", "rototools_pick", root, { serialize: false, hideOnZoom: false, getMinHeight: () => 320 });
    widget.serialize = false;
    node.rotoPick = { show, draw, toggle, st, go, syncGo,
        failed: () => { view.classList.remove("busy"); load.disabled = find.disabled = false; syncGo(); },
        succeeded: () => { if (st.sent) st.ok = true; },
        ended: () => { if (st.sent) { st.sent = false; st.done = st.ok && !st.fresh; syncGo(); draw(); } } };
    syncGo();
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
        const each = (what) => { for (const n of (app.rootGraph ?? app.graph)?._nodes ?? []) n.rotoPick?.[what](); };
        api.addEventListener("execution_error", () => each("failed"));
        api.addEventListener("execution_success", () => each("succeeded"));
        // the queue is empty: the job of Go is over, also when it was stopped or taken out before it began
        api.addEventListener("status", (e) => { if (e.detail?.exec_info?.queue_remaining === 0) each("ended"); });
    },
});
