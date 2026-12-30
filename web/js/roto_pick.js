// ComfyUI-RotoTools: the panel of "Roto Pick (SAM 3.1)".
//   grid     all shots of Load Video Batch: click one to pick in it yourself, all others are automatic. GO
//   picker   those shots one by one: + Add / - Remove, live. GO saves the shot and shows the next
//   roto     your picks first, then the automatic ones
// What happens next is decided in ComfyUI (shot_plan.py), so the node in the graph and the App Mode view show the same.
import { app } from "../../../scripts/app.js";
import { api } from "../../../scripts/api.js";

const NODE = "RotoPick", LOADER = "LoadVideoBatchFolders";
const COLORS = [[60, 200, 90], [80, 150, 255], [255, 170, 40], [235, 90, 235], [40, 210, 220], [255, 90, 90],
    [165, 125, 255], [190, 225, 70], [255, 145, 190], [240, 215, 60]];
const CSS = `
.rtp { display:flex; flex-direction:column; width:100%; height:100%; box-sizing:border-box; font:12px sans-serif;
       color:#ddd; background:#1b1b1b; border-radius:6px; overflow:hidden; }
.rtp:focus { outline:none; }
.rtp [hidden] { display:none !important; }
.rtp-say { flex:0 0 auto; padding:8px 10px 2px; font-size:14px; line-height:1.35; color:#fff; }
.rtp-say small { display:block; font-size:12px; color:#aab; }
.rtp-go { flex:0 0 auto; display:block; width:calc(100% - 12px); min-height:46px; margin:6px; padding:6px 12px; border-radius:8px;
          border:2px solid #7be495; background:#1f8541; color:#fff; font:bold 18px/1.2 sans-serif; cursor:pointer; }
.rtp-go:hover { background:#27984c; }
.rtp-go:disabled { background:#2d322e; border-color:#4a524c; color:#b5bfb7; font-size:15px; cursor:default; }
.rtp-bar { display:flex; flex-wrap:wrap; align-items:center; gap:6px 8px; padding:4px 6px; background:#252525; flex:0 0 auto; }
.rtp-bar button { background:#383838; color:#ddd; border:1px solid #555; border-radius:4px; cursor:pointer; padding:3px 9px; font:inherit; }
.rtp-bar button:hover:not(:disabled) { border-color:#999; }
.rtp-bar button:disabled { opacity:.45; cursor:default; }
.rtp-bar button:focus-visible, .rtp-go:focus-visible, .rtp-tile:focus-visible { outline:2px solid #9cf; outline-offset:1px; }
.rtp-bar input[type=text] { flex:1 1 130px; min-width:90px; background:#141414; color:#eee; border:1px solid #555; border-radius:4px; padding:4px 7px; font:inherit; }
.rtp-bar input[type=range] { flex:1 1 90px; min-width:70px; }
.rtp-two { display:flex; border-radius:5px; overflow:hidden; border:1px solid #666; }
.rtp-bar .rtp-two button { border:0; border-radius:0; }
.rtp-two button.on { background:#2d5a8a; color:#fff; }
.rtp-bar .rtp-tool button { font-weight:bold; font-size:14px; padding:5px 14px; }
.rtp-tool .add.on { background:#1f8541; }
.rtp-tool .rem.on { background:#a33; }
.rtp-frame { min-width:74px; text-align:center; font-weight:bold; color:#fff; }
.rtp-pane { flex:1 1 0; min-height:0; display:flex; flex-direction:column; }
.rtp-view { flex:1 1 auto; min-height:120px; position:relative; background:#000; }
.rtp-view canvas { position:absolute; inset:0; width:100%; height:100%; object-fit:contain; cursor:crosshair; }
.rtp-msg { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; text-align:center;
           padding:16px; color:#bbb; pointer-events:none; font-size:14px; }
.rtp-work { flex:0 0 auto; height:20px; line-height:20px; padding:0 8px; position:relative; background:#202a33; color:#cde; font-size:11px; }
.rtp-work i { position:absolute; left:0; top:0; bottom:0; background:#2d5a8a; opacity:.6; transition:width .2s; }
.rtp-work span { position:relative; }
.rtp-chips { display:flex; flex-wrap:wrap; gap:4px; padding:4px 6px; background:#202020; flex:0 0 auto; min-height:22px; max-height:76px; overflow-y:auto; }
.rtp-chip { border:1px solid #555; border-radius:10px; padding:1px 8px; cursor:pointer; background:#333; color:#fff; font:inherit; }
.rtp-chip.cut { color:#f99; border-style:dashed; }
.rtp-scroll { flex:1 1 0; min-height:140px; overflow-y:auto; padding:6px; }
.rtp-grid { display:grid; gap:6px; }
.rtp-tile { position:relative; aspect-ratio:16/9; background:#000; border:3px solid #333; border-radius:5px; overflow:hidden; cursor:pointer; padding:0; }
.rtp-tile img, .rtp-tile video { position:absolute; inset:0; width:100%; height:100%; object-fit:contain; }
.rtp-tile:hover { border-color:#9cf; }
.rtp-tile.mine { border-color:#fb3; }
.rtp-tile.saved { border-color:#4c6; }
.rtp-tile.now { box-shadow:0 0 0 3px #6af; }
.rtp-tile.done img { opacity:.4; }
.rtp-tag { position:absolute; left:4px; top:4px; padding:1px 7px; border-radius:9px; background:rgba(40,40,40,.85); color:#ccc; font-size:11px; }
.mine .rtp-tag { background:#fb3; color:#000; font-weight:bold; }
.saved .rtp-tag { background:#4c6; }
.rtp-name { position:absolute; left:0; right:0; bottom:0; padding:1px 5px; background:rgba(0,0,0,.65); font-size:11px; white-space:nowrap;
            overflow:hidden; text-overflow:ellipsis; text-align:left; color:#ddd; }
.rtp-again { position:absolute; right:4px; top:4px; font-size:11px; background:#383838; color:#fff; border:1px solid #888; border-radius:4px; cursor:pointer; }
.rtp-empty { grid-column:1/-1; padding:24px; text-align:center; color:#aaa; font-size:14px; }
`;

const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
};
const button = (text, title, fn, cls) => {
    const b = el("button", cls, text);
    b.type = "button";
    b.title = title;
    b.addEventListener("click", fn);
    return b;
};
const many = (n, what) => `${n} ${what}${n === 1 ? "" : "s"}`;
const graph = () => app.rootGraph ?? app.graph;
const pickers = () => (graph()?._nodes ?? []).filter((n) => n.rotoPick);
const pkey = (p) => String(p).trim().replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();

// ---------------------------------------------------------------- what ComfyUI says (one state for all panels)
const plan = { phase: "idle", marks_rev: 0, marks: new Set(), saved: new Set(), bad: new Set(), queue: 0 };
const post = async (d) => {
    const r = await api.fetchApi("/rototools/plan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d) });
    if (!r.ok) throw new Error(`ComfyUI answered ${r.status}`);
    return r.json();
};
const redraw = () => {
    for (const n of pickers()) n.rotoPick.update();
    document.dispatchEvent(new CustomEvent("rototools-plan"));
};
let fetching = null;
async function fetchAll() {
    fetching ??= (async () => {
        try {
            const d = await (await api.fetchApi("/rototools/plan")).json();
            Object.assign(plan, d, { marks: new Set(d.marks), saved: new Set(d.saved), bad: new Set(d.bad) });
        } catch (e) { console.error("[RotoTools] plan", e); } finally { fetching = null; }
    })();
    await fetching;
    redraw();
}
function heard(d) {
    const stale = d.marks_rev !== plan.marks_rev, rev = plan.marks_rev;
    Object.assign(plan, d, { marks_rev: rev });
    if (stale) fetchAll(); else redraw();
}
// Showing a shot takes a job of the queue: put one back for each, so that Run's number still means that many videos
let owing = false;
async function payBack() {
    if (!plan.owed || owing || !pickers().length || plan.client && plan.client !== api.clientId) return;
    owing = true;
    try {
        const { n } = await post({ do: "claim", client: api.clientId });
        plan.owed = 0;
        if (n > 0) await app.queuePrompt(0, n);
    } catch (e) { console.error("[RotoTools] queue", e); } finally { owing = false; }
}

// ---------------------------------------------------------------- the shots of the batch
function batch() {
    const node = (graph()?._nodes ?? []).find((n) => n.type === LOADER && n.rototools && ![2, 4].includes(n.mode));
    if (!node) return null;
    const W = (n) => node.widgets.find((w) => w.name === n)?.value;
    const out = new Set(String(W("excluded") || "").split(/\r?\n/).filter((x) => x.trim()).map(pkey));
    const items = (node.rototools.state.data?.items ?? []).filter((i) => !out.has(pkey(i.path)));
    return { node, items, todo: items.filter((i) => !i.done || !W("skip_if_zip_exists")), groups: node.rototools.state.data?.groups ?? [] };
}
function counts() {
    const b = batch(), todo = b?.todo ?? [], mine = todo.filter((i) => plan.marks.has(i.key));
    const saved = mine.filter((i) => plan.saved.has(i.key)).length;
    return { batch: !!b, all: b?.items.length ?? 0, todo: todo.length, mine: mine.length, saved, ask: mine.length - saved, auto: todo.length - mine.length };
}

function setupNode(node) {
    if (!document.getElementById("rototools-pick-css")) {
        const s = el("style", null, CSS);
        s.id = "rototools-pick-css";
        document.head.appendChild(s);
    }
    // ---- the node's own settings: only four are of use here, behind "More settings"
    const MORE = ["kind", "confidence", "hide_margin", "also_hide"];
    let more = false;
    const settings = () => {
        for (const w of node.widgets ?? []) {
            if (w === node.rotoPick?.widget) continue;
            const hide = !(more && MORE.includes(w.name));
            w.rtpSize ??= { fn: w.computeSize };
            w.hidden = hide;
            w.options = w.options || {};
            w.options.hidden = hide;
            if (hide) w.computeSize = () => [0, -4];
            else if (w.rtpSize.fn) w.computeSize = w.rtpSize.fn;
            else delete w.computeSize;
        }
        node.graph?.setDirtyCanvas?.(true, true);
    };
    // the panel asks; workflows saved with the older switches must not go past it
    const ready = () => {
        for (const [n, v] of [["manual_pick", true], ["wait_for_go", true], ["only_find", false]]) {
            const w = node.widgets?.find((x) => x.name === n);
            if (w) w.value = v;
        }
        settings();
    };

    const root = el("div", "rtp"), say = el("div", "rtp-say"), goBtn = button("▶ GO", "", () => pressGo(), "rtp-go");
    const small = el("small");
    root.tabIndex = -1;

    // ---------------------------------------------------------------- the grid
    const gridPane = el("div", "rtp-pane"), gbar = el("div", "rtp-bar"), scroll = el("div", "rtp-scroll"), grid = el("div", "rtp-grid");
    const search = el("input"), size = el("input"), show = { all: null, mine: null };
    search.type = "text";
    search.placeholder = "Find a shot by name";
    size.type = "range";
    size.min = 90; size.max = 420; size.value = node.properties?.rototools_pick_tile || 170;
    size.title = "Size of the pictures";
    size.style.flex = "0 1 90px";
    let only = false;
    const filter = el("div", "rtp-two");
    show.all = button("All shots", "Show every shot", () => { only = false; update(); });
    show.mine = button("I pick", "Show only the shots you pick yourself", () => { only = true; update(); });
    filter.append(show.all, show.mine);
    const allAuto = button("All automatic", "Set every shot back to automatic", () => markAll(false));
    const queueMore = button("", "Put the other shots in the queue too", () => queueRest());
    const moreBtn = button("⚙ More settings", "Confidence, hide margin and other things to hide", () => { more = !more; settings(); }, "rtp-more");
    gbar.append(filter, search, allAuto, size, queueMore, moreBtn);
    scroll.append(grid);
    gridPane.append(gbar, scroll);
    const tileSize = () => {
        grid.style.gridTemplateColumns = `repeat(auto-fill, minmax(${size.value}px, 1fr))`;
        (node.properties ??= {}).rototools_pick_tile = Number(size.value);
    };
    size.addEventListener("input", tileSize);
    tileSize();
    search.addEventListener("input", () => update());

    const tiles = new Map();
    let sig = null;
    const media = (kind, path) => api.apiURL(`/rototools/batch/${kind}?path=${encodeURIComponent(path)}`);
    const locked = () => plan.phase === "pick";
    const doing = (p) => p.catch((e) => { console.error("[RotoTools]", e); small.textContent = "That did not work: " + e.message; });
    const mark = (keys, manual) => {
        for (const k of keys) plan.marks[manual ? "add" : "delete"](k);         // at once; ComfyUI confirms
        redraw();
        return doing(post({ do: "mark", keys, manual }));
    };
    const markAll = (manual) => mark((batch()?.items ?? []).map((i) => i.key).filter((k) => plan.marks.has(k) !== manual), manual);
    function tile(it, label) {
        const t = el("div", "rtp-tile"), img = el("img"), tag = el("span", "rtp-tag"), name = el("div", "rtp-name", it.name);
        t.tabIndex = 0;
        t.setAttribute("role", "button");
        img.loading = "lazy";
        img.alt = "";
        img.src = media("thumb", it.path);
        img.onerror = () => { img.style.visibility = "hidden"; };
        const again = button("✎ pick again", "Throw your saved pick away and show this shot once more", (e) => {
            e.stopPropagation();
            doing(post({ do: "again", key: it.key }));
        }, "rtp-again");
        t.append(img, name, tag, again);
        t.title = `${label ? label + " / " : ""}${it.name}\nClick: change between automatic and "I pick"`;
        let vid = null;
        t.addEventListener("mouseenter", () => {
            vid = el("video");
            Object.assign(vid, { src: media("video", it.path), muted: true, loop: true, autoplay: true, playsInline: true });
            t.insertBefore(vid, name);
        });
        t.addEventListener("mouseleave", () => { if (vid) { vid.pause(); vid.removeAttribute("src"); vid.load(); vid.remove(); vid = null; } });
        const flip = () => { if (!locked()) mark([it.key], !plan.marks.has(it.key)); };
        t.addEventListener("click", flip);
        t.addEventListener("keydown", (e) => { if (e.target === t && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); e.stopPropagation(); flip(); } });
        return { t, tag, again };
    }
    function drawGrid() {
        const b = batch(), items = b?.items ?? [], now = JSON.stringify(items.map((i) => i.path));
        if (now !== sig) {
            sig = now;
            tiles.clear();
            grid.textContent = "";
            for (const it of items) {
                const x = tile(it, b.groups[it.group]?.label);
                tiles.set(it.key, x);
                grid.append(x.t);
            }
            if (!items.length) grid.append(el("div", "rtp-empty", b ? "Add folders in the Load Video Batch node. All the shots show up here." : "Press Run: the video opens here."));
        }
        const text = search.value.trim().toLowerCase();
        for (const it of items) {
            const x = tiles.get(it.key), mine = plan.marks.has(it.key), saved = mine && plan.saved.has(it.key);
            if (!x) continue;
            x.t.classList.toggle("mine", mine);
            x.t.classList.toggle("saved", saved);
            x.t.classList.toggle("done", it.done);
            x.t.classList.toggle("now", plan.now?.key === it.key);
            const tag = it.done ? "✓ done" : (plan.bad.has(it.key) ? "⚠ could not be opened" : saved ? "✓ saved" : mine ? "I pick" : "automatic");
            if (x.tag.textContent !== tag) x.tag.textContent = tag;
            x.again.hidden = !saved || locked();
            x.t.hidden = only && !mine || !!text && !it.name.toLowerCase().includes(text);
        }
        show.all.classList.toggle("on", !only);
        show.mine.classList.toggle("on", only);
        filter.hidden = search.hidden = allAuto.hidden = size.hidden = !b;
        allAuto.disabled = !items.some((i) => plan.marks.has(i.key));
    }

    // ---------------------------------------------------------------- the picker
    const editPane = el("div", "rtp-pane"), ebar = el("div", "rtp-bar"), fbar = el("div", "rtp-bar"), view = el("div", "rtp-view");
    const chips = el("div", "rtp-chips"), work = el("div", "rtp-work"), fill = el("i"), workText = el("span");
    const canvas = el("canvas"), msg = el("div", "rtp-msg");
    let add = true, part = false;
    const tools = el("div", "rtp-two rtp-tool"), what = el("div", "rtp-two");
    const addB = button("+ Add", "Click a person or thing in the picture: it is found and coloured (key A)", () => tool(true), "add");
    const remB = button("− Remove", "Click something coloured: it is taken out (key R)", () => tool(false), "rem");
    const wholeB = button("Whole thing", "A click means the whole person or thing", () => { part = false; tool(add); });
    const partB = button("Only a part", "A click means just that part: a hat to add, or a bag to cut out of the person", () => { part = true; tool(add); });
    tools.append(addB, remB);
    what.append(wholeB, partB);
    const word = el("input");
    word.type = "text";
    word.title = "Type a name and press Enter: it is added or removed, like a click";
    word.addEventListener("keydown", (e) => {
        e.stopPropagation();
        if (e.key === "Enter" && word.value.trim()) { send({ do: "word", add, text: word.value.trim() }); word.value = ""; }
    });
    search.addEventListener("keydown", (e) => e.stopPropagation());
    const undoB = button("↶ Undo", "Take the last step back (Ctrl+Z)", () => send({ do: "undo" }));
    const clearB = button("Clear", "Remove everything you added in this shot", () => send({ do: "clear" }));
    const skipB = button("Make it automatic", "Do not pick in this shot: LTX decides. The next shot is shown", () => send({ do: "skip" }));
    ebar.append(tools, what, word, undoB, clearB, skipB);
    const slider = el("input"), where = el("span", "rtp-frame");
    slider.type = "range"; slider.min = 0; slider.step = 1;
    slider.title = "Move through the shot (or the arrow keys). You can add and remove on any frame";
    const step = (by) => go(st.want + by);
    fbar.append(button("◀", "One frame back (Shift: 10)", (e) => step(e.shiftKey ? -10 : -1)), slider,
        button("▶", "One frame on (Shift: 10)", (e) => step(e.shiftKey ? 10 : 1)), where);
    slider.addEventListener("input", () => go(Number(slider.value)));
    work.append(fill, workText);
    view.append(canvas, msg);
    editPane.append(ebar, view, work, fbar, chips);
    root.append(say, goBtn, gridPane, editPane);

    const st = { token: null, rev: -1, want: 0, at: -1, img: null, ids: null, idsOf: "", pics: [], hover: 0, wait: null, sent: false, going: false };
    const send = (d) => { st.sent = d.do === "skip"; return doing(post({ ...d, frame: st.want, shot: plan.shot?.key })); };
    function tool(a) {
        add = a;
        addB.classList.toggle("on", add);
        remB.classList.toggle("on", !add);
        wholeB.classList.toggle("on", !part);
        partB.classList.toggle("on", part);
        word.placeholder = add ? "or type what to add: person, bag, hair" : "or type what to remove";
    }
    tool(true);

    const load = (url) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url; });
    const pic = (f) => (st.pics[f] ??= load(api.apiURL(`/rototools/plan/frame?frame=${f}&v=${st.token}`)).catch((e) => { st.pics[f] = null; throw e; }));
    async function map(f, rev) {
        const [w, h] = plan.editor.size, i = await load(api.apiURL(`/rototools/plan/ids?frame=${f}&v=${st.token}-${rev}`));
        const c = el("canvas"), g = (c.width = w, c.height = h, c.getContext("2d", { willReadFrequently: true }));
        g.drawImage(i, 0, 0);
        const px = g.getImageData(0, 0, w, h).data, out = new Uint8Array(w * h);
        for (let k = 0; k < out.length; k++) out[k] = px[k * 4];
        return out;
    }
    // show the wanted frame with the newest colours; while the slider moves fast only the last one is drawn
    async function go(f) {
        const e = plan.editor;
        if (!e) return;
        st.want = Math.min(Math.max(Math.round(f), 0), e.frames - 1);
        slider.value = st.want;
        where.textContent = `${st.want + 1} / ${e.frames}`;
        if (st.going) return;
        st.going = true;
        try {
            for (let tries = 0; plan.editor && tries < 200; tries++) {
                const token = st.token, f = st.want, rev = plan.editor.rev, key = `${token}:${f}:${rev}`;
                if (st.idsOf === key) break;
                const [img, ids] = await Promise.all([pic(f), map(f, rev)]);
                if (st.token !== token) continue;
                Object.assign(st, { img, ids, at: f, idsOf: key });
                if (st.wait && rev > st.wait.rev) st.wait = null;
                draw();
            }
        } catch (err) {
            if (plan.editor) console.error("[RotoTools] picture", err);
        } finally { st.going = false; }
    }
    function draw() {
        const e = plan.editor;
        if (!st.img || !e) return;
        const [w, h] = e.size, g = canvas.getContext("2d");
        if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
        g.drawImage(st.img, 0, 0, w, h);
        const picked = e.things.filter((t) => t.pick), color = new Map(picked.map((t) => [t.id, COLORS[(t.id - 1) % COLORS.length]]));
        const o = g.getImageData(0, 0, w, h), d = o.data;
        for (let p = 0, i = 0; p < st.ids.length; p++, i += 4) {
            const id = st.ids[p], c = color.get(id);
            if (c) for (let k = 0; k < 3; k++) d[i + k] = d[i + k] * 0.5 + c[k] * 0.5;
            else if (id && id === st.hover && add) for (let k = 0; k < 3; k++) d[i + k] = d[i + k] * 0.7 + 76;
            else if (color.size) for (let k = 0; k < 3; k++) d[i + k] *= 0.6;       // what is not added steps back
        }
        g.putImageData(o, 0, 0);
        if (st.wait && st.wait.frame === st.at) {
            g.strokeStyle = st.wait.add ? "#6f8" : "#f77";
            g.lineWidth = 3;
            g.beginPath();
            g.arc(st.wait.x * w, st.wait.y * h, 11, 0, 7);
            g.stroke();
        }
        msg.textContent = "";
    }
    const spot = (e) => {
        if (!plan.editor || !canvas.width) return null;
        const [w, h] = plan.editor.size, r = canvas.getBoundingClientRect(), k = Math.min(r.width / w, r.height / h);
        const x = (e.clientX - r.left - (r.width - w * k) / 2) / k / w, y = (e.clientY - r.top - (r.height - h * k) / 2) / k / h;
        return x >= 0 && y >= 0 && x < 1 && y < 1 ? { x, y, id: st.ids?.[Math.floor(y * h) * w + Math.floor(x * w)] ?? 0 } : null;
    };
    canvas.addEventListener("click", (e) => {
        const p = spot(e);
        if (!p) return;
        root.focus({ preventScroll: true });
        st.wait = { ...p, add, frame: st.want, rev: plan.editor.rev };
        draw();
        send({ do: "point", x: p.x, y: p.y, add, part });
    });
    canvas.addEventListener("mousemove", (e) => { const id = part ? 0 : spot(e)?.id ?? 0; if (id !== st.hover) { st.hover = id; draw(); } });
    canvas.addEventListener("mouseleave", () => { st.hover = 0; draw(); });
    root.addEventListener("keydown", (e) => {
        if (editPane.hidden || e.target.tagName === "INPUT" && e.target.type === "text") return;
        const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key], k = e.key.toLowerCase();
        if (by) step(by * (e.shiftKey ? 10 : 1));
        else if (k === "z" && (e.ctrlKey || e.metaKey)) send({ do: "undo" });
        else if (k === "a" && !e.ctrlKey) tool(true);
        else if (k === "r" && !e.ctrlKey) tool(false);
        else return;
        e.preventDefault();
        e.stopPropagation();                     // ComfyUI would move the selected node
    });
    function drawEditor() {
        const e = plan.editor;
        const open = !!e && !st.sent;
        for (const b of ebar.querySelectorAll("button, input")) b.disabled = !open;
        if (!e) {
            st.token = null; st.ids = null;
            msg.textContent = plan.work?.text ? plan.work.text + " …" : "Opening the shot …";
            canvas.style.opacity = .25;
            work.style.visibility = "hidden";
            chips.textContent = "";
            return;
        }
        canvas.style.opacity = 1;
        if (e.token !== st.token) {
            Object.assign(st, { token: e.token, want: 0, at: -1, img: null, ids: null, idsOf: "", pics: [], wait: null, sent: false });
            slider.max = e.frames - 1;
            word.value = "";
            part = false;
            tool(true);
            const token = e.token;
            (async () => {                       // the other pictures ahead, a few at a time: smooth scrubbing
                for (let i = 0; i < e.frames && st.token === token; i += 6)
                    await Promise.all(Array.from({ length: Math.min(6, e.frames - i) }, (_, k) => pic(i + k).catch(() => {})));
            })();
        }
        undoB.disabled ||= !e.undo;
        clearB.disabled ||= !e.things.length;
        work.style.visibility = plan.work ? "visible" : "hidden";
        if (plan.work) {
            fill.style.width = `${Math.round((plan.work.part ?? 0) * 100)}%`;
            workText.textContent = `${plan.work.text}${plan.work.part != null ? " " + Math.round(plan.work.part * 100) + "%" : " …"}   (you can go on, GO does not wait for this)`;
        }
        chips.textContent = "";
        for (const t of e.things) {
            const c = button(`${t.cut ? "✂" : "✕"} ${t.name}${t.first > 0 ? ` · from frame ${t.first + 1}` : ""}`, t.cut ? "Put this piece back" : "Remove this", () => send({ do: "toggle", id: t.id }), "rtp-chip" + (t.cut ? " cut" : ""));
            if (t.pick) c.style.borderColor = `rgb(${COLORS[(t.id - 1) % COLORS.length].join(",")})`;
            chips.append(c);
        }
        go(st.want);
    }

    // ---------------------------------------------------------------- the line on top, and GO
    let starting = false;
    function texts() {
        const n = counts(), s = plan.shot, e = plan.editor, p = plan.phase, q = plan.queue;
        const order = (n.mine ? `${many(n.mine, "shot")} picked by you first, then ` : "") + `${n.auto} automatic`;
        if (starting) return ["Putting the shots in the queue …", "", "Starting …", false];
        if (p === "pick") {
            const at = s?.of > 1 || !s?.direct ? `Shot ${s?.at}/${s?.of}: ` : "";
            const have = e?.things.some((t) => t.pick), left = (s?.of ?? 1) - (s?.at ?? 1);
            const line = !e ? "" : e.said || "With + Add on, click what you want in the roto. Use − Remove for a mistake.";
            const cuts = e?.cuts?.length ? `  ⚠ There is a cut at frame ${e.cuts.map((c) => c + 1).join(", ")}: check that the right thing is coloured after it.` : "";
            return [`${at}${s?.name ?? ""}`, line + cuts, !e || st.sent ? "One moment …" : !have ? `${s.at}/${s.of}: first add something in the picture` :
                s.direct ? "▶ GO: roto this" : left > 0 ? `▶ GO: save ${s.at}/${s.of} and show the next` : `▶ GO: save ${s.at}/${s.of}, the last one`, !!e && have && !st.sent];
        }
        if (p === "ready") return ["Thanks, all your manual shots are saved.", `Press GO: ${order}.`, "▶ GO: start the roto", true];
        if (p === "run") return [plan.now ? `Roto: ${plan.now.name}` : "Roto is running", (plan.now ? (plan.now.how === "saved" ? "With your pick. The live preview can still show other things: they are cut away at the end. " : "Automatic, LTX decides. ") : "") +
            (n.batch ? `${n.todo} still to do.` : ""), "Roto is running", false];
        if (!n.batch) return ["Press Run to open the video here.", "", "▶ GO", false];
        if (!n.all) return ["No shots yet.", "Add folders in the Load Video Batch node.", "▶ GO", false];
        if (!n.todo) return ["All shots are done.", "Shots with a zip in the save folder are not made again.", "✓ Nothing left to do", false];
        const waiting = p === "mark" || q > 0;
        return [`${many(n.todo, "shot")} to do. Click the ones you want to pick by hand.`,
            n.ask ? `${n.ask} to pick by hand${n.saved ? `, ${n.saved} already saved` : ""}, ${n.auto} automatic.` :
                n.saved ? `Your ${n.saved} manual ${n.saved === 1 ? "shot is" : "shots are"} saved, ${n.auto} automatic.` : "No manual shots: LTX does all of them by itself.",
            n.ask ? `▶ GO: show me shot 1/${n.ask}` : waiting ? "▶ GO: start the roto" : `▶ GO: start all ${n.todo}`, true];
    }
    async function pressGo() {
        if (goBtn.disabled) return;
        goBtn.disabled = true;
        if (plan.phase === "pick") { st.sent = true; update(); return doing(post({ do: "go", phase: "pick", shot: plan.shot.key })); }
        if (plan.phase !== "idle" || plan.queue) return doing(post({ do: "go", phase: plan.phase === "idle" ? "mark" : plan.phase }));
        // nothing is in the queue: GO is Run for all shots
        const n = counts().todo;
        starting = true;
        update();
        try {
            if (await app.queuePrompt(0, 1) === false) throw new Error("ComfyUI did not take the job");
            await post({ do: "go", phase: "mark" });
            starting = false;
            update();
            if (n > 1) await app.queuePrompt(0, n - 1);
        } catch (e) { small.textContent = "GO did not work: " + (e?.message || e); } finally { starting = false; update(); }
    }
    async function queueRest() {
        const n = counts().todo - plan.queue;
        queueMore.disabled = true;
        try { if (n > 0) await app.queuePrompt(0, n); } finally { queueMore.disabled = false; }
    }

    function update() {
        const editing = plan.phase === "pick";
        if (!editing) st.sent = false;
        gridPane.hidden = editing;
        editPane.hidden = !editing;
        const [big, line, text, on] = texts();
        say.textContent = big;
        small.textContent = line;
        say.append(small);
        goBtn.textContent = text;
        goBtn.disabled = !on;
        goBtn.title = on ? "" : "GO lights up when it can be pressed";
        const n = counts(), missing = n.todo - plan.queue;
        queueMore.hidden = starting || !["mark", "ready", "run"].includes(plan.phase) || missing <= 0 || !n.batch;
        queueMore.textContent = `Only ${plan.queue} in the queue: add the other ${missing}`;
        if (editing) drawEditor(); else { st.token = null; drawGrid(); }
    }

    const widget = node.addDOMWidget("roto_pick_view", "rototools_pick", root, { serialize: false, hideOnZoom: false, getMinHeight: () => 380 });
    widget.serialize = false;
    node.rotoPick = { update, widget, ready, st, plan, counts, root };
    ready();
    update();
    node.setSize([Math.max(node.size[0], 620), Math.max(node.size[1], 720)]);
}

app.registerExtension({
    name: "rototools.RotoPick",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE) return;
        const created = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () { const r = created?.apply(this, arguments); setupNode(this); return r; };
        const configured = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () { const r = configured?.apply(this, arguments); this.rotoPick?.ready(); return r; };
    },
    setup() {
        api.addEventListener("rototools.plan", (e) => { heard(e.detail); payBack(); });
        api.addEventListener("status", (e) => {
            const q = e.detail?.exec_info?.queue_remaining;
            if (q != null && q !== plan.queue) { plan.queue = q; redraw(); }
        });
        api.addEventListener("reconnected", () => fetchAll());
        document.addEventListener("rototools-batch", () => { for (const n of pickers()) n.rotoPick.update(); });
        api.fetchApi("/queue").then((x) => x.json()).then((q) => { plan.queue = q.queue_running.length + q.queue_pending.length; redraw(); }).catch(() => {});
        fetchAll();
        setInterval(() => payBack(), 1500);      // when another workflow was open at that moment
    },
});
