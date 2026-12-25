# ComfyUI-RotoTools - Split Long Shot / Join Long Shot: LTX in parts, one result.
#
# LTX gets slow and runs out of memory on long clips. Split cuts the clip into even parts that overlap a little, runs
# everything that lies between Split and Join once per part (in the same Run, one after the other), and Join blends the
# mattes back into one, as long as the shot. A short clip goes through untouched.
#
#   what LTX sees -> Split Long Shot -> (LTX alpha gen as always) -> Join Long Shot -> Roto Finish
import json

import torch

try:
    from .roto_pick import _clip_key, room
except ImportError:                     # imported as a bare module (tests)
    from roto_pick import _clip_key, room

_KEPT = {}        # the parts of the shot in work: when a run fails or is stopped, the next one goes on from there


def plan_parts(n, most=149, overlap=8):
    """[(start, stop)] of even parts with at most `most` frames. LTX wants 8k+1 frames, so parts start on multiples of 8
    and are 8k+1 long; the last one may stop after the end (its last frame is repeated then)."""
    k = -(-(n - 1) // 8)
    if k <= -(-(most - 1) // 8):        # 149 frames are padded to 153 for LTX: that is still one part
        return [(0, n)]
    cap, o = (most - 1) // 8, max(1, round(overlap / 8))
    m = -(-(k - o) // (cap - o))
    total, start, out = k + o * (m - 1), 0, []
    for i in range(m):
        size = total // m + (i < total % m)
        out.append((start, start + 8 * size + 1))
        start += 8 * (size - o)
    return out


def between(graph, split, join):
    """ids of the nodes that lead from `split` to the images of `join`, in no order"""
    links = lambda i: [v[0] for v in graph(i)["inputs"].values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)]
    leads, todo = {split: True}, []
    first = graph(join)["inputs"].get("images")
    if not isinstance(first, list):
        return []
    todo.append(first[0])
    while todo:                         # depth first, without recursion: a big workflow is a deep one
        i = todo[-1]
        if i in leads:
            todo.pop()
            continue
        new = [x for x in links(i) if x not in leads]
        if new:
            todo += new
            continue
        leads[i] = any(leads[x] for x in links(i))
        todo.pop()
    return [i for i, yes in leads.items() if yes and i != split] if leads[first[0]] else []


def settings(graph, split, body):
    """everything that decides what LTX makes of a part, as text: the nodes between Split and Join and what feeds them,
    without what feeds Split (that is the video, and it is compared by its pictures)"""
    def feeding(ids, stop=()):
        seen, todo = set(), list(ids)
        while todo:
            i = todo.pop()
            if i not in seen and i not in stop:
                seen.add(i)
                todo += [v[0] for v in graph(i)["inputs"].values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)]
        return seen
    ids = feeding(body, feeding([split]))
    return json.dumps([[i, graph(i)["class_type"], graph(i)["inputs"]] for i in sorted(ids)], sort_keys=True, default=lambda x: type(x).__name__)


def ramp(n):
    """how much the later part counts on the n frames two parts share"""
    return (torch.arange(1, n + 1).float() / (n + 1))[:, None, None]


class _Clip:
    """the clip on its way through the parts; let go of when the last part has been handed out"""

    def __init__(self, images, ranges, frames, key):
        self.images, self.ranges, self.frames, self.key = images, ranges, frames, key


class SplitLongShot:
    CATEGORY = "image/roto"
    FUNCTION = "split"
    RETURN_TYPES = ("IMAGE", "LONG_SHOT", "INT")
    RETURN_NAMES = ("part", "parts", "part_frames")
    OUTPUT_TOOLTIPS = ("To LTX, where the clip went.", "Connect to Join Long Shot.",
                       "The frames of this part: for the node that cuts LTX's extra frames off again.")
    DESCRIPTION = ("Long shots in one Run: a clip with more than max_frames frames is cut into even parts that overlap a "
                   "little; everything between this node and Join Long Shot runs once per part, and Join puts the mattes "
                   "back together. Shorter clips go through untouched.")
    SEARCH_ALIASES = ["long video", "chunk", "segments", "split video", "context window"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE", {"tooltip": "The clip for LTX: ltx_sees of Roto Pick, or the padded clip."}),
                "max_frames": ("INT", {"default": 149, "min": 41, "max": 2001,
                                       "tooltip": "Longer shots are cut into parts of at most this many frames."}),
                "overlap": ("INT", {"default": 8, "min": 8, "max": 24, "step": 8,
                                    "tooltip": "Frames two parts share. The matte is blended there, so no jump shows."}),
            },
            "optional": {"frames": ("INT", {"forceInput": True, "tooltip": "The real number of frames of the shot, without the "
                                                                          "ones added for LTX."})},
            "hidden": {"dynprompt": "DYNPROMPT", "unique_id": "UNIQUE_ID"},
        }

    def split(self, images, max_frames, overlap, frames=None, dynprompt=None, unique_id=None):
        n = len(images)
        real = min(frames or n, n)
        ranges = plan_parts(n, max_frames, overlap)
        if len(ranges) == 1:
            return (images, {"ranges": ranges, "frames": real}, real)
        node = dynprompt.get_node
        joins = [i for i in dynprompt.all_node_ids() if node(i)["class_type"] == "JoinLongShot"
                 and node(i)["inputs"].get("parts") == [unique_id, 1]]
        body = between(node, unique_id, joins[0]) if len(joins) == 1 else []
        if not body:
            raise ValueError("Split Long Shot: this shot has %d frames and needs %d parts. Connect `parts` to ONE Join Long Shot, and "
                             "the matte that LTX makes from `part` to the `images` of that Join." % (real, len(ranges)))
        print("[SplitLongShot] %d frames -> %d parts: %s" % (
            real, len(ranges), ", ".join("%d-%d" % (a + 1, min(b, real)) for a, b in ranges)))
        key = _clip_key(images, ranges, real, settings(node, unique_id, body))
        clip, graph, so_far, done = _Clip(images, ranges, real, key), {}, None, 0
        if _KEPT.get("key") == key:
            so_far, done = _KEPT["so_far"], _KEPT["index"]
            print("[SplitLongShot] going on after part %d, the run before was stopped there" % (done + 1))
        else:
            _KEPT.clear()
        name = lambda i, x: "%s.part%d.%s" % (unique_id, i, x)
        matte = node(joins[0])["inputs"]["images"]
        # the 2nd part up to the last one run here, each after the one before; then the workflow itself does the first
        for i in [*range(done + 1, len(ranges)), 0]:
            part = {"clip": clip, "index": i}
            if so_far:
                part["after"] = so_far
            graph[name(i, "clip")] = {"class_type": "LongShotPart", "inputs": part}
            if i == 0:
                break

            def link(v):
                if not (isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)):
                    return v
                if v[0] == unique_id:                                 # part, parts, part_frames
                    return clip if v[1] == 1 else [name(i, "clip"), 0 if v[1] == 0 else 1]
                return [name(i, v[0]), v[1]] if v[0] in body else v
            for b in body:
                graph[name(i, b)] = {"class_type": node(b)["class_type"], "override_display_id": dynprompt.get_display_node_id(b),
                                     "inputs": {k: link(v) for k, v in node(b)["inputs"].items()}}
            add = {"images": link(matte), "clip": clip, "index": i}
            if so_far:
                add["so_far"] = so_far
            so_far = [name(i, "add"), 0]
            graph[so_far[0]] = {"class_type": "LongShotAdd", "inputs": add}
        first = name(0, "clip")
        return {"result": ([first, 0], so_far, [first, 1]), "expand": graph}


class LongShotPart:
    """used by Split Long Shot itself: hands out one part of the clip"""
    CATEGORY = "image/roto"
    FUNCTION = "part"
    RETURN_TYPES = ("IMAGE", "INT")
    DEPRECATED = True                   # not for placing by hand: keeps it out of the node menu

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"clip": ("LONG_SHOT_CLIP",), "index": ("INT", {"default": 0})}, "optional": {"after": ("LONG_SHOT",)}}

    def part(self, clip, index, after=None):
        a, b = clip.ranges[index]
        x = clip.images[a:b]
        print("[SplitLongShot] part %d of %d" % (index + 1, len(clip.ranges)))
        if len(x) < b - a:
            x = torch.cat([x, x[-1:].expand(b - a - len(x), -1, -1, -1)])
        if index == 0:                  # the last one to be handed out: the long clip is not needed any more
            x, clip.images = x.clone(), None
        return (x, min(b, clip.frames) - a)


class LongShotAdd:
    """used by Split Long Shot itself: puts the matte of one part into the long one"""
    CATEGORY = "image/roto"
    FUNCTION = "add"
    RETURN_TYPES = ("LONG_SHOT",)
    DEPRECATED = True

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"images": ("IMAGE",), "clip": ("LONG_SHOT_CLIP",), "index": ("INT", {"default": 1})},
                "optional": {"so_far": ("LONG_SHOT",)}}

    def add(self, images, clip, index, so_far=None):
        (a, b), before = clip.ranges[index], clip.ranges[index - 1][1]
        b = min(b, clip.frames)
        x, k = _matte(images, b - a), min(before, b) - a
        if so_far is None:
            so_far = {"ranges": clip.ranges, "frames": clip.frames, "matte": room(clip.frames, *x.shape[1:]), "head": x[:k].clone()}
        else:
            w = ramp(before - a)[:k]
            x = torch.cat([so_far["matte"][a:a + k] * (1 - w) + x[:k] * w, x[k:]])
        so_far["matte"][a:b] = x
        _KEPT.update(key=clip.key, so_far=so_far, index=index)
        return (so_far,)


def _matte(images, n):
    if len(images) < n:
        raise ValueError("Join Long Shot: a part came back with %d frames instead of %d. Connect `part_frames` of Split Long Shot to "
                         "the node that cuts LTX's extra frames off." % (len(images), n))
    return images[:n, ..., 0].float().cpu()


class JoinLongShot:
    CATEGORY = "image/roto"
    FUNCTION = "join"
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("ltx_matte",)
    OUTPUT_TOOLTIPS = ("The matte of the whole shot, to Roto Finish.",)
    DESCRIPTION = ("The other half of Split Long Shot: blends the mattes of all parts into one, as long as the shot. A shot that was "
                   "not split goes through as it is.")
    SEARCH_ALIASES = ["long video", "merge parts", "join video"]

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"images": ("IMAGE", {"tooltip": "LTX's matte, cropped back to the original size."}),
                             "parts": ("LONG_SHOT", {"tooltip": "From Split Long Shot."})}}

    def join(self, images, parts):
        if "matte" not in parts:
            return (images[:parts["frames"]],)
        out, (_, b), a = parts["matte"], parts["ranges"][0], parts["ranges"][1][0]
        x, w = _matte(images, b), ramp(b - a)[:len(parts["head"])]
        out[:a] = x[:a]
        out[a:b] = x[a:] * (1 - w) + parts["head"] * w
        _KEPT.clear()
        return (out[..., None].expand(-1, -1, -1, 3),)          # grey: three channels without three times the memory


NODE_CLASS_MAPPINGS = {"SplitLongShot": SplitLongShot, "JoinLongShot": JoinLongShot, "LongShotPart": LongShotPart,
                       "LongShotAdd": LongShotAdd}
NODE_DISPLAY_NAME_MAPPINGS = {"SplitLongShot": "Split Long Shot", "JoinLongShot": "Join Long Shot",
                              "LongShotPart": "Long shot part (used by Split Long Shot)",
                              "LongShotAdd": "Long shot add (used by Split Long Shot)"}
