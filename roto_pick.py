# ComfyUI-RotoTools - Roto Pick / Roto Finish: choose WHAT gets rotoed.
#
# LTX-2.5 Alpha Gen mattes whatever it reads as the main subject and cannot be told which one. So the choice is made
# before it: SAM 3.1 (ComfyUI's own nodes) finds and tracks things by name, you keep the ones you want, and LTX is
# shown a video in which everything else that could be matted is painted away. The real background stays, because
# that is what lets LTX tell a strand of hair from what is behind it.
#
#   Roto Pick    video + SAM 3.1 -> "what LTX sees" + the pick (masks)
#   (LTX alpha gen as always)
#   Roto Finish  LTX matte + the pick -> RGBA of the pick only, old background colour removed from the soft edges
import json
import math
import os
import random
import time

import numpy as np
import torch
import torch.nn.functional as F

import folder_paths

if __package__:
    from .shot_plan import asks, given, plan
else:
    from shot_plan import asks, given, plan

WHOLE, PART, SURFACE = "whole person / thing", "part (hair, face, clothes, tattoo)", "surface (sky, floor, wall)"
KINDS = ["auto", WHOLE, PART, SURFACE]
SURFACE_WORDS = ("sky", "floor", "ground", "wall", "road", "street", "grass", "sand", "water", "sea", "snow", "ceiling",
                 "background", "carpet", "field", "beach")
# parts with real gaps in them: their holes stay open
OPEN_WORDS = ("hair", "curl", "beard", "moustache", "mustache", "fur", "feather", "tattoo", "lace", "net", "chain",
              "necklace", "jewel", "glasses", "ring", "strap", "belt", "veil")
COLORS = [(255, 70, 70), (60, 200, 90), (80, 130, 255), (255, 200, 40), (235, 90, 235), (40, 210, 220), (255, 145, 50),
          (165, 105, 255), (150, 235, 90), (255, 160, 190)]


# ---------------------------------------------------------------- small mask tools (B,H,W tensors, 0..1)
def grow(m, r):
    """dilate (r > 0) or erode (r < 0) by r px, round-ish: alternating square and cross steps"""
    x = m[:, None].float()
    for i in range(abs(int(r))):
        if r > 0:
            x = F.max_pool2d(x, 3, 1, 1) if i % 2 == 0 else torch.maximum(F.max_pool2d(x, (3, 1), 1, (1, 0)),
                                                                          F.max_pool2d(x, (1, 3), 1, (0, 1)))
        else:
            x = -F.max_pool2d(-x, 3, 1, 1) if i % 2 == 0 else -torch.maximum(F.max_pool2d(-x, (3, 1), 1, (1, 0)),
                                                                            F.max_pool2d(-x, (1, 3), 1, (0, 1)))
    return x[:, 0]


def blur(x, sigma):
    """gaussian blur of (B,C,H,W) or (B,H,W)"""
    if sigma <= 0:
        return x
    flat = x.ndim == 3
    x = x[:, None] if flat else x
    f = min(int(sigma // 4), x.shape[-1] // 16, x.shape[-2] // 16)
    if f > 1:                           # a wide blur looks the same made on a small picture, and is many times faster
        h, w = x.shape[-2:]
        y = F.avg_pool2d(F.pad(x, (0, -w % f, 0, -h % f), mode="replicate"), f)
        x = F.interpolate(blur(y, sigma / f), scale_factor=f, mode="bilinear", align_corners=False)[..., :h, :w]
        return x[:, 0] if flat else x
    r = max(1, int(math.ceil(3 * sigma)))
    r = min(r, x.shape[-1] - 1, x.shape[-2] - 1)
    t = torch.arange(-r, r + 1, device=x.device, dtype=x.dtype)
    g = torch.exp(-t * t / (2 * sigma * sigma))
    g = g / g.sum()
    c = x.shape[1]
    x = F.conv2d(F.pad(x, (r, r, 0, 0), mode="replicate"), g.view(1, 1, 1, -1).expand(c, 1, 1, -1), groups=c)
    x = F.conv2d(F.pad(x, (0, 0, r, r), mode="replicate"), g.view(1, 1, -1, 1).expand(c, 1, -1, 1), groups=c)
    return x[:, 0] if flat else x


def distance(m, limit):
    """px distance to the mask m (bool B,H,W), capped at limit: count of growing steps"""
    d = torch.full(m.shape, float(limit), device=m.device)
    x = m[:, None].float()
    d[m] = 0
    for i in range(1, int(limit)):
        x = F.max_pool2d(x, 3, 1, 1) if i % 2 else torch.maximum(F.max_pool2d(x, (3, 1), 1, (1, 0)),
                                                                 F.max_pool2d(x, (1, 3), 1, (0, 1)))
        d = torch.where((x[:, 0] > 0) & (d > i), torch.full_like(d, i), d)
    return d


def paint_away(img, hole):
    """fill the hole (B,H,W bool) of img (B,H,W,3) smoothly from what surrounds it: no texture, nothing to matte"""
    x = img.movedim(-1, 1)
    w = (~hole)[:, None].float()
    levels = [(x * w, w)]
    while min(levels[-1][1].shape[-2:]) > 3:
        a, b = levels[-1]
        levels.append((F.avg_pool2d(blur(a, 1.0), 2, ceil_mode=True, count_include_pad=False),
                       F.avg_pool2d(blur(b, 1.0), 2, ceil_mode=True, count_include_pad=False)))
    a, b = levels[-1]
    c = a / b.clamp_min(1e-4)
    for a, b in reversed(levels[:-1]):
        up = F.interpolate(c, size=b.shape[-2:], mode="bilinear", align_corners=False)
        c = a + up * (1 - b)
    m = hole[:, None].float()
    m = torch.maximum(m, blur(m, 1.2))
    return (x * (1 - m) + c * m).clamp(0, 1).movedim(1, -1)


# ---------------------------------------------------------------- SAM 3.1 through ComfyUI's own nodes
def _sam():
    try:
        from comfy_extras import nodes_sam3
    except Exception as e:
        raise RuntimeError("Roto Pick needs ComfyUI's SAM 3.1 nodes (ComfyUI 0.20 or newer): %s" % e)
    return nodes_sam3


def _result(out):
    return out.result if hasattr(out, "result") else out


_WHOLE_SAM = {}


def _loaded(model):
    """SAM as a model that sits on the graphics card in one piece. ComfyUI's newer way hands the weights over piece by
    piece on every frame, which made following people several times slower. Same weights, same result."""
    import weakref
    try:
        if not model.is_dynamic():
            return model
        inner, whole = _WHOLE_SAM.get("of", (lambda: None, None))
        if inner() is not model.model:
            whole = model.clone(disable_dynamic=True)
            _WHOLE_SAM["of"] = (weakref.ref(model.model), whole)
        return whole
    except Exception as e:      # an internal change in ComfyUI must not stop the roto
        print("[RotoPick] SAM stays in ComfyUI's own loading mode:", e)
        return model


def split_terms(text):
    """'person, red car; hair' -> ['person', 'red car', 'hair']"""
    out = []
    for t in (text or "").replace(";", ",").replace("\n", ",").split(","):
        t = " ".join(t.split()).strip()
        if t and t.lower() not in [o.lower() for o in out]:
            out.append(t)
    return out


def parse_numbers(text):
    """'1, 3-5' -> {1, 3, 4, 5}; empty = all"""
    got = set()
    for t in (text or "").replace(";", ",").replace(" ", ",").split(","):
        a, _, b = t.partition("-")
        if a.isdigit():
            got.update(range(int(a), (int(b) if b.isdigit() else int(a)) + 1))
    return got


def find_objects(model, clip, frame, term, confidence, limit=24):
    """everything called `term` in one frame (1,H,W,3): list of (H,W) bool, best first"""
    sam = _sam()
    # "term:N" asks for up to N finds. Never ":1": ComfyUI then sends the text "term:1" itself to SAM.
    cond = _cond(clip, term, limit)
    if presence(model, frame, cond) < 0.3:
        return []
    masks = _result(sam.SAM3_Detect.execute(model=model, image=frame, conditioning=cond, threshold=confidence,
                                            refine_iterations=2, individual_masks=True))[0]
    return dedupe([m > 0.5 for m in masks if float(m.sum()) > 40])


def presence(model, frame, cond):
    """SAM's own answer to 'is this in the picture at all?' (0..1). ComfyUI's node does not use it, which is why
    asking for a guitar in a kitchen 'finds' one."""
    import comfy.model_management as mm
    import comfy.utils
    sam = _sam()
    try:
        mm.load_model_gpu(model)
        dev, dt = mm.get_torch_device(), model.model.get_dtype()
        x = comfy.utils.common_upscale(frame[..., :3].movedim(-1, 1), 1008, 1008, "bilinear", crop="disabled").to(dev, dt)
        emb, mask, _ = sam._extract_text_prompts(cond, dev, dt)[0]
        p = model.model.diffusion_model(x, text_embeddings=emb, text_mask=mask, threshold=0.5)["presence"]
        return float(p.float().sigmoid().max()) if p is not None else 1.0
    except Exception as e:      # an internal change in ComfyUI must not stop the roto
        print("[RotoPick] presence check skipped:", e)
        return 1.0


def dedupe(masks, iou=0.6):
    """SAM can return the same person twice"""
    keep = []
    for m in masks:
        if all(float((m & k).sum()) / max(float((m | k).sum()), 1.0) <= iou for k in keep):
            keep.append(m)
    return keep


def segment_points(model, frame, pos, neg):
    """one object from clicks (0..1 coordinates)"""
    h, w = frame.shape[1:3]
    js = lambda ps: json.dumps([{"x": p[0] * w, "y": p[1] * h} for p in ps])
    m = _result(_sam().SAM3_Detect.execute(model=model, image=frame, positive_coords=js(pos), negative_coords=js(neg),
                                           refine_iterations=2, individual_masks=True))[0]
    return m[0] > 0.5


def _cond(clip, term, limit):
    return clip.encode_from_tokens_scheduled(clip.tokenize("%s:%d" % (term, max(2, limit))))


def track(model, images, masks, at):
    """follow objects (list of H,W bool on frame `at`) through the clip, back to the start and on to the end.
    Returns (B, objects, h, w) bool at SAM's own mask size."""
    from comfy.ldm.sam3.tracker import unpack_masks
    sam = _sam()
    init = torch.stack([m.float().cpu() for m in masks])
    k, dev = len(masks), _device()

    def run(clip):
        # without a text to look for: SAM would then overwrite the people it follows with what it finds, and in a hug
        # that is one blob of two. find_cast looks for new people instead.
        packed = _result(sam.SAM3_VideoTrack.execute(images=clip, model=model, initial_mask=init, conditioning=None,
                                                     detection_threshold=0.6, max_objects=0, detect_interval=4))[0]["packed_masks"]
        if packed is None:
            raise RuntimeError("Roto Pick: SAM lost everything right after the pick frame. Try another pick_frame.")
        # one frame at a time: small memory. The tracker's unsure areas come out as a fine grid of dots: decide by the
        # neighbourhood instead
        return torch.stack([(blur(unpack_masks(f.to(dev)).float(), 1.2) > 0.5)[:k].cpu() for f in packed])
    out = run(images[at:])
    if at > 0:
        back = room(at + 1, *images.shape[1:])                     # the same frames, last one first
        for f in range(at + 1):
            back[f] = images[at - f]
        out = torch.cat([run(back).flip(0)[:at], out], 0)
    return out


class Cast:
    """everything found anywhere in the clip, each followed through the whole of it. objs: [{term, at, mask}]; the
    tracks are kept as bits (a clip of 121 frames with 10 people would be over 1 GB otherwise)"""

    def __init__(self):
        self.objs, self.bits, self.size = [], [], 0

    def add(self, term, at, mask, tr):
        self.size = tr.shape[-1]
        self.objs.append({"term": term, "at": at, "mask": mask})
        self.bits.append(np.packbits(tr.numpy(), axis=-1))

    def one(self, i, frames=slice(None)):
        return torch.from_numpy(np.unpackbits(self.bits[i][frames], axis=-1, count=self.size).astype(bool))

    def tracks(self, ids):
        out = torch.zeros((len(self.bits[0]), len(ids), self.bits[0].shape[1], self.size), dtype=torch.bool)
        for k, i in enumerate(ids):
            out[:, k] = self.one(i)
        return out

    def join(self, i, tr):
        """tr is object i again (it had left the picture)"""
        old = self.one(i)
        self.bits[i] = np.packbits((old | (tr & ~old.any((1, 2))[:, None, None])).numpy(), axis=-1)

    def seen(self, i):
        """on which frames is it there? (B,) bool"""
        return self.bits[i].any((1, 2))


def find_cuts(images):
    """first frames of new shots inside the clip: a jump much bigger than the frames around it (a fast pan is a row of
    big jumps, so it does not count; brightness and contrast are taken out, so a flash of light does not either)"""
    x = images[:, ::16, ::16, :3].float().cpu()
    if len(x) < 3:
        return []
    x = x - x.mean((1, 2), keepdim=True)
    x = x / (x.flatten(1).std(1)[:, None, None, None] + 0.02)
    d = (x[1:] - x[:-1]).abs().flatten(1).mean(1).tolist()
    return [i + 1 for i, v in enumerate(d) if v > 0.4 and v > 3 * max(d[max(0, i - 2):i] + d[i + 1:i + 3])]


def more_people(model, clip, images, known, every=12):
    """is there a frame with more people than `known`? (a quick look at every 12th)"""
    for found in search_clip(model, {"person": _cond(clip, "person", 24)}, images[::every], 0.6):
        _, small, score = found["person"]
        if sum(float(x) >= 0.6 and float(m.sum()) > 0.0005 * m.numel() for m, x in zip(small, score)) > known:
            return True
    return False


def find_cast(model, clip, images, seeds, own, extra, confidence, part_of=(), every=6):
    """follow what was found on the pick frame, then look on every 6th frame for anything nobody is following yet
    (somebody who comes in later) and follow that from its clearest frame back to the start and on to the end, until
    nothing new is left. seeds: [(term, mask, at)]; own: the words to roto; extra: words that only get hidden (person,
    also_hide); part_of: those of `own` that are parts of a person (hair, tattoo)."""
    n, h, w = images.shape[:3]
    terms = list(own) + [t for t in extra if t not in own]
    cast = Cast()
    for at in sorted({a for _, _, a in seeds}):
        group = [(t, m) for t, m, a in seeds if a == at]
        tr = track(model, images, [m for _, m in group], at)
        for k, (t, m) in enumerate(group):
            cast.add(t, at, m, tr[:, k])
    idx = sorted(set(range(0, n, every)) | {n - 1})
    small = lambda m, size: F.adaptive_max_pool2d(m[None].float(), size)[0] > 0
    left = []                                    # [sample, term, small mask, score]
    for k, found in enumerate(search_clip(model, {t: _cond(clip, t, 24) for t in terms}, images[idx], max(confidence, 0.5))):
        for t, (_, sm, score) in found.items():
            left += [[k, t, m, float(x)] for m, x in zip(sm, score) if float(m.sum()) > 0.0005 * m.numel()]
    least = max(confidence, 0.5)
    strong = [c for c in left if c[3] >= least]
    cover = lambda i: {k: small(cast.one(i, slice(f, f + 1))[0], strong[0][2].shape[-2:]) for k, f in enumerate(idx)}
    covers = [cover(i) for i in range(len(cast.objs))] if strong else []
    overlap = lambda a, b: float((a & b).sum()) / max(float(a.sum()), 1.0)

    def news():
        out = []
        for c in strong:
            k, t, m, x = c
            # something to roto is only covered by the same word, somebody to hide by anything
            over = [cv[k] for cv, o in zip(covers, cast.objs) if o["term"] == t or (t not in own and o["term"] not in part_of)]
            if over and overlap(m, torch.stack(over).any(0)) >= 0.3:
                continue
            if t in part_of:                     # a second "tattoo" on somebody whose tattoo is known is a mistake
                mine = [i for i, o in enumerate(cast.objs) if o["term"] == t]
                owner = max((overlap(m, covers[i][k]), i) for i, o in enumerate(cast.objs) if o["term"] not in part_of) \
                    if any(o["term"] not in part_of for o in cast.objs) else (0, None)
                if owner[0] < 0.5 or any(overlap(covers[j][q], covers[owner[1]][q]) > 0.5 for j in mine for q in range(len(idx))
                                         if bool(covers[j][q].any())):
                    continue
            out.append(c)
        # one unclear look is not enough: seen on two looks in a row, or very clear
        return [c for c in out if c[3] >= 0.8 or any(abs(d[0] - c[0]) == 1 and d[1] == c[1] and overlap(c[2], d[2]) > 0.2 for d in out)]
    for _ in range(12):
        new = sorted(news(), key=lambda c: (c[1] in part_of, c[1] not in own, -c[3] * float(c[2].sum()) ** 0.5))    # people before parts
        if not new:
            break
        k = new[0][0]
        group = []
        for c in new:
            if c[0] == k and (c[1] in part_of) == (new[0][1] in part_of) and all(overlap(c[2], g[2]) < 0.5 for g in group):
                group.append(c)
        done = {id(c) for c in group}
        strong = [c for c in strong if id(c) not in done]
        for c in list(group):                    # "man" is somebody who was only known as a person to hide: now to roto
            same = [i for i, o in enumerate(cast.objs) if c[1] in own and c[1] not in part_of and o["term"] not in own
                    and float((c[2] & covers[i][k]).sum()) > 0.6 * float((c[2] | covers[i][k]).sum())]
            if same:
                cast.objs[same[0]].update(term=c[1], at=idx[k])
                group.remove(c)
        if not group:
            continue
        at, masks = idx[k], []
        for _, t, m, _x in group:
            sharp = [f.cpu() for f in find_objects(model, clip, images[at:at + 1, ..., :3], t, 0.4)]
            pair = match(m[None], torch.stack([small(f, m.shape[-2:]) for f in sharp])) if sharp else {}
            masks.append(sharp[pair[0]] if 0 in pair else
                         F.interpolate(m[None, None].float(), size=(h, w), mode="bilinear", align_corners=False)[0, 0] > 0.5)
        tr = track(model, images, masks, at)
        for j, (_, t, m, _x) in enumerate(group):
            mine, back = tr[:, j], None
            if t not in part_of:
                there, area = mine.any((1, 2)), mine.flatten(1).sum(1).clamp_min(1).float()
                # followed back or on, it lands on somebody known: the same person again, or the tracker jumped over
                for i, o in enumerate(cast.objs):
                    if o["term"] in part_of or (o["term"] != t and t in own):
                        continue
                    other = cast.one(i)
                    both = (mine & other).flatten(1).sum(1).float()
                    same = both > 0.6 * torch.maximum(area, other.flatten(1).sum(1).float())
                    if back is None and int(same.sum()) >= 5 and int(same.sum()) >= 0.6 * int((there & other.any((1, 2))).sum()):
                        back = i
                    mine = mine & ~other
                    mine[both > 0.5 * area] = False
            if back is not None:
                cast.join(back, mine)
                covers[back] = cover(back)
            elif bool(mine.any()):
                cast.add(t, at, masks[j], mine)
                covers.append(cover(len(cast.objs) - 1))
    return cast


def settle_people(tr, mine, rest):
    """shared and stray pieces (settle_overlaps, give_back_strays), one other person at a time: all the others taken
    together would look like one body with a lot of stray pieces. tr (B,objects,h,w) bool; returns pick, hide (B,h,w)."""
    pick, hide = tr[:, mine].any(1), tr[:, rest].any(1) if rest else torch.zeros_like(tr[:, 0])
    k = max(1, round(tr.shape[-1] / 336))
    small = torch.stack([F.avg_pool2d(f.float()[None], k)[0] >= 0.5 for f in tr])
    p0 = small[:, mine].any(1).numpy()
    near = (grow(torch.from_numpy(p0), 16) > 0).numpy()
    p1 = p0.copy()
    for i in rest:
        r = small[:, i].numpy()
        idx = np.nonzero((near & r).any((1, 2)))[0]
        if len(idx):
            a, b = settle_overlaps(p1[idx].copy(), r[idx].copy())
            p1[idx] = give_back_strays(a, b)[0]
    big = lambda m: F.interpolate(torch.from_numpy(m)[:, None].float(), size=tr.shape[-2:], mode="nearest")[:, 0] > 0
    pick = (pick & ~big(p0 & ~p1)) | big(p1 & ~p0)
    return swap_specks(pick, hide & ~pick)


def swap_specks(pick, hide, share=0.0004):
    """where two people cross, SAM leaves crumbs of one inside the other. A crumb (smaller than `share` of the picture)
    that touches the other side goes to the other side. (B,h,w) bool cpu"""
    from scipy import ndimage as nd
    least, eight = share * pick.shape[-1] * pick.shape[-2], np.ones((3, 3))
    pick, hide = pick.clone(), hide.clone()
    for t in range(len(pick)):
        p, q = pick[t].numpy(), hide[t].numpy()                        # views: changed in place
        if not (p.any() and q.any()):
            continue
        for a, b in ((q, p), (p, q)):
            lab, c = nd.label(a, structure=eight)
            if c < 2:
                continue
            size = np.bincount(lab.ravel())
            size[0] = 0
            near = np.unique(lab[nd.binary_dilation(b, structure=eight, iterations=2)])
            move = np.isin(lab, near[(near > 0) & (size[near] < least)])
            a[move] = False
            b[move] = True
        lab, c = nd.label(~(p | q))                                    # tiny holes that belong to nobody: the side around
        size = np.bincount(lab.ravel())
        tiny = np.isin(lab, np.nonzero(size < least)[0]) & (lab > 0)
        if tiny.any():
            more = nd.uniform_filter(p.astype(np.float32), 9) >= nd.uniform_filter(q.astype(np.float32), 9)
            p[tiny & more] = True
            q[tiny & ~more] = True
    return pick, hide


def match(tracks, finds, least=0.5):
    """pair tracked objects with what SAM finds on the same frame, best overlap first. Both (n,h,w) bool."""
    if not len(tracks) or not len(finds):
        return {}
    a, b = tracks.flatten(1).float(), finds.flatten(1).float()
    inter = a @ b.T
    iou = inter / (a.sum(1)[:, None] + b.sum(1)[None] - inter).clamp_min(1)
    pairs = {}
    while True:
        v, k = iou.flatten().max(0)
        if float(v) < least:
            return pairs
        i, j = int(k) // iou.shape[1], int(k) % iou.shape[1]
        pairs[i] = j
        iou[i], iou[:, j] = -1, -1


def search_clip(model, conds, images, confidence, fine=(), size=288, order=None):
    """look for every term on every frame (in this order), reading each frame only once (the reading is the slow part).
    yields {term: (outline([i, ..]) -> (H,W) bool cpu, small masks (n,size,size) bool cpu, scores)}. Finds below `confidence`
    (down to 60 % of it) are returned too: they only count for things already being followed.
    fine: terms whose outlines get a second, close-up look (one more reading, only for the finds that are used)."""
    import comfy.model_management as mm
    import comfy.utils
    sam = _sam()
    mm.load_model_gpu(model)
    dev, dt = mm.get_torch_device(), model.model.get_dtype()
    net = model.model.diffusion_model
    det = net.detector
    bb = det.backbone["vision_backbone"]
    resize = det.backbone["language_backbone"]["resizer"]
    words = {}
    for t, c in conds.items():
        emb, mask, _ = sam._extract_text_prompts(c, dev, dt)[0]
        words[t] = (resize(emb), mask)
    n, h, w = images.shape[:3]
    order = range(n) if order is None else order
    bar = comfy.utils.ProgressBar(len(order))

    def outline(image, logits, boxes, close):
        def get(ids):
            """the finds `ids` as one mask, with one close-up look for all of them together"""
            one = logits[ids].amax(0)
            if close:
                box = torch.cat([boxes[ids][:, :2].amin(0), boxes[ids][:, 2:].amax(0)]) * torch.tensor([w, h, w, h], device=dev)
                return (sam._refine_mask(net, image, one.to(dt), box, h, w, dev, dt, 1)[0] > 0.5).cpu()
            return (F.interpolate(one[None, None], size=(h, w), mode="bilinear", align_corners=False)[0, 0] > 0).cpu()
        return get
    for f in order:
        x = comfy.utils.common_upscale(images[f:f + 1, ..., :3].movedim(-1, 1), 1008, 1008, "bilinear", crop="disabled")
        seen = bb.trunk(x.to(dev, dt))
        out = {}
        for t, (emb, mask) in words.items():
            r = det.forward_from_trunk(seen, emb, mask)
            p = r["scores"][0].float().sigmoid().flatten()
            keep = (p > confidence * 0.6).nonzero()[:, 0]
            keep = keep[p[keep].argsort(descending=True)][:24]
            logits = r["masks"][0][keep].float()
            small = F.interpolate(logits[:, None], size=(size, size), mode="bilinear", align_corners=False)[:, 0] > 0
            good = [i for i in range(len(keep)) if bool(small[i].any())]
            kept = []
            for i in good:                       # the same thing found twice
                if all(float((small[i] & small[k]).sum()) <= 0.6 * float((small[i] | small[k]).sum()) for k in kept):
                    kept.append(i)
            out[t] = (outline(images[f], logits[kept], r["boxes"][0][keep][kept].float(), t in fine),
                      small[kept].cpu(), p[keep][kept].cpu())
        bar.update(1)
        yield out


def follow(model, clip, images, objs, at, picked, confidence, fine=(), whole=True, tr=None, also=()):
    """(B,H,W) bool masks of the picked and of the hidden objects through the whole clip.
    objs: [(term or None, mask on frame `at`, None if it is not there yet)]; tr: their tracks (B,objects,h,w), needed as
    soon as only some of a kind are picked; also: words to hide even when nothing called so is known yet. What was measured on 5 s clips:
      * the tracker keeps whole people apart even in a tight hug, where searching for "person" finds one merged blob;
      * on parts (hair) the tracker leaks onto the face within 2 s, while searching for the word on every frame stays
        clean, but does not know whose hair it is.
    So: whole things of which some are picked and some are not: the tracker (one reading per frame). Everything else: the
    search on every frame, with the tracker only to tell which is whose. Something that enters later is hidden, or
    picked when all of its kind are."""
    n, h, w = images.shape[:3]
    by_term = {}
    for i, (t, _) in enumerate(objs):
        by_term.setdefault(t, []).append(i)
    mixed = [t for t, ids in by_term.items() if t is None or 0 < sum(i in picked for i in ids) < len(ids)]
    if whole and mixed:
        pick, hide = [], []
        a, b = settle_people(tr, sorted(picked), [i for i in range(len(objs)) if i not in picked])
        b = b & ~a
        full = lambda m: F.interpolate(m[:, None].float(), size=(h, w), mode="bilinear", align_corners=False)[:, 0] > 0.5
        for s in _batches(n):
            pick.append(full(a[s]))
            hide.append(full(b[s]))
        return steady(torch.cat(pick), images), steady(torch.cat(hide), images)
    for t in also:                               # somebody who is not there on the pick frame, but comes in later
        if t.lower() not in [str(o).lower() for o in by_term]:
            by_term[t] = []
    by_term = dict(sorted(by_term.items(), key=lambda x: not any(i in picked for i in x[1])))         # the picked ones first
    later = {t: [i for i in ids if objs[i][1] is None] for t, ids in by_term.items()} if tr is not None else {}
    size = tr.shape[-1] if tr is not None else 288
    pick, hide = torch.zeros((n, h, w), dtype=torch.bool), torch.zeros((n, h, w), dtype=torch.bool)
    up = lambda m: F.interpolate(m[None, None].float(), size=(h, w), mode="bilinear", align_corners=False)[0, 0] > 0.5
    conds = {t: _cond(clip, t, 24) for t in by_term if t is not None}
    order = list(range(at, n)) + list(range(at - 1, -1, -1))        # from the pick frame outwards: `last` stays valid
    # where each picked part is on the pick frame
    here = {t: [objs[i][1] for i in by_term[t] if objs[i][1] is not None] for t in fine if t in by_term and t not in mixed}
    last, gone = {t: F.interpolate(torch.stack(ms).any(0)[None, None].float(), size=(size, size), mode="area")[0, 0] > 0.4
                  for t, ms in here.items() if ms}, {}
    for k, found in zip(order, search_clip(model, conds, images, confidence, fine, size, order)):
        if at and k == at - 1:
            last, gone = dict(first), {}
        got = []                                                   # the finds picked on this frame
        for t, ids in by_term.items():
            outline, small, score = found[t] if t is not None else (None, torch.zeros((0, size, size), dtype=torch.bool), [])
            sure = [i for i in range(len(small)) if float(score[i]) >= confidence]
            if t not in mixed:                                     # all picked or all hidden: no need to know who
                old, mine = last.get(t), any(i in picked for i in ids)
                if not mine:                                       # a picked "man" is found as a "person" too: hiding that
                    use = [i for i in sure if not got              # one would paint away a thin rim around him
                           or float((small[i] & torch.stack(got).any(0)).sum()) <= 0.7 * float(small[i].sum())]
                elif t not in fine or old is None:
                    use = sure
                else:                                              # a picked part goes on from where it was: a second
                    near = grow(old[None], size // 40)[0] > 0      # "tattoo" showing up elsewhere is a mistake
                    if later.get(t):                               # (unless it is on somebody who came in later)
                        near = near | tr[k, later[t]].any(0)
                    use = [i for i in range(len(small)) if float((small[i] & near).sum()) > 0.5 * float(small[i].sum())]
                    gone[t] = 0 if use else gone.get(t, 0) + 1
                    if gone[t] > 12 and sure:                      # really lost (hidden for a while): the best find
                        use = sure[:len(ids)]
                if use:
                    (pick if mine else hide)[k] |= outline(use)
                    last[t] = small[use].any(0)
                    if mine:
                        got.append(last[t])
                continue
            mine = tr[k, ids]
            pairs = match(mine, small)
            for out, side in ((pick, True), (hide, False)):
                here = [a for a, i in enumerate(ids) if (i in picked) == side]
                paired = [pairs[a] for a in here if a in pairs]
                if paired:
                    out[k] |= outline(paired)
                    if side:
                        got.append(small[paired].any(0))
                for a in here:
                    if a not in pairs and bool(mine[a].any()):
                        out[k] |= up(mine[a])
            known = mine.any(0)
            for b in sure:                                         # somebody new
                if b not in pairs.values() and float((small[b] & known).sum()) < 0.3 * max(float(small[b].sum()), 1.0):
                    hide[k] |= outline([b])
        if k == at:
            first = dict(last)
    return steady(pick, images), steady(hide, images)


def drop_specks(m, share=0.004):
    """islands smaller than `share` of the frame's mask are SAM noise, not a part of anything. (B,H,W) bool cpu"""
    from scipy import ndimage as nd
    h = m.shape[1]
    k = max(1, round(h / 360))
    small = (F.max_pool2d(m[:, None].float(), k, ceil_mode=True)[:, 0] > 0).numpy()
    out = m.clone()
    for t in range(len(m)):
        lab, c = nd.label(small[t], structure=np.ones((3, 3)))
        if c < 2:
            continue
        size = np.bincount(lab.ravel())
        size[0] = 0
        bad = np.nonzero((size > 0) & (size < share * size.sum()))[0]
        if len(bad):
            gone = torch.from_numpy(np.isin(lab, bad)).repeat_interleave(k, 0).repeat_interleave(k, 1)
            out[t] &= ~gone[:h, :m.shape[2]]
    return out


def close_holes(m, share=0.05):
    """SAM leaves the lips out of a face, or a button out of a shirt: holes with the part all around them and smaller
    than `share` of it are filled. (B,H,W) bool cpu"""
    from scipy import ndimage as nd
    out = m.clone()
    for t in range(len(m)):
        x = m[t].numpy()
        lab, c = nd.label(nd.binary_fill_holes(x) & ~x)
        if not c:
            continue
        size = np.bincount(lab.ravel())
        size[0] = 0
        out[t] |= torch.from_numpy(((size > 0) & (size < share * x.sum()))[lab])
    return out


def steady(m, images=None, other=0.10):
    """a pixel that is on or off for a single frame only is a mistake of that frame: vote with both neighbours. Unless
    something else is really there on that frame: a hand that moves fast across the hair. That shows in the blurred
    picture (skin instead of hair), which a moving camera or moving texture hardly changes."""
    if len(m) < 3:
        return m
    dev, out = _device(), m.clone()
    size = lambda t: F.interpolate(t, scale_factor=min(1.0, 270 / min(m.shape[1:])), mode="area")
    for s in _batches(len(m) - 2):
        a, b, c = (m[s.start + k:s.stop + k].to(dev) for k in (0, 1, 2))
        odd = (a == c) & (a != b)
        if images is not None and bool(odd.any()):
            x = size(images[s.start:s.stop + 2, ..., :3].to(dev).float().movedim(-1, 1))
            x = blur(x, 3.0)
            changed = torch.minimum((x[1:-1] - x[:-2]).abs().amax(1), (x[1:-1] - x[2:]).abs().amax(1))[:, None]
            odd &= F.interpolate(changed, size=m.shape[1:], mode="bilinear", align_corners=False)[:, 0] < other
        out[s.start + 1:s.stop + 1] = (b ^ odd).to(m.device)
    return out


def settle_overlaps(pick, rival):
    """What SAM gives to both (a hand on somebody's shoulder): the outline of a body includes what lies on it, the
    outline of a hand does not include the body under it. So a shared piece belongs to the one it is LESS surrounded
    by. A hand SAM is unsure about is no solid piece but a cloud of dots, some shared and some not: there the dots that
    are not shared tell whose it is. (B,H,W) numpy bool; changes both in place, they no longer overlap afterwards."""
    from scipy import ndimage as nd
    for t in range(len(pick)):
        both = pick[t] & rival[t]
        if not both.any():
            continue
        cloud = nd.binary_closing(np.pad(both, 4), np.ones((3, 3)), iterations=3)[4:-4, 4:-4] & (pick[t] | rival[t]) | both
        lab, _ = nd.label(cloud)
        size = np.bincount(lab.ravel())
        for c, box in enumerate(nd.find_objects(lab), 1):
            y0, y1 = max(box[0].start - 8, 0), box[0].stop + 8
            x0, x1 = max(box[1].start - 8, 0), box[1].stop + 8
            m = lab[y0:y1, x0:x1] == c
            theirs = False
            if size[c] >= 30:
                ring = nd.binary_dilation(m, iterations=6) & ~m
                p, r = pick[t, y0:y1, x0:x1], rival[t, y0:y1, x0:x1]
                theirs = (p & ~r)[ring].mean() > (r & ~p)[ring].mean() + 0.1
                dots_p, dots_r = int((p & ~r)[m].sum()), int((r & ~p)[m].sum())
                if dots_p + dots_r > 0.06 * size[c]:
                    theirs = dots_r > dots_p
            (pick if theirs else rival)[t, y0:y1, x0:x1][m] = False
            (rival if theirs else pick)[t, y0:y1, x0:x1][m] = True
    return pick, rival


def give_back_strays(pick, rival, share=0.6):
    """SAM sometimes gives a hand of the pick to somebody else. A piece of a rival that is cut off from that rival's
    body, far away from it, and whose labelled neighbourhood is mostly the pick goes back to the pick. (There is often
    an unlabelled gap around such a piece.) A piece NEAR that body stays theirs: it is a real hand reaching over the
    pick, its arm hidden behind something. So does a big piece: a head above somebody's arm is no stray.
    (B,H,W) numpy bool; changes both in place."""
    from scipy import ndimage as nd
    for t in range(len(pick)):
        lab, n = nd.label(rival[t])
        if n < 2:
            continue
        size = np.bincount(lab.ravel())
        size[0] = 0
        main, away = int(size.argmax()), None
        for c, box in enumerate(nd.find_objects(lab), 1):
            if c == main or box is None:
                continue
            y0, y1 = max(box[0].start - 14, 0), box[0].stop + 14
            x0, x1 = max(box[1].start - 14, 0), box[1].stop + 14
            m = lab[y0:y1, x0:x1] == c
            if size[c] >= 30 and (box[0].start == 0 or box[1].start == 0 or box[0].stop == lab.shape[0]
                                  or box[1].stop == lab.shape[1]):
                continue                                           # it comes in from outside the picture: no stray
            ring = nd.binary_dilation(m, iterations=12) & ~m
            mine = float(pick[t, y0:y1, x0:x1][ring].mean()) if ring.any() else 0.0
            body = float((lab[y0:y1, x0:x1] == main)[ring].mean()) if ring.any() else 0.0
            yes = size[c] < 30 or (size[c] < 0.25 * size[main] and mine > 0.15 and mine / max(mine + body, 1e-6) > share)
            if yes and size[c] >= 30:
                if away is None:
                    away = nd.distance_transform_edt(lab != main)
                yes = float(away[y0:y1, x0:x1][m].min()) > 1.5 * math.sqrt(float(size[c]))
            if yes:
                rival[t, y0:y1, x0:x1][m] = False
                pick[t, y0:y1, x0:x1][m] = True
    return pick, rival


# ---------------------------------------------------------------- what LTX gets to see
def _device():
    try:
        import comfy.model_management as mm
        return mm.get_torch_device()
    except Exception:
        return torch.device("cpu")


def _free_memory():
    """bytes that can still be used: RAM, and on Windows also what it may still promise to programs (the commit limit)"""
    import psutil
    free = psutil.virtual_memory().available
    if os.name == "nt":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(x, ctypes.c_ulonglong) for x in (
                "ram", "free_ram", "commit", "free_commit", "virtual", "free_virtual", "extended")]
        s = Status(size=ctypes.sizeof(Status))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            free = min(free, s.free_commit)
    return free


def room(*shape, spare=8 << 30):
    """an empty float tensor for a whole clip. When a long shot would fill the memory (less than `spare` bytes left), it lies
    in a file in ComfyUI's temp folder instead, which disappears by itself with the tensor"""
    need = 4 * math.prod(shape)
    if need > 1 << 30:
        try:
            import shutil
            import tempfile
            folder = folder_paths.get_temp_directory()
            if _free_memory() < need + spare:
                os.makedirs(folder, exist_ok=True)
                if shutil.disk_usage(folder).free > need + spare:
                    with tempfile.TemporaryFile(dir=folder) as f:
                        return torch.from_numpy(np.memmap(f, np.float32, "w+", shape=shape))
        except Exception as e:
            print("[RotoTools] no temp file for a long shot, using memory:", e)
    return torch.empty(shape)


def _batches(n, size=8):
    return [slice(i, min(i + size, n)) for i in range(0, n, size)]


def build_view(images, pick, hide, margin):
    """the clip with everything in `hide` painted away (grown by margin px), never over the pick"""
    dev = _device()
    if not bool(hide.any()):
        return images[..., :3]
    out = room(*images.shape[:3], 3)
    for s in _batches(images.shape[0]):
        x = images[s][..., :3].to(dev).float()
        p, q = pick[s].to(dev), hide[s].to(dev)
        if bool(q.any()):
            x = paint_away(x, (grow(q, margin) > 0) & ~(grow(p, 1) > 0))
        out[s] = x.cpu()
    return out


# ---------------------------------------------------------------- the final matte
def belongs(pick, hide, reach, soft=1.0):
    """0..1: does a soft-edge pixel belong to the pick? Yes when it is nearer to the pick than to what is hidden,
    and not farther than `reach` from the pick."""
    limit = int(reach) + 8
    dp, dq = distance(pick, limit), distance(hide, limit)
    w = ((dq - dp) / 2 + 0.5).clamp(0, 1) * ((reach - dp) / 6).clamp(0, 1)
    return blur(w, soft)


def spread(src, mask, sizes=(1.5, 3, 6, 12, 24)):
    """carry the colours inside mask (B,1,H,W) outwards: the nearest first, wider only where nothing was found yet"""
    est, got = torch.zeros_like(src), torch.zeros_like(mask)
    for s in sizes:
        w = blur(mask, s)
        take = (w > 0.02).float() * (1 - got)
        est = est + blur(src * mask, s) / w.clamp_min(1e-5) * take
        got = got + take
    return est, got


def calm(x, back, px=1.0):
    """0..1: is the background around here one plain colour (a wall, a sky)? Only then does "this pixel has the colour of
    the background" prove a gap; among trees every colour turns up. x (B,3,H,W), back (B,1,H,W)"""
    f = max(1, min(8, round(4 * px), x.shape[-2] // 16, x.shape[-1] // 16))     # a wide look: a small picture is enough
    n = F.avg_pool2d(back, f, ceil_mode=True)
    y = F.avg_pool2d(torch.cat([x, x * x], 1) * back, f, ceil_mode=True) / n.clamp_min(1e-5)
    est, _ = spread(y, n, [s * px / f for s in (24, 48, 96)])
    est = F.interpolate(est, size=x.shape[-2:], mode="bilinear", align_corners=False)
    mean, square = est[:, :3], est[:, 3:]
    rough = (square - mean * mean).clamp_min(0).sum(1, keepdim=True).sqrt()
    return ((0.17 - rough) / 0.07).clamp(0, 1)


def keep_solid(alpha, pick, rgb, px=1.0, hide=None, loose=False):
    """LTX makes dark hair in front of dark trees half see-through, over the whole head. Deep inside SAM's outline a half
    clear pixel becomes solid. Not in front of a plain wall that looks different from the hair: there LTX sees well, and
    half clear means a gap between curls. loose: the pick itself is hair or the like, there a single pixel with the
    colour of the wall is a gap too."""
    x, a, p = rgb.movedim(-1, 1), alpha[:, None], pick[:, None].float()
    inside = blur((grow(pick, -max(1, round(4 * px))) > 0)[:, None].float(), 1.5 * px)
    back = (a <= 0.02).float() * (1 - p)
    plain = calm(x, back if hide is None else back * (~hide[:, None]).float(), px)
    behind, seen = spread(x, back, [s * px for s in (3, 6, 12, 24, 48, 96)])
    other = (((x - behind).square().sum(1, keepdim=True).sqrt() - 0.25) / 0.2).clamp(0, 1) * p
    share = blur(other, 6 * px) / blur(p, 6 * px).clamp_min(1e-3)
    gaps = ((share - 0.1) / 0.2).clamp(0, 1)
    if loose:
        gaps = torch.maximum(gaps, 1 - other)
    gaps = gaps * plain * seen
    k = inside * ((a - 0.15) / 0.2).clamp(0, 1) * (1 - gaps)
    return (a + (1 - a) * k)[:, 0]


def open_gaps(rgb, alpha, px=1.0, hide=None, loose=False):
    """Between loose curls LTX often calls the wall solid. There the picture knows better: a pixel that has the colour of
    the background and not that of the hair is a gap. Only in strands (many half clear pixels around), only where hair
    and background differ clearly, and it never adds anything. loose: the pick itself is hair or the like, then a pixel
    with just the colour of what is next to the hair (wall, skin) is a gap everywhere. rgb (B,H,W,3), alpha (B,H,W)."""
    x, a = rgb.movedim(-1, 1), alpha[:, None]
    deep = (grow(alpha >= 0.97, -round(12 * px)) > 0)[:, None].float()
    wide = [s * px for s in (1.5, 3, 6, 12, 24, 48, 96)]
    own, has = spread(x, deep, wide)
    behind, seen = spread(x, (a <= 0.02).float(), wide)
    d = own - behind
    far = d.square().sum(1, keepdim=True)
    cover = ((x - behind) * d).sum(1, keepdim=True) / far.clamp_min(1e-4)
    cover = ((cover - 0.05) / 0.5).clamp(0, 1)
    strands = blur(((a > 0.03) & (a < 0.97)).float(), 6 * px)
    trust = ((strands - 0.18) / 0.14).clamp(0, 1) * ((far.sqrt() - 0.25) / 0.2).clamp(0, 1) * has * seen
    wall = (a <= 0.02).float()
    trust = trust * calm(x, wall if hide is None else wall * (~hide[:, None]).float(), px)
    if loose:
        same = ((0.2 - (x - behind).square().sum(1, keepdim=True).sqrt()) / 0.08).clamp(0, 1)
        # the hair's colour from a wider look: close by, the bit of wall itself counts as solid hair
        wide_own, has = spread(x, (a >= 0.97).float() * (1 - same), [s * px for s in (12, 24, 48)])
        far = (wide_own - behind).square().sum(1, keepdim=True).sqrt()
        a = a * (1 - same * ((far - 0.45) / 0.15).clamp(0, 1) * has * seen)
    return (a * (1 - trust) + torch.minimum(a, cover) * trust)[:, 0]


def clean_edges(rgb, alpha, solid=0.97, keep_light=0.18):
    """Soft edges still hold the colour of the old background (the halo). Give them the subject's own colour, taken
    from the solid part next to them; mostly solid pixels are unmixed from the background instead, so strands keep
    their own light and dark. rgb (B,H,W,3), alpha (B,H,W)."""
    x = rgb.movedim(-1, 1)
    a = alpha[:, None]
    core = -F.max_pool2d(-(a >= solid).float(), 3, 1, 1)
    back = (a <= 0.02).float()

    own, has = spread(x, core)
    behind, _ = spread(x, back)
    own = torch.where(has > 0, own, x)
    unmixed = ((x - (1 - a) * behind) / a.clamp_min(0.05)).clamp(0, 1)
    # Thin or small things have hardly any solid part next to them, so `own` can come from somewhere else (dark hair of
    # a small person took the colour of the face). The more solid a pixel is, the more it may differ from `own`.
    room = keep_light + 0.9 * ((a - 0.45) / 0.45).clamp(0, 1)
    unmixed = torch.minimum(torch.maximum(unmixed, own - room), own + room)
    k = ((a - 0.2) / 0.4).clamp(0, 1)
    return torch.where(core > 0, x, own * (1 - k) + unmixed * k).clamp(0, 1).movedim(1, -1)


def follow_picture(mask, rgb, r=5, eps=1e-4):
    """guided filter: a hard SAM edge follows the edges of the picture. mask (B,H,W), rgb (B,H,W,3)"""
    g = (rgb * rgb.new_tensor([0.299, 0.587, 0.114])).sum(-1)[:, None]
    m = mask[:, None].float()
    box = lambda t: F.avg_pool2d(F.pad(t, (r, r, r, r), mode="replicate"), 2 * r + 1, 1)
    mg, mm_ = box(g), box(m)
    a = (box(g * m) - mg * mm_) / (box(g * g) - mg * mg + eps)
    b = mm_ - a * mg
    return (box(a) * g + box(b))[:, 0].clamp(0, 1)


def cut_unpicked(alpha, pick, rgb, px):
    """LTX mattes a person together with what they hold (a bag, a bundle), also when that was not picked. A solid thing
    beside the pick goes; what is thin (strands of hair, soft edges, fingers) is LTX's own finer edge of the pick and stays."""
    near = grow(pick, max(1, round(3 * px))) > 0
    r = max(2, round(6 * px))
    core = grow((alpha > 0.6) & ~near, -r) > 0                      # thicker than 2 r
    if not bool(core.any()):
        return alpha
    thing = (grow(core, 2 * r) > 0).float()
    edge = follow_picture(pick.float(), rgb, r=max(2, round(2.5 * px))) * (grow(pick, max(1, round(px))) > 0)
    k = blur(thing, px) * (1 - pick.float())
    return alpha * (1 - k) + torch.minimum(alpha, edge) * k


def fill_missed(alpha, pick, rgb, px):
    """LTX only mattes what it reads as a subject: a thin pole or a flat patch can stay empty or half clear. Where the
    pick is mostly missing from the matte over an area, SAM's shape (fitted to the picture's edges) is used."""
    p = pick.float()
    s = 9 * px
    cover = blur(alpha * p, s) / blur(p, s).clamp_min(1e-3)
    k = ((0.75 - cover) / 0.3).clamp(0, 1) * (blur(p, s) > 1e-3)
    if not bool((k > 0).any()):
        return alpha
    shape = follow_picture(p, rgb, r=max(2, round(2.5 * px))) * (grow(pick, max(1, round(2 * px))) > 0)
    return torch.maximum(alpha, shape * k)


# ---------------------------------------------------------------- nodes
def _save_temp(arr, tag, ext="png"):
    from PIL import Image
    folder = folder_paths.get_temp_directory()
    os.makedirs(folder, exist_ok=True)
    name = "rotopick_%s_%s.%s" % (tag, "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=10)), ext)
    Image.fromarray(arr).save(os.path.join(folder, name), **({"quality": 88} if ext == "jpg" else {"compress_level": 1}))
    return {"filename": name, "subfolder": "", "type": "temp"}


def _real_length(images):
    """frames without the copies of the last one that the workflow adds to reach LTX's 8n+1 (at most 7)"""
    n = len(images)
    x = images[-8:, ::8, ::8].float()
    k = 0
    while k < min(7, len(x) - 1) and bool((x[-1 - k] - x[-2 - k]).abs().max() < 1e-4):
        k += 1
    return n - k


_FRAMES = {}      # the pictures of the clip shown last, so that Load, Find and Run write them only once


def _frame_files(images):
    """every frame of the clip as a small picture for the slider: ([file], (w, h))"""
    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image
    n, (h, w) = _real_length(images), images.shape[1:3]
    k = min(1.0, 960 / max(h, w))
    size = (max(1, round(w * k)), max(1, round(h * k)))
    key = _clip_key(images)
    there = lambda f: os.path.isfile(os.path.join(folder_paths.get_temp_directory(), f["filename"]))
    if _FRAMES.get("key") != key or not (there(_FRAMES["files"][0]) and there(_FRAMES["files"][-1])):
        def one(f):
            a = (images[f, ..., :3].clamp(0, 1).cpu().numpy() * 255 + 0.5).astype(np.uint8)
            return _save_temp(np.asarray(Image.fromarray(a).resize(size, Image.BILINEAR)), "frame", "jpg")
        with ThreadPoolExecutor(6) as pool:
            _FRAMES.update(key=key, files=list(pool.map(one, range(n))))
    return _FRAMES["files"], size


_SEEN = {}        # who is in the clip that was looked through last: Find does the work, Run takes it from here


def _clip_key(images, *settings):
    import hashlib
    n = len(images)
    x = images[::max(1, n // 24), ::8, ::8].contiguous().cpu().numpy()
    return hashlib.sha1(x.tobytes()).hexdigest(), tuple(images.shape), settings


def _is_surface(terms):
    """is the thing itself a surface? "brick wall" and "floor of the hall" are, "wall clock" and "water bottle" are not"""
    def one(t):
        words = t.lower().split()
        cut = [i for i, w in enumerate(words) if i and w in ("of", "in", "on", "at", "behind", "under", "around", "with", "near")]
        w = (words[:cut[0]] if cut else words)[-1]
        return w in SURFACE_WORDS or w.endswith("s") and w[:-1] in SURFACE_WORDS
    return bool(terms) and all(one(t) for t in terms)


class RotoPick:
    CATEGORY = "image/roto"
    FUNCTION = "pick"
    OUTPUT_NODE = True
    RETURN_TYPES = ("IMAGE", "ROTO_PICK", "MASK")
    RETURN_NAMES = ("ltx_sees", "roto_pick", "pick_mask")
    OUTPUT_TOOLTIPS = ("The clip for the LTX alpha-gen guide: the real picture with everything you did not pick painted "
                       "away.", "Connect to Roto Finish.", "SAM's hard mask of the pick (for checking or other uses).")
    DESCRIPTION = ("Choose what gets rotoed. SAM 3.1 finds things by name (person, hair, tattoo, sky ...) and numbers them; "
                   "keep the ones you want. LTX then only sees those, with the real background. Switch it off for the "
                   "normal automatic roto.")
    SEARCH_ALIASES = ["sam", "sam3", "select subject", "choose person", "roto select", "isolate", "segment"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE", {"tooltip": "The clip as LTX would get it (padded)."}),
                "sam_model": ("MODEL", {"lazy": True, "tooltip": "SAM 3.1 from Load Checkpoint."}),
                "sam_clip": ("CLIP", {"lazy": True, "tooltip": "The CLIP of the same SAM 3.1 checkpoint."}),
                "manual_pick": ("BOOLEAN", {"default": True, "label_on": "ON: roto what I pick", "label_off": "OFF: automatic",
                                            "tooltip": "Off: the clip passes through untouched and LTX decides, as before."}),
                "find": ("STRING", {"default": "person", "tooltip": "What to look for, in plain English. Several with commas: "
                                                                    "person, hair, red car, tattoo, sky."}),
                "keep": ("STRING", {"default": "", "tooltip": "The numbers to roto (1,3 or 2-4). Empty = everything found, also "
                                                              "whoever comes in later. Numbers go from left to right, then "
                                                              "in the order they come in. Click objects in the preview to "
                                                              "fill this in."}),
                "pick_frame": ("INT", {"default": 0, "min": 0, "max": 99999,
                                       "tooltip": "The frame the numbering starts on. Whoever shows up on other frames gets the "
                                                  "next numbers, and everybody is followed from where they are found to the "
                                                  "start and to the end."}),
                "kind": (KINDS, {"default": "auto", "tooltip": "auto is right nearly always. Part: something on a person. "
                                                               "Surface: sky, floor ... (cut around the people by LTX)."}),
                "confidence": ("FLOAT", {"default": 0.4, "min": 0.05, "max": 0.95, "step": 0.05,
                                         "tooltip": "Lower finds more, higher finds only what is certain."}),
                "hide_margin": ("INT", {"default": 8, "min": 0, "max": 64,
                                        "tooltip": "How far (px at 540p, scaled with the clip) hidden things are painted away "
                                                   "past SAM's outline. Raise it if a rim of a hidden person shows up."}),
            },
            "optional": {
                "also_hide": ("STRING", {"default": "", "tooltip": "Other things LTX must not roto, by name (horse, umbrella). "
                                                                   "People you did not pick are always hidden."}),
                # for workflows run without the panel: [[x, y, 1 or 0, frame, fresh, exact], ...] in 0..1.
                # fresh: 1 = roto only what was clicked, 2 = this one too
                "clicks": ("STRING", {"default": ""}),
                "only_find": ("BOOLEAN", {"default": False}),
                # on: the person picks in the panel (shot_plan.py, live_pick.py). Off: the words, numbers and clicks above
                # count for every video and nothing waits, for workflows run by a script
                "wait_for_go": ("BOOLEAN", {"default": True}),
                # not used any more; they keep the values of older workflows in place
                "go": ("BOOLEAN", {"default": False}),
                "clip": ("STRING", {"default": ""}),
            },
            "hidden": {"prompt": "PROMPT"},
        }

    def check_lazy_status(self, sam_model=None, sam_clip=None, manual_pick=True, wait_for_go=False, only_find=False, prompt=None, **_):
        """an automatic shot goes straight to LTX: SAM is not even loaded for it"""
        if not manual_pick or asks(manual_pick, wait_for_go, only_find) and given(prompt)[1] == "auto":
            return []
        return [k for k, v in (("sam_model", sam_model), ("sam_clip", sam_clip)) if v is None]

    def _live(self, images, sam_model, sam_clip, kind, confidence, hide_margin, also_hide, prompt):
        """the person picks in the panel. A shot of the batch is shown in a job of its own that ends with GO, and rotoed in
        a later one with what was saved; a video that is loaded in another way is picked and rotoed in one go"""
        shot, how = given(prompt)
        n, h, w = images.shape[:3]
        through = {"ui": {"rotopick": [{"off": True}]}, "result": (images, None, torch.zeros((1, h, w)).expand(n, h, w))}
        if how == "auto":
            return through
        from_live, p = _live_pick(), plan()
        sam_model, clip = _loaded(sam_model), _clip_key(images)[0]
        picker = from_live.Picker(images, sam_model, sam_clip, also_hide, confidence)
        key = shot["key"] if shot else "video:" + clip
        if how != "saved":
            if not shot:
                p.show_single(key, "this video")
            end = from_live.Editor(p, picker, images).run()
            if end == "go" and shot:
                picker.save(p.file_of(key), clip)
            p.closed(end == "go", single=not shot)
            print("[RotoPick] %s: %s" % (shot["name"] if shot else "this video", "%d things picked" % sum(t.pick for t in picker.things)
                                         if end == "go" else "automatic"))
            if shot:
                return {"ui": {"rotopick": [{"saved": True}]}, "result": (_blocker()(None),) * 3}
            if end != "go":
                return through
        else:
            try:
                picker.load(p.file_of(key), clip)
            except (OSError, ValueError, KeyError) as e:
                p.outdated(key)
                print("[RotoPick] %s: %s It is shown again after the other shots." % (shot["name"], e))
                return {"ui": {"rotopick": [{"outdated": True}]}, "result": (_blocker()(None),) * 3}
        t0 = time.time()
        pick, hide, kind, words = picker.masks(kind)
        out = self._for_ltx(images, pick, hide, kind, words, hide_margin)
        print("[RotoPick] roto of %d picked, %d hidden | %s | %.0f s" % (sum(t.pick for t in picker.things),
              sum(not t.pick for t in picker.things), kind, time.time() - t0))
        return {"ui": {"rotopick": [{"kind": kind}]}, "result": out}

    def _for_ltx(self, images, p, q, kind, words, hide_margin):
        n, h, w = images.shape[:3]
        loose = kind == PART and self._has_gaps(words)
        if kind == PART and not loose:
            p = close_holes(p)
        pick, hide = drop_specks(p), q & ~p
        px = h / 544.0
        view = images if kind == SURFACE else build_view(images, pick, hide, round(hide_margin * px))
        return view, {"pick": pick, "hide": hide, "kind": kind, "px": px, "loose": loose}, room(n, h, w).copy_(pick)

    def pick(self, images, sam_model, sam_clip, manual_pick, find, keep, pick_frame, kind, confidence, hide_margin,
             also_hide="", clicks="", only_find=False, wait_for_go=False, go=False, clip=None, prompt=None):
        n, h, w = images.shape[:3]
        if asks(manual_pick, wait_for_go, only_find):
            return self._live(images, sam_model, sam_clip, kind, confidence, hide_margin, also_hide, prompt)
        if not manual_pick:
            return {"ui": {"rotopick": [{"off": True}]}, "result": (images, None, torch.zeros((n, h, w)))}
        t0, sam_id = time.time(), id(getattr(sam_model, "model", sam_model))
        sam_model = _loaded(sam_model)
        # somebody was clicked on a frame before anything was searched: start there, everybody on it is followed in one go
        middle = [f for _p, _n, f, fresh, _e in self._clicked(clicks, pick_frame) if fresh == 1]
        first = min(max(middle[0] if middle else pick_frame, 0), n - 1)
        terms = split_terms(find)
        # ---- find and number, left to right inside each term. Nothing there on that frame (in a batch the same frame
        # number is used for every shot): look on a few others
        tries = [first] + ([] if (clicks or "").strip() else [f for f in (n // 2, n // 4, 3 * n // 4, n - 1) if f != first])
        for at in tries:
            frame, items = images[at:at + 1, ..., :3], []
            for t in terms:
                ms = find_objects(sam_model, sam_clip, frame, t, confidence)
                xs = [float(m.float().sum(0).mul(torch.arange(w, device=m.device)).sum() / m.sum()) for m in ms]
                items += [(t, ms[i].cpu()) for i in sorted(range(len(ms)), key=lambda i: xs[i])]
            if items:
                if at != first:
                    print("[RotoPick] '%s' is not visible on frame %d, using frame %d" % (find, first, at))
                break
        else:
            at, frame = first, images[first:first + 1, ..., :3]
        # ---- everybody else is hidden, and for a part also the rest of its person
        people = [m for t, m in items if t.lower() == "person"] or \
            [m.cpu() for m in find_objects(sam_model, sam_clip, frame, "person", 0.4)]
        wanted, points = parse_numbers(keep), self._clicked(clicks, at)
        kinds = {t: self._guess_kind([t], torch.stack([m for u, m in items if u == t]).any(0), people) for t in {t for t, _ in items}}
        surface = kind == SURFACE or (kind == "auto" and _is_surface(terms))
        parts = [] if surface or kind == WHOLE else terms if kind == PART else [t for t in terms if kinds.get(t) == PART]
        seeds = [(t, m, at) for t, m in items]
        for t, m in [("person", m) for m in people] + [(t, m.cpu()) for t in split_terms(also_hide)
                                                       for m in find_objects(sam_model, sam_clip, frame, t, confidence)]:
            if not any(float((o & m).sum()) > 0.7 * float((o | m).sum()) for _, o, _a in seeds):
                seeds.append((t, m, at))
        # ---- the whole clip: who else comes in? (without `keep` and clicks everything called so is picked on every
        # frame anyway; only a part, which stays on its person, has to know about new people)
        cast, key = None, _clip_key(images, find, also_hide, kind, confidence, at, sam_id)
        need = bool(only_find or wanted or points or not items)
        if parts and not need:
            need = _SEEN.get("key") == key or more_people(sam_model, sam_clip, images, len(people))
        if need and n > 1 and not surface:
            if _SEEN.get("key") != key:
                _SEEN.clear()
                got = find_cast(sam_model, sam_clip, images, seeds, terms, ["person"] + split_terms(also_hide), confidence, parts)
                _SEEN.update(key=key, cast=got, clicks={})
            cast = _SEEN["cast"]
        if cast is None:
            order = list(range(len(seeds)))
            objs, tracks = [(t, m, at) for t, m, _ in seeds], None
        else:                                    # the pick frame's from left to right, then the others as they come in
            start = [int(cast.seen(i).argmax()) for i in range(len(cast.objs))]
            order = sorted(range(len(seeds))) + sorted(range(len(seeds), len(cast.objs)), key=lambda i: (start[i], i))
            objs = [(cast.objs[i]["term"], cast.objs[i]["mask"], cast.objs[i]["at"]) for i in order]
        mine = [i for i, (t, _m, _a) in enumerate(objs) if t in terms]
        clicked, left, only, also = [], [], [], []
        for pos, neg, f, fresh, exact in points:
            f = min(max(f, 0), n - 1)
            who, m = None, None
            on = {i: (cast.one(order[i], slice(f, f + 1))[0] if cast is not None else objs[i][1]) for i in mine
                  if cast is not None or objs[i][2] == f}
            if not exact and not neg:            # a click on somebody who has a number means that one, all of it
                (x, y), = pos
                hit = [i for i, t in on.items() if bool(t[min(int(y * t.shape[0]), t.shape[0] - 1), min(int(x * t.shape[1]), t.shape[1] - 1)])]
                who = min(hit, key=lambda i: int(on[i].sum())) if hit else None
            if who is None:
                m = segment_points(sam_model, images[f:f + 1, ..., :3], pos, neg).cpu()
                if not bool(m.any()):
                    continue
                for i, t in on.items():
                    s = F.interpolate(m[None, None].float(), size=t.shape, mode="area")[0, 0] > 0.5
                    if not exact and float((s & t).sum()) > 0.7 * float((s | t).sum()):
                        who = i
            if who is None:
                clicked.append((None, m, f))
                left += [[*pos[0], 1, f]] + [[*p, 0, f] for p in neg]
                num = len(mine) + len(clicked) - 1
            else:
                num = mine.index(who)
            (only if fresh == 1 else also if fresh == 2 else []).append(num)
        shown = [objs[i] for i in mine] + clicked
        rest = [i for i in range(len(objs)) if i not in mine]
        objs = shown + [objs[i] for i in rest]
        chosen = [i for i in range(len(shown)) if i + 1 in wanted or i in only or i in also or not (wanted or only)]
        if cast is not None:
            extra = {}
            for c in clicked:
                k = (c[2], hash(c[1].numpy().tobytes()))
                if k not in _SEEN["clicks"]:
                    one = Cast()
                    one.add(None, c[2], c[1], track(sam_model, images, [c[1]], c[2])[:, 0])
                    _SEEN["clicks"][k] = one
                extra[len(extra)] = _SEEN["clicks"][k]
            where = [(cast, order[i]) for i in mine] + [(e, 0) for e in extra.values()] + [(cast, order[i]) for i in rest]
        ui = self._preview(images, shown, chosen, at, where[:len(shown)] if cast is not None else None)
        ui["clicks"] = left                      # the clicks that are numbers of their own now; the others are in `chosen`
        ui["cuts"] = cuts = find_cuts(images) if not surface else []
        if cuts:
            print("[RotoPick] WARNING: this clip has a cut at frame %s. After a cut a number can land on somebody else: use one "
                  "clip per shot." % ", ".join(str(c + 1) for c in cuts))
        if only_find:
            print("[RotoPick] %s | found %d%s | %.1f s" % (find, len(shown), "" if cast is None else ", %d of them come in later or "
                  "were found on another frame" % sum(a != at for _, _, a in shown), time.time() - t0))
            return {"ui": {"rotopick": [ui]}, "result": (images, None, torch.zeros((n, h, w)))}
        if not chosen:
            print("[RotoPick] nothing to roto: '%s' found %d, keep = '%s'" % (find, len(shown), keep))
            raise ValueError("Roto Pick found nothing to roto for '%s'%s. Try another word, a lower confidence or another "
                             "pick_frame." % (find, " with keep = " + keep if keep else ""))
        if kind == "auto":
            kind = SURFACE if surface else PART if any(shown[i][0] in parts for i in chosen) else WHOLE
            if kind == WHOLE and all(shown[i][0] is None for i in chosen):          # only clicked things: a part of somebody?
                f = shown[chosen[0]][2]
                around = people if f == at else [m.cpu() for m in find_objects(sam_model, sam_clip, images[f:f + 1, ..., :3], "person", 0.4)]
                kind = self._guess_kind([], torch.stack([shown[i][1] for i in chosen if shown[i][2] == f]).any(0), around)
        picked = set(chosen)
        fine = {objs[i][0] for i in picked if objs[i][0]} if kind == PART else ()
        t1 = time.time()
        if cast is not None:
            tracks = torch.stack([c.one(i) for c, i in where], 1)
            unpicked = [i + 1 for i in range(len(shown)) if i not in picked and shown[i][2] != at]
            if unpicked:
                print("[RotoPick] not picked, but in the clip on other frames: %s" % ", ".join(map(str, unpicked)))
        p, q = follow(sam_model, sam_clip, images, [(t, m if a == at else None) for t, m, a in objs], at, picked, confidence,
                      fine, kind == WHOLE, tracks, [] if kind == SURFACE else ["person"] + split_terms(also_hide))
        del tracks
        t2 = time.time()
        out = self._for_ltx(images, p, q, kind, [shown[i][0] or "" for i in chosen], hide_margin)
        print("[RotoPick] %s | found %d, roto %s | %s | find %.0f s, follow %.0f s, view %.0f s" % (
            find, len(shown), ",".join(str(i + 1) for i in chosen), kind, t1 - t0, t2 - t1, time.time() - t2))
        ui["kind"] = kind
        return {"ui": {"rotopick": [ui]}, "result": out}

    @staticmethod
    def _clicked(text, at=0):
        """one object per positive click: ([(x, y)], [negative points], frame, fresh, exact). Negative clicks belong to the
        positive one before them"""
        try:
            pts = json.loads(text) if (text or "").strip() else []
        except ValueError:
            return []
        out = []
        for x, y, on, *more in pts:
            f, fresh, exact = (more + [at, 0, 0][len(more):])[:3]
            if on:
                out.append(([(x, y)], [], int(f), int(fresh), bool(exact)))
            elif out:
                out[-1][1].append((x, y))
        return out

    @staticmethod
    def _has_gaps(terms):
        return any(w.startswith(o) or w.endswith(o) for t in terms for w in t.lower().split() for o in OPEN_WORDS)

    @staticmethod
    def _guess_kind(terms, pick, people):
        if _is_surface(terms):
            return SURFACE
        area = float(pick.sum())
        for m in people:
            inside = float((m & pick).sum()) / max(area, 1.0)
            if inside > 0.6 and area < 0.8 * float(m.sum()):
                return PART
        return WHOLE

    @staticmethod
    def _preview(images, items, chosen, at, where=None):
        """every frame of the clip, with a map of object numbers each; the browser colours them, so clicking and scrubbing
        need no new run. items: [(term, mask, frame)]; where: [(cast, index)] of each, None = only the pick frame is known"""
        from concurrent.futures import ThreadPoolExecutor
        from PIL import Image
        files, size = _frame_files(images)
        n = len(files)
        at, items = min(at, n - 1), [(t, m, min(a, n - 1)) for t, m, a in items]
        tracks = [where[i][0].one(where[i][1]).numpy() if where is not None else None for i in range(len(items))]

        def one(f):
            ms = {}
            for i, (_, m, a) in enumerate(items):
                m = m.numpy() if a == f else tracks[i][f] if tracks[i] is not None else None
                if m is not None and m.any():
                    ms[i] = np.asarray(Image.fromarray(m).resize(size, Image.NEAREST))
            if not ms:
                return None
            ids = np.zeros((size[1], size[0]), np.uint8)
            for i in sorted(ms, key=lambda i: -ms[i].sum())[:250]:      # small things on top
                ids[ms[i]] = i + 1
            return _save_temp(ids, "ids")
        with ThreadPoolExecutor(6) as pool:
            maps = list(pool.map(one, range(n)))
        first = [int(t.any((1, 2)).argmax()) if t is not None else a for t, (_, _, a) in zip(tracks, items)]
        best = [int(t.sum((1, 2)).argmax()) if t is not None else a for t, (_, _, a) in zip(tracks, items)]
        return {"clip": _FRAMES["key"][0], "views": [{"at": f, "frame": files[f], "ids": maps[f]} for f in range(n)], "size": list(size),
                "names": [t or "clicked" for t, _, _ in items], "first": first, "best": best,
                "chosen": [i + 1 for i in chosen], "at": at, "total": n}


def _live_pick():
    if __package__:
        from . import live_pick
    else:
        import live_pick
    return live_pick


def _blocker():
    """ComfyUI's "do not run what comes after this", without an error"""
    from comfy_execution.graph_utils import ExecutionBlocker
    return ExecutionBlocker


class RotoFinish:
    CATEGORY = "image/roto"
    FUNCTION = "finish"
    RETURN_TYPES = ("IMAGE", "MASK")
    RETURN_NAMES = ("rgba_frames", "alpha")
    OUTPUT_TOOLTIPS = ("The original picture with the matte as alpha (straight), for the TGA saver and Roto Review.",
                       "The final matte.")
    DESCRIPTION = ("Turns LTX's matte into the final RGBA frames. With a pick connected it keeps only what you picked; "
                   "clean_edges takes the colour of the old background out of hair and soft edges (no halo).")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original": ("IMAGE", {"tooltip": "The original clip, original size and length."}),
                "ltx_matte": ("IMAGE", {"tooltip": "LTX's decoded matte, cropped back to the original size."}),
                "clean_edges": ("BOOLEAN", {"default": True, "tooltip": "No halo: soft edges get the subject's own colour "
                                                                        "instead of the old background's, and gaps "
                                                                        "between loose curls are opened."}),
                "solid_above": ("FLOAT", {"default": 0.96, "min": 0.5, "max": 1.0, "step": 0.01,
                                          "tooltip": "Matte values above this become fully solid."}),
                "clear_below": ("FLOAT", {"default": 0.04, "min": 0.0, "max": 0.5, "step": 0.01,
                                          "tooltip": "Matte values below this become fully clear (removes faint haze)."}),
            },
            "optional": {"fill_missing": ("BOOLEAN", {"default": True, "tooltip": "Where LTX left a picked thing empty (thin "
                                                                                 "poles, flat patches), use SAM's shape."}),
                         "roto_pick": ("ROTO_PICK", {"tooltip": "From Roto Pick. Not connected or switched off: LTX's matte "
                                                                "as it is."}),
                         "only_picked": ("BOOLEAN", {"default": True, "tooltip": "Cut away solid things you did not pick, like a bag "
                                                     "in the hands of the person you picked. Click the bag in Roto Pick to "
                                                     "keep it. Off: LTX decides about things close to the pick."})},
        }

    def finish(self, original, ltx_matte, clean_edges, solid_above, clear_below, roto_pick=None, fill_missing=True,
               only_picked=True):
        dev = _device()
        n, h, w = original.shape[:3]
        if ltx_matte.shape[0] < n or ltx_matte.shape[1:3] != original.shape[1:3]:
            raise ValueError("Roto Finish: the matte is %d x %d, %d frames, but the original is %d x %d, %d frames. "
                             "LTX needs width and height in steps of 32 and 8n+1 frames: pad the clip before LTX and "
                             "crop the matte back (the workflow's Prepare and Decode groups do that)." % (
                ltx_matte.shape[2], ltx_matte.shape[1], ltx_matte.shape[0], w, h, n))
        rgba = room(n, h, w, 4)
        for s in _batches(n, 4):
            rgb = original[s][..., :3].to(dev).float()
            a = ltx_matte[s][..., 0].to(dev).float()
            a = ((a - clear_below) / max(solid_above - clear_below, 1e-3)).clamp(0, 1)
            if roto_pick:
                p = roto_pick["pick"][s][:, :h, :w].to(dev)
                q = roto_pick["hide"][s][:, :h, :w].to(dev)
                px = roto_pick["px"]
                if roto_pick["kind"] == SURFACE:
                    a = self._surface(rgb, p, a, px)
                else:
                    reach = (60 if roto_pick["kind"] == WHOLE else 24) * px
                    a = a * belongs(p, q, reach, 1.0 * px)
                    if fill_missing:
                        a = keep_solid(fill_missed(a, p, rgb, px), p, rgb, px, q, roto_pick.get("loose", False))
                    if only_picked and roto_pick["kind"] == WHOLE:
                        a = cut_unpicked(a, p, rgb, px)
            if clean_edges:
                if not (roto_pick and roto_pick["kind"] == SURFACE):
                    a = open_gaps(rgb, a, min(h, w) / 540, q if roto_pick else None,
                                  bool(roto_pick) and roto_pick.get("loose", False))
                rgb = clean_edges_fn(rgb, a)
            rgba[s] = torch.cat([rgb, a[..., None]], -1).cpu()
        return (rgba, rgba[..., 3])

    @staticmethod
    def _surface(rgb, pick, foreground, px):
        """sky, floor ...: SAM's area following the picture's own edges; where a person stands in front, the inverse of
        LTX's matte of that person, so hair against the sky stays hair"""
        soft = follow_picture(pick.float(), rgb, r=max(2, round(3 * px))) * (grow(pick, round(6 * px)) > 0)
        around = grow(foreground > 0.05, round(5 * px)) > 0              # the people and a narrow strip along them
        # in that strip SAM's own cut is too rough: a pixel is sky / floor when it is nearer to the sky / floor than
        # to anything else that is not the person (the wall above the floor)
        # (thin leftovers are strands of hair that LTX judges better, not a wall)
        r = max(2, round(7 * px))
        other = grow(grow(~pick & ~around, -r), r) > 0
        mine = belongs(pick, other & ~pick, 40 * px, 1.0 * px)
        k = blur(around.float(), 2 * px)
        return (soft * (1 - k) + (1 - foreground) * mine * k).clamp(0, 1)


clean_edges_fn = clean_edges      # the node's switch has the same name as the function

NODE_CLASS_MAPPINGS = {"RotoPick": RotoPick, "RotoFinish": RotoFinish}
NODE_DISPLAY_NAME_MAPPINGS = {"RotoPick": "Roto Pick (SAM 3.1)", "RotoFinish": "Roto Finish (RGBA)"}
