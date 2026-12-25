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

import numpy as np
import torch
import torch.nn.functional as F

import folder_paths

WHOLE, PART, SURFACE = "whole person / thing", "part (hair, face, clothes, tattoo)", "surface (sky, floor, wall)"
KINDS = ["auto", WHOLE, PART, SURFACE]
SURFACE_WORDS = ("sky", "floor", "ground", "wall", "road", "street", "grass", "sand", "water", "sea", "snow", "ceiling",
                 "background", "carpet", "field", "beach")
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
    cond = clip.encode_from_tokens_scheduled(clip.tokenize("%s:%d" % (term, max(2, limit))))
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


def track(model, images, masks, at):
    """follow objects (list of H,W bool on frame `at`) through the clip, forwards and backwards.
    Returns a function group(indices) -> (B,H,W) bool cpu mask of those objects together."""
    sam = _sam()
    init = torch.stack([m.float().cpu() for m in masks])
    n = images.shape[0]
    fwd = _result(sam.SAM3_VideoTrack.execute(images=images[at:], model=model, initial_mask=init, max_objects=0))[0]
    back = None
    if at > 0:
        back = _result(sam.SAM3_VideoTrack.execute(images=images[:at + 1].flip(0), model=model, initial_mask=init,
                                                   max_objects=0))[0]

    def group(idx):
        if not idx:
            return torch.zeros(images.shape[:3], dtype=torch.bool)
        s = ",".join(str(i) for i in idx)
        m = _result(sam.SAM3_TrackToMask.execute(track_data=fwd, object_indices=s))[0].cpu() > 0.5
        if back is not None:
            b = _result(sam.SAM3_TrackToMask.execute(track_data=back, object_indices=s))[0].cpu() > 0.5
            m = torch.cat([b.flip(0)[:at], m], 0)
        return m[:n]
    return group


def give_back_strays(pick, rival, share=0.6):
    """SAM sometimes gives a hand of the pick to somebody else. A piece of a rival that is cut off from that rival's
    body and whose labelled neighbourhood is mostly the pick goes back to the pick. (There is often an unlabelled gap
    around such a piece.) (B,H,W) numpy bool; changes both in place."""
    from scipy import ndimage as nd
    for t in range(len(pick)):
        lab, n = nd.label(rival[t])
        if n < 2:
            continue
        size = np.bincount(lab.ravel())
        size[0] = 0
        main = int(size.argmax())
        for c, box in enumerate(nd.find_objects(lab), 1):
            if c == main or box is None:
                continue
            y0, y1 = max(box[0].start - 14, 0), box[0].stop + 14
            x0, x1 = max(box[1].start - 14, 0), box[1].stop + 14
            m = lab[y0:y1, x0:x1] == c
            ring = nd.binary_dilation(m, iterations=12) & ~m
            mine = float(pick[t, y0:y1, x0:x1][ring].mean()) if ring.any() else 0.0
            body = float((lab[y0:y1, x0:x1] == main)[ring].mean()) if ring.any() else 0.0
            if size[c] < 30 or (mine > 0.15 and mine / max(mine + body, 1e-6) > share):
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


def _batches(n, size=8):
    return [slice(i, min(i + size, n)) for i in range(0, n, size)]


def build_view(images, pick, hide, margin):
    """the clip with everything in `hide` painted away (grown by margin px), never over the pick"""
    dev = _device()
    out = []
    for s in _batches(images.shape[0]):
        x = images[s][..., :3].to(dev).float()
        p, q = pick[s].to(dev), hide[s].to(dev)
        if not bool(q.any()):
            out.append(x.cpu())
            continue
        hole = (grow(q, margin) > 0) & ~(grow(p, 1) > 0)
        out.append(paint_away(x, hole).cpu())
    return torch.cat(out, 0)


# ---------------------------------------------------------------- the final matte
def belongs(pick, hide, reach, soft=1.0):
    """0..1: does a soft-edge pixel belong to the pick? Yes when it is nearer to the pick than to what is hidden,
    and not farther than `reach` from the pick."""
    limit = int(reach) + 8
    dp, dq = distance(pick, limit), distance(hide, limit)
    w = ((dq - dp) / 2 + 0.5).clamp(0, 1) * ((reach - dp) / 6).clamp(0, 1)
    return blur(w, soft)


def clean_edges(rgb, alpha, solid=0.97, keep_light=0.18):
    """Soft edges still hold the colour of the old background (the halo). Give them the subject's own colour, taken
    from the solid part next to them; mostly solid pixels are unmixed from the background instead, so strands keep
    their own light and dark. rgb (B,H,W,3), alpha (B,H,W)."""
    x = rgb.movedim(-1, 1)
    a = alpha[:, None]
    core = -F.max_pool2d(-(a >= solid).float(), 3, 1, 1)
    back = (a <= 0.02).float()

    def spread(src, mask):
        est, got = torch.zeros_like(x), torch.zeros_like(a)
        for s in (1.5, 3, 6, 12, 24):          # nearest colours first, wider only where nothing was found yet
            w = blur(mask, s)
            take = (w > 0.02).float() * (1 - got)
            est = est + blur(src * mask, s) / w.clamp_min(1e-5) * take
            got = got + take
        return est, got
    own, has = spread(x, core)
    behind, _ = spread(x, back)
    own = torch.where(has > 0, own, x)
    unmixed = ((x - (1 - a) * behind) / a.clamp_min(0.05)).clamp(0, 1)
    unmixed = torch.minimum(torch.maximum(unmixed, own - keep_light), own + keep_light)
    k = ((a - 0.25) / 0.6).clamp(0, 1)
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


# ---------------------------------------------------------------- nodes
def _save_temp(arr, tag, mode=None):
    from PIL import Image
    folder = folder_paths.get_temp_directory()
    os.makedirs(folder, exist_ok=True)
    name = "rotopick_%s_%s.png" % (tag, "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=8)))
    Image.fromarray(arr, mode).save(os.path.join(folder, name), compress_level=1)
    return {"filename": name, "subfolder": "", "type": "temp"}


def _is_surface(terms):
    return bool(terms) and all(any(w in t.lower().split() for w in SURFACE_WORDS) for t in terms)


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
                "sam_model": ("MODEL", {"tooltip": "SAM 3.1 from Load Checkpoint."}),
                "sam_clip": ("CLIP", {"tooltip": "The CLIP of the same SAM 3.1 checkpoint."}),
                "manual_pick": ("BOOLEAN", {"default": True, "label_on": "ON: roto what I pick", "label_off": "OFF: automatic",
                                            "tooltip": "Off: the clip passes through untouched and LTX decides, as before."}),
                "find": ("STRING", {"default": "person", "tooltip": "What to look for, in plain English. Several with commas: "
                                                                    "person, hair, red car, tattoo, sky."}),
                "keep": ("STRING", {"default": "", "tooltip": "The numbers to roto (1,3 or 2-4). Empty = everything found. "
                                                              "Numbers go from left to right. Click objects in the preview "
                                                              "to fill this in."}),
                "pick_frame": ("INT", {"default": 0, "min": 0, "max": 99999,
                                       "tooltip": "The frame shown for picking: use one where everything you want is clearly "
                                                  "visible. Tracking runs from it in both directions."}),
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
                # filled by clicks in the preview: [[x, y, 1 or 0], ...] in 0..1; hidden on the node
                "clicks": ("STRING", {"default": ""}),
            },
            "hidden": {"unique_id": "UNIQUE_ID"},
        }

    def pick(self, images, sam_model, sam_clip, manual_pick, find, keep, pick_frame, kind, confidence, hide_margin,
             also_hide="", clicks="", unique_id=None):
        n, h, w = images.shape[:3]
        if not manual_pick:
            return {"ui": {"rotopick": [{"off": True}]}, "result": (images, None, torch.zeros((n, h, w)))}
        at = min(max(pick_frame, 0), n - 1)
        frame = images[at:at + 1, ..., :3]
        terms = split_terms(find)
        # ---- find and number, left to right inside each term
        items = []
        for t in terms:
            ms = find_objects(sam_model, sam_clip, frame, t, confidence)
            xs = [float(m.float().sum(0).mul(torch.arange(w, device=m.device)).sum() / m.sum()) for m in ms]
            items += [(t, ms[i].cpu()) for i in sorted(range(len(ms)), key=lambda i: xs[i])]
        for c in self._clicked(clicks):
            m = segment_points(sam_model, frame, c[0], c[1]).cpu()
            if bool(m.any()):
                items.append(("clicked", m))
        wanted = parse_numbers(keep)
        chosen = [i for i in range(len(items)) if not wanted or i + 1 in wanted]
        ui = self._preview(frame[0], items, chosen, at, n)
        if not chosen:
            print("[RotoPick] nothing to roto: '%s' found %d, keep = '%s'" % (find, len(items), keep))
            raise ValueError("Roto Pick found nothing to roto for '%s'%s on frame %d. Try another word, a lower "
                             "confidence or another pick_frame." % (find, " with keep = " + keep if keep else "", at))
        # ---- everybody else is hidden, and for a part also the rest of its person
        pick0 = torch.stack([items[i][1] for i in chosen]).any(0)
        people = [m for t, m in items if t.lower() == "person"] or \
            [m.cpu() for m in find_objects(sam_model, sam_clip, frame, "person", 0.4)]
        if kind == "auto":
            kind = self._guess_kind([items[i][0] for i in chosen], pick0, people)
        objs, group_pick, group_hide = [m for _, m in items], list(chosen), []
        for i in range(len(items)):
            if i not in chosen:
                group_hide.append(i)
        for m in people + [m.cpu() for t in split_terms(also_hide)
                           for m in find_objects(sam_model, sam_clip, frame, t, confidence)]:
            same = [i for i, o in enumerate(objs) if float((o & m).sum()) > 0.7 * float((o | m).sum())]
            if not same:
                objs.append(m)
                group_hide.append(len(objs) - 1)
        group = track(sam_model, images, objs, at)
        p = group(group_pick).numpy()
        q = group(group_hide).numpy() & ~p if group_hide else np.zeros_like(p)
        if kind == WHOLE and group_hide:
            p, q = give_back_strays(p, q)
        pick, hide = torch.from_numpy(p), torch.from_numpy(q)
        px = h / 544.0
        view = images if kind == SURFACE else build_view(images, pick, hide, round(hide_margin * px))
        print("[RotoPick] %s | found %d, roto %s | %s" % (find, len(items), ",".join(str(i + 1) for i in chosen), kind))
        ui["kind"] = kind
        return {"ui": {"rotopick": [ui]},
                "result": (view, {"pick": pick, "hide": hide, "kind": kind, "px": px}, pick.float())}

    @staticmethod
    def _clicked(text):
        """one object per positive click; negative clicks belong to the positive one before them"""
        try:
            pts = json.loads(text) if (text or "").strip() else []
        except ValueError:
            return []
        out = []
        for x, y, on in pts:
            if on:
                out.append(([(x, y)], []))
            elif out:
                out[-1][1].append((x, y))
        return out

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
    def _preview(frame, items, chosen, at, n):
        """the pick frame and a map of object numbers; the browser colours it, so clicking needs no new run"""
        h, w = frame.shape[:2]
        img = (frame.clamp(0, 1).cpu().numpy() * 255 + 0.5).astype(np.uint8)
        ids = np.zeros((h, w), np.uint8)
        order = sorted(range(len(items)), key=lambda i: -float(items[i][1].sum()))     # small things on top
        for i in order[:250]:
            ids[items[i][1].numpy()] = i + 1
        k = min(1.0, 960 / max(h, w))
        size = (max(1, round(w * k)), max(1, round(h * k)))
        from PIL import Image
        img = np.asarray(Image.fromarray(img).resize(size, Image.LANCZOS))
        ids = np.asarray(Image.fromarray(ids).resize(size, Image.NEAREST))
        return {"frame": _save_temp(img, "frame"), "ids": _save_temp(ids, "ids"), "names": [t for t, _ in items],
                "chosen": [i + 1 for i in chosen], "at": at, "total": n}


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
                "clean_edges": ("BOOLEAN", {"default": True, "tooltip": "Give soft edges the subject's own colour instead of "
                                                                        "the old background's. The alpha does not change."}),
                "solid_above": ("FLOAT", {"default": 0.96, "min": 0.5, "max": 1.0, "step": 0.01,
                                          "tooltip": "Matte values above this become fully solid."}),
                "clear_below": ("FLOAT", {"default": 0.04, "min": 0.0, "max": 0.5, "step": 0.01,
                                          "tooltip": "Matte values below this become fully clear (removes faint haze)."}),
            },
            "optional": {"roto_pick": ("ROTO_PICK", {"tooltip": "From Roto Pick. Not connected or switched off: LTX's matte "
                                                                "as it is."})},
        }

    def finish(self, original, ltx_matte, clean_edges, solid_above, clear_below, roto_pick=None):
        dev = _device()
        n, h, w = original.shape[:3]
        if ltx_matte.shape[0] < n or ltx_matte.shape[1:3] != original.shape[1:3]:
            raise ValueError("Roto Finish: the matte is %d x %d, %d frames, but the original is %d x %d, %d frames." % (
                ltx_matte.shape[2], ltx_matte.shape[1], ltx_matte.shape[0], w, h, n))
        rgba, alphas = [], []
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
            if clean_edges:
                rgb = clean_edges_fn(rgb, a)
            rgba.append(torch.cat([rgb, a[..., None]], -1).cpu())
            alphas.append(a.cpu())
        return (torch.cat(rgba, 0), torch.cat(alphas, 0))

    @staticmethod
    def _surface(rgb, pick, foreground, px):
        """sky, floor ...: SAM's area following the picture's own edges; where a person stands in front, the inverse of
        LTX's matte of that person, so hair against the sky stays hair"""
        soft = follow_picture(pick.float(), rgb, r=max(2, round(5 * px)))
        near = blur((grow(pick, round(10 * px)) > 0).float(), 2 * px)
        fg = blur((grow(foreground > 0.5, round(14 * px)) > 0).float(), 3 * px)       # around the people
        wide = blur((grow(pick, round(24 * px)) > 0).float(), 3 * px)
        return (soft * near * (1 - fg) + (1 - foreground) * wide * fg).clamp(0, 1)


clean_edges_fn = clean_edges      # the node's switch has the same name as the function

NODE_CLASS_MAPPINGS = {"RotoPick": RotoPick, "RotoFinish": RotoFinish}
NODE_DISPLAY_NAME_MAPPINGS = {"RotoPick": "Roto Pick (SAM 3.1)", "RotoFinish": "Roto Finish (RGBA)"}
