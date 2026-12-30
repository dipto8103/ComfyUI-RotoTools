"""
ComfyUI-RotoTools - the live picker behind Roto Pick: add and remove things in one shot, see them at once.

A click is answered on the frame it was made on (one look of SAM, well under a second). Following everything through the
clip takes much longer, so that happens in between: SAM reports every frame it has done, and there waiting clicks are
answered first. GO does not wait for it either: what is not followed yet is followed when the shot is rotoed.
"""
import io
import json
import os
import time
import types

import numpy as np
import torch
import torch.nn.functional as F

import folder_paths

if __package__:
    from . import roto_pick as rp, shot_plan
else:
    import roto_pick as rp
    import shot_plan

PERSON = "person"


class Done(Exception):
    """GO or "automatic" was pressed while SAM was still following"""


class Thing:
    """one thing in the shot. pick: to roto; cut: a piece taken out of the pick; neither: a person who gets hidden"""

    def __init__(self, id, term, at, mask, by, pick=False, cut=False, track=None):
        self.id, self.term, self.at, self.mask, self.by = id, term, at, mask, by      # by: base / click / word
        self.pick, self.cut, self.track = pick, cut, track                            # track: (Cast, index)
        self._first = (None, at)

    def on(self, f):
        """its mask on frame f, None when it is not there or not known"""
        m = self.mask if f == self.at else self.track[0].one(self.track[1], slice(f, f + 1))[0] if self.track else None
        return m if m is not None and bool(m.any()) else None


    def first(self):
        """the frame it comes in on"""
        if self.track and self._first[0] is not self.track:
            seen = self.track[0].seen(self.track[1])
            self._first = (self.track, int(seen.argmax()) if seen.any() else self.at)
        return self._first[1]


def _fit(m, shape):
    return m if m.shape == tuple(shape) else F.interpolate(m[None, None].float(), size=shape, mode="area")[0, 0] > 0.5


def _iou(a, b):
    a = _fit(a, b.shape) if a.shape[0] > b.shape[0] else a
    b = _fit(b, a.shape)
    return float((a & b).sum()) / max(float((a | b).sum()), 1.0)


def _at(m, x, y):
    h, w = m.shape
    return bool(m[min(int(y * h), h - 1), min(int(x * w), w - 1)])


class Picker:
    def __init__(self, images, model, clip, also_hide="", confidence=0.4, tell=lambda text, part=None: None):
        self.images, self.model, self.clip = images, model, clip
        self.also, self.confidence, self.tell = rp.split_terms(also_hide), confidence, tell
        self.n, self.h, self.w = images.shape[:3]
        self.things, self.next_id, self.everyone, self.rev = [], 1, False, 0
        self.words = []                  # words whose latecomers are not looked for yet: [(term, frame, ids of the things)]
        self.based = False               # is it known who is in the clip?
        self.looks, self.past = {}, []
        self.said = ""

    # ---------------------------------------------------------------- finding on one frame
    def people(self, f):
        """everybody SAM calls a person on frame f"""
        if f not in self.looks:
            self.looks[f] = [m.cpu() for m in rp.find_objects(self.model, self.clip, self.images[f:f + 1, ..., :3], PERSON, 0.4)]
        return self.looks[f]

    def _new(self, term, at, mask, by, **k):
        t = Thing(self.next_id, term, at, mask, by, **k)
        self.next_id += 1
        self.things.append(t)
        return t

    def _same(self, m, f, least=0.5):
        """the thing we already know that this mask on frame f shows"""
        best = max(((_iou(m, o), t.id, t) for t in self.things if not t.cut for o in [t.on(f)] if o is not None),
                   default=(0, 0, None), key=lambda x: x[:2])
        return best[2] if best[0] >= least else None

    def _under(self, x, y, f, ok=lambda t: True):
        hit = [(float(m.float().mean()), t.id, t) for t in self.things if ok(t) for m in [t.on(f)] if m is not None and _at(m, x, y)]
        return min(hit, key=lambda a: a[:2])[2] if hit else None

    # ---------------------------------------------------------------- what the person does. Each gives back a short sentence
    def remember(self):
        self.past = self.past[-49:] + [([(t, t.pick, t.cut) for t in self.things], self.everyone, list(self.words))]

    def add_point(self, x, y, f, part=False):
        f = min(max(int(f), 0), self.n - 1)
        cut = self._under(x, y, f, lambda t: t.cut)
        if cut:
            self.things.remove(cut)
            return "Put back"
        if not part:
            t = self._under(x, y, f)
            if t:
                was, t.pick = t.pick, True
                return "This is already added" if was else "Added"
            for m in [] if self.based else self.people(f):       # nobody followed yet: whoever stands there on this frame
                if _at(m, x, y):
                    t = self._same(m, f)
                    if t:
                        t.pick = True
                    else:
                        self._new(PERSON, f, m, "base", pick=True)
                    return "Added"
        m = rp.segment_points(self.model, self.images[f:f + 1, ..., :3], [(x, y)], []).cpu()
        if not bool(m.any()):
            return "Nothing found there, click a bit further in"
        t = None if part else self._same(m, f, 0.7)
        if t:
            t.pick = True
        else:
            self._new(None, f, m, "click", pick=True)
        return "Added"

    def _drop(self, t):
        """a person stays known (and hidden from LTX); anything else was only here because it was added"""
        t.pick = False
        if t.by != "base":
            self.things.remove(t)

    def remove_point(self, x, y, f, part=False):
        f = min(max(int(f), 0), self.n - 1)
        t = self._under(x, y, f, lambda t: t.pick)
        if not t:
            return "Nothing is added there"
        if not part:
            self._drop(t)
            self.everyone = False
            return "Removed"
        m = rp.segment_points(self.model, self.images[f:f + 1, ..., :3], [(x, y)], []).cpu()
        mine = _fit(t.on(f), m.shape)
        if not bool((m & mine).any()):
            return "Nothing found there, click a bit further in"
        if float((m & mine).sum()) > 0.85 * float(mine.sum()):
            return "That spot means the whole thing, not a part of it. Click another spot, or type the name of the part"
        self._new(None, f, m, "click", cut=True)
        return "Cut out"

    def _find(self, term, f):
        """(frame, masks) of everything called so, on this frame or else on a few others"""
        for at in [f] + [k for k in (0, self.n // 2, self.n // 4, 3 * self.n // 4, self.n - 1) if k != f]:
            ms = self.people(at) if term == PERSON else \
                [m.cpu() for m in rp.find_objects(self.model, self.clip, self.images[at:at + 1, ..., :3], term, self.confidence)]
            if ms:
                return at, ms
        return f, []

    def add_word(self, text, f):
        f, got = min(max(int(f), 0), self.n - 1), []
        for term in rp.split_terms(text):
            term = PERSON if term.lower() in ("person", "people", "persons", "everybody", "everyone") else term
            if term == PERSON:
                self.everyone = True
                for t in self.things:
                    t.pick = t.pick or (t.term == PERSON and t.by == "base")
                if self.based:
                    got.append("%d people" % sum(t.term == PERSON and t.pick for t in self.things))
                    continue
            at, ms = self._find(term, f)
            ids = []
            for m in ms:
                t = self._same(m, at)
                if t:
                    t.pick = True
                else:
                    t = self._new(term, at, m, "base" if term == PERSON else "word", pick=True)
                ids.append(t.id)
            if ms and term != PERSON:
                self.words.append((term, at, ids))
            got.append("%d × %s%s" % (len(ms), term, "" if at == f or not ms else " (frame %d)" % (at + 1)) if ms else "no %s here" % term)
        return "Found: " + ", ".join(got) if got else "Type a name first"

    def remove_word(self, text, f):
        f, n = min(max(int(f), 0), self.n - 1), 0
        for term in rp.split_terms(text):
            if term.lower() in ("person", "people", "persons", "everybody", "everyone"):
                term, self.everyone = PERSON, False
            self.words = [w for w in self.words if w[0].lower() != term.lower()]
            named = [t for t in self.things if t.pick and (t.term or "").lower() == term.lower()]
            for t in named:
                self._drop(t)
            n += len(named)
            if named:
                continue
            at, ms = self._find(term, f)
            for m in ms:
                t = self._same(m, at)
                if t and t.pick:
                    self._drop(t)
                    n += 1
                elif any(t.pick and (o := t.on(at)) is not None and bool((m & _fit(o, m.shape)).any()) for t in self.things):
                    self._new(term, at, m, "word", cut=True)
                    n += 1
        return "Removed: %d" % n if n else "Nothing called so is added"

    def toggle(self, id):
        for t in list(self.things):
            if t.id == id:
                if t.cut:
                    self.things.remove(t)
                    return "Put back"
                if t.pick:
                    self._drop(t)
                    self.everyone = False
                    return "Removed"
                t.pick = True
                return "Added"
        return ""

    def undo(self):
        if not self.past:
            return "Nothing to undo"
        old, self.everyone, self.words = self.past.pop()
        known = {id(t) for t, _, _ in old}
        new = [t for t in self.things if id(t) not in known and t.by == "base"]        # found by itself in the meantime: stays
        for t in new:
            t.pick = self.everyone and t.term == PERSON
        self.things = [t for t, _, _ in old] + new
        for t, pick, cut in old:
            t.pick, t.cut = pick, cut
        return "Undone"

    def clear(self):
        self.everyone, self.words = False, []
        self.things = [t for t in self.things if t.by == "base"]
        for t in self.things:
            t.pick = False
        return "Everything removed"

    def handle(self, c):
        """a command from the browser"""
        do, f = c.get("do"), c.get("frame", 0)
        if do != "undo":
            self.remember()
        if do == "point":
            self.said = (self.add_point if c.get("add") else self.remove_point)(float(c["x"]), float(c["y"]), f, bool(c.get("part")))
        elif do == "word":
            self.said = (self.add_word if c.get("add") else self.remove_word)(str(c.get("text", "")), f)
        elif do in ("undo", "clear"):
            self.said = getattr(self, do)()
        elif do == "toggle":
            self.said = self.toggle(int(c.get("id", 0)))
        self.rev += 1

    # ---------------------------------------------------------------- following, piece by piece
    def todo(self):
        """the next piece of work that is left, or None"""
        if not self.based:
            return self._base
        if self.words:
            return self._word
        if any(t.track is None and (t.pick or t.cut) for t in self.things):
            return self._tracks
        return None

    def _base(self):
        """who is in the clip, all of it: they can be clicked everywhere, and whoever is not added gets hidden"""
        self.tell("Looking who is in the shot")
        start = next((f for f in dict.fromkeys((0, self.n // 2, self.n // 4, 3 * self.n // 4, self.n - 1)) if self.people(f)), 0)
        seeds = [(PERSON, m, start) for m in self.people(start)]
        for t in self.also:
            seeds += [(t, m.cpu(), start) for m in rp.find_objects(self.model, self.clip, self.images[start:start + 1, ..., :3], t, self.confidence)]
        cast = rp.find_cast(self.model, self.clip, self.images, seeds, [], [PERSON] + self.also, self.confidence)
        for i, o in enumerate(cast.objs):
            known = [t for t in self.things if t.track is None and not t.cut
                     and _iou(t.mask, cast.one(i, slice(t.at, t.at + 1))[0]) >= 0.5]
            if known:
                for t in known[:1]:
                    t.track = (cast, i)
                    t.term, t.by = t.term or PERSON, "base"
            else:
                self._new(o["term"], o["at"], o["mask"], "base", track=(cast, i), pick=self.everyone and o["term"] == PERSON)
        self.based = True

    def _word(self):
        """what a typed name also means on other frames"""
        word = term, at, ids = self.words[0]
        mine = [t for t in self.things if t.id in ids and not t.cut and t.on(at) is not None]
        masks = [_fit(t.on(at), (self.h, self.w)) for t in mine]
        union = torch.stack(masks).any(0) if mine else None
        self.tell("Following: %s" % term)
        if rp._is_surface([term]):
            if mine:
                rows = [found[term] for found in rp.search_clip(self.model, {term: rp._cond(self.clip, term, 24)}, self.images, self.confidence)]
                tr = torch.stack([small[[i for i in range(len(small)) if float(score[i]) >= self.confidence]].any(0) for _, small, score in rows])
                cast = rp.Cast()
                cast.add(term, at, union, tr)
                mine[0].at, mine[0].mask, mine[0].track = at, union, (cast, 0)
                self.things = [t for t in self.things if t not in mine[1:]]
        elif mine and rp.RotoPick._guess_kind([term], union, self.people(at)) != rp.PART:      # a part: only the ones known
            cast = rp.find_cast(self.model, self.clip, self.images, [(term, m, at) for m in masks], [term], [], self.confidence)
            for i, o in enumerate(cast.objs):
                if i < len(mine):
                    mine[i].track = mine[i].track or (cast, i)
                    continue
                t = self._same(o["mask"], o["at"])
                if t:
                    t.pick = True
                else:
                    self._new(term, o["at"], o["mask"], "word", track=(cast, i), pick=True)
        self.words = [w for w in self.words if w is not word]

    def _tracks(self):
        todo = [t for t in self.things if t.track is None and (t.pick or t.cut)]
        todo = [t for t in todo if t.at == todo[0].at]
        self.tell("Following what you added")
        tr = rp.track(self.model, self.images, [t.mask for t in todo], todo[0].at)
        for k, t in enumerate(todo):
            cast = rp.Cast()
            cast.add(t.term, t.at, t.mask, tr[:, k])
            t.track = (cast, 0)

    def work(self):
        job = self.todo()
        if job:
            job()
            self.rev += 1

    def finish(self):
        while self.todo():
            self.work()

    # ---------------------------------------------------------------- kept in a file until the shot's turn comes
    def save(self, path, key):
        head = {"n": self.n, "h": self.h, "w": self.w, "clip": key, "everyone": self.everyone, "words": self.words,
                "based": self.based, "things": []}
        arrays = {}
        for k, t in enumerate(self.things):
            head["things"].append({"id": t.id, "term": t.term, "at": t.at, "by": t.by, "pick": t.pick, "cut": t.cut,
                                   "size": t.track[0].size if t.track else 0})
            arrays["m%d" % k] = np.packbits(t.mask.numpy(), axis=-1)
            if t.track:
                arrays["t%d" % k] = t.track[0].bits[t.track[1]]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part = path[:-4] + ".part.npz"
        np.savez_compressed(part, head=np.array(json.dumps(head)), **arrays)
        os.replace(part, path)

    def load(self, path, key):
        with np.load(path, allow_pickle=False) as d:
            head = json.loads(str(d["head"]))
            if [head["n"], head["h"], head["w"], head["clip"]] != [self.n, self.h, self.w, key]:
                raise ValueError("Roto Pick: this shot is not the one you picked on any more (it was cropped or changed since). "
                                 "Press \"pick again\" on it in the grid.")
            for k, o in enumerate(head["things"]):
                t = Thing(o["id"], o["term"], o["at"], torch.from_numpy(np.unpackbits(d["m%d" % k], axis=-1, count=self.w).astype(bool)),
                          o["by"], o["pick"], o["cut"])
                if o["size"]:
                    c = rp.Cast()
                    c.objs, c.bits, c.size = [{"term": t.term, "at": t.at, "mask": t.mask}], [d["t%d" % k]], o["size"]
                    t.track = (c, 0)
                self.things.append(t)
        self.everyone, self.based = head["everyone"], head["based"]
        self.words = [tuple(w) for w in head["words"]]
        self.next_id = max([t.id for t in self.things], default=0) + 1
        return self

    # ---------------------------------------------------------------- the masks for LTX and Roto Finish
    def masks(self, kind="auto"):
        """(pick, hide, kind, words of the pick): (B,H,W) bool, everything followed"""
        self.finish()
        mine = [t for t in self.things if t.pick]
        if not mine:
            raise ValueError("Roto Pick: nothing is added in this shot any more. Press \"pick again\" on it in the grid.")
        rest = [t for t in self.things if not t.pick]
        named = [t.term for t in mine if t.term]
        at = mine[0].at
        if kind == "auto":
            around = lambda f: [_up(o, (self.h, self.w)) for t in self.things if t.term == PERSON for o in [t.on(f)] if o is not None] or self.people(f)
            whole = lambda ts, f: torch.stack([t.mask for t in ts if t.at == f]).any(0)
            if named and len(named) == len(mine) and rp._is_surface(named):
                kind = rp.SURFACE
            elif any(rp.RotoPick._guess_kind([w], whole(g, g[0].at), around(g[0].at)) == rp.PART
                     for w in dict.fromkeys(named) if w != PERSON for g in [[t for t in mine if t.term == w]]):
                kind = rp.PART
            else:
                kind = rp.WHOLE if named else rp.RotoPick._guess_kind([], whole(mine, at), around(at))
        things = mine + rest
        size = max(t.track[0].size for t in things if t.track)
        tr = torch.stack([_sized(t.track, size) if t.track else torch.zeros((self.n, size, size), dtype=torch.bool) for t in things], 1)
        p, q = rp.follow(self.model, self.clip, self.images, [(t.term, t.mask if t.at == at else None) for t in things], at,
                         set(range(len(mine))), self.confidence, {w for w in named} if kind == rp.PART else (), kind == rp.WHOLE, tr,
                         [] if kind == rp.SURFACE else [PERSON] + self.also)
        cuts = [k for k, t in enumerate(things) if t.cut]
        if cuts:
            for s in rp._batches(self.n):
                c = F.interpolate(tr[s][:, cuts].any(1)[:, None].float(), size=(self.h, self.w), mode="bilinear", align_corners=False)[:, 0] > 0.5
                p[s] &= ~c
                q[s] |= c
        return p, q, kind, named

    # ---------------------------------------------------------------- for the browser
    def list(self):
        out = []
        for t in list(self.things):
            if t.pick or t.cut:
                out.append({"id": t.id, "name": t.term or ("cut out" if t.cut else f"thing {t.id}"), "pick": t.pick, "cut": t.cut, "at": t.at,
                            "followed": t.track is not None, "first": t.first()})
        return out

    def ids(self, f, size):
        """(h,w) uint8 picture of thing numbers on frame f: small things on top, cut out pieces above all"""
        from PIL import Image
        ms = [(t.cut, -float(m.float().mean()), t.id, m) for t in list(self.things) for m in [t.on(f)] if m is not None and t.id < 256]
        out = np.zeros((size[1], size[0]), np.uint8)
        for _c, _a, i, m in sorted(ms, key=lambda x: x[:3]):
            out[np.asarray(Image.fromarray(m.numpy()).resize(size, Image.NEAREST))] = i
        return out


def _up(m, shape):
    return m if m.shape == tuple(shape) else F.interpolate(m[None, None].float(), size=shape, mode="bilinear", align_corners=False)[0, 0] > 0.5


def _sized(track, size):
    tr = track[0].one(track[1])
    if tr.shape[1:] == (size, size):
        return tr
    return torch.cat([F.interpolate(tr[s][:, None].float(), size=(size, size), mode="nearest")[:, 0] > 0 for s in rp._batches(len(tr), 32)])


class Editor:
    """the picker with the browser on the other side. Lives in ComfyUI's own job, on its own thread"""

    def __init__(self, plan, picker, images, check=None):
        self.plan, self.p = plan, picker
        self.files, self.size = rp._frame_files(images)
        self.cuts = rp.find_cuts(images)
        self.check = check or shot_plan.check_stopped
        self.busy, self.last, self.end = False, 0.0, None
        self.text = None
        picker.tell = self._tell

    def _tell(self, text, part=None):
        self.text = text
        self.plan.working(text, part)

    def describe(self):
        p = self.p
        return {"token": self.files[0]["filename"], "frames": len(self.files), "size": list(self.size),
                "rev": p.rev, "things": p.list(), "said": p.said, "undo": bool(p.past), "cuts": self.cuts}

    def frame_file(self, f):
        return os.path.join(folder_paths.get_temp_directory(), self.files[f]["filename"])

    def ids_png(self, f):
        from PIL import Image
        if not 0 <= f < len(self.files):
            raise IndexError(f)
        out = io.BytesIO()
        Image.fromarray(self.p.ids(f, self.size)).save(out, "PNG", compress_level=1)
        return out.getvalue()

    def _answer(self, wait=0.0):
        """do what the person asked for; True when something was done. Raises Done on GO"""
        c = self.plan.next_command(wait)
        if c is None:
            return False
        if c["do"] in ("go", "skip"):
            if c["do"] == "go" and not any(t.pick for t in self.p.things):
                return True
            self.end = c["do"]
            raise Done()
        was, self.busy = self.busy, True
        try:
            self.p.handle(c)
        except (KeyError, TypeError, ValueError) as e:
            self.p.said = "That did not work: %s" % e
        finally:
            self.busy = was
        self.last = time.monotonic()
        self.plan.tell()
        return True

    def hook(self, before):
        """SAM reports here after every frame: the moment to answer clicks that came in meanwhile"""
        def step(value, total, *a, **k):
            if before:
                before(value, total, *a, **k)
            if self.busy:                        # SAM's report about answering a click
                return
            self.busy = True
            try:
                self.check()
                while self._answer():
                    pass
                self.plan.working(self.text, value / total if total else None)
            finally:
                self.busy = False
        return step

    def run(self):
        """until GO ("go") or "automatic" ("skip")"""
        self.plan.opened(self)
        try:
            import comfy.utils as cu
        except ImportError:                      # tests
            cu = types.SimpleNamespace(PROGRESS_BAR_HOOK=None)
        before = cu.PROGRESS_BAR_HOOK
        cu.PROGRESS_BAR_HOOK = self.hook(before)
        try:
            while True:
                self.check()
                if self._answer(0.1) or time.monotonic() - self.last < 0.4 or not self.p.todo():
                    continue
                self.p.work()
                self.plan.working(None)
                self.plan.tell()
        except Done:
            return self.end
        finally:
            cu.PROGRESS_BAR_HOOK = before
