import importlib
import os
import sys

import pytest

torch = pytest.importorskip("torch")      # CI has no torch: these run where ComfyUI is


@pytest.fixture
def ls(nodes_mod):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return importlib.import_module("long_shot")


def test_parts_are_even_fit_ltx_and_cover_every_frame(ls):
    for most in (41, 97, 149, 150, 241):
        for overlap in (8, 16, 24):
            for n in range(1, 1300, 7):
                parts = ls.plan_parts(n, most, overlap)
                if n <= most:
                    assert parts == [(0, n)]
                if len(parts) == 1:
                    assert n <= most + 7                                # as many as `most` are padded to for LTX
                    continue
                sizes = [b - a for a, b in parts]
                assert parts[0][0] == 0 and n <= parts[-1][1] < n + 8
                assert all(s % 8 == 1 and s <= most for s in sizes) and max(sizes) - min(sizes) <= 8
                assert all(p[1] - q[0] == overlap + 1 for p, q in zip(parts, parts[1:]))
    assert len(ls.plan_parts(153)) == 1 and len(ls.plan_parts(401)) == 3


class Graph:
    """ComfyUI's dynamic prompt and just enough of its executor: runs what a node needs, and what a node expands to"""

    def __init__(self, nodes, classes):
        self.nodes, self.classes, self.done, self.ran = dict(nodes), classes, {}, []

    def get_node(self, i):
        return self.nodes[i]

    def all_node_ids(self):
        return set(self.nodes)

    def get_display_node_id(self, i):
        return i

    def run(self, i):
        if i in self.done:
            return self.done[i]
        node = self.nodes[i]
        link = lambda v: isinstance(v, list)
        kw = {k: self.run(v[0])[v[1]] if link(v) else v for k, v in node["inputs"].items()}
        cls = self.classes[node["class_type"]]
        if "hidden" in cls.INPUT_TYPES():
            kw.update(dynprompt=self, unique_id=i)
        self.ran.append(i)
        out = getattr(cls(), cls.FUNCTION)(**kw)
        if isinstance(out, dict):
            assert not set(out["expand"]) & set(self.nodes)
            self.nodes.update(out["expand"])
            out = tuple(self.run(v[0])[v[1]] if link(v) else v for v in out["result"])
        self.done[i] = out
        return out


def world(ls, n, matte, wire=True):
    """clip (padded for LTX) -> Split -> LTX (two nodes; one more input from outside) -> Join. Frame k is painted k."""
    seen = []

    class LTX:
        FUNCTION = "go"
        INPUT_TYPES = staticmethod(dict)

        def go(self, images, gain):
            seen.append((int(images[0, 0, 0, 0]), len(images)))
            assert len(images) % 8 == 1
            return (matte(images, len(seen)) * gain,)

    class Decode:
        FUNCTION = "go"
        INPUT_TYPES = staticmethod(dict)

        def go(self, images, frames):
            return (images[:frames, :4, :6],)

    class Gain:
        FUNCTION = "go"
        INPUT_TYPES = staticmethod(dict)

        def go(self):
            return (0, 2.0)
    pad = -(-(n - 1) // 8) * 8 + 1
    clip = torch.arange(pad).float().clamp(max=n - 1)[:, None, None, None].expand(pad, 8, 8, 3)
    g = Graph({"1": {"class_type": "SplitLongShot", "inputs": {"images": clip, "max_frames": 149, "overlap": 8, "frames": n}},
               "2": {"class_type": "Gain", "inputs": {}},
               "3": {"class_type": "LTX", "inputs": {"images": ["1", 0], "gain": ["2", 1]}},
               "4": {"class_type": "Decode", "inputs": {"images": ["3", 0], "frames": ["1", 2]}},
               "5": {"class_type": "JoinLongShot", "inputs": {"images": ["4" if wire else "2", 0], "parts": ["1", 1]}}},
              {**ls.NODE_CLASS_MAPPINGS, "LTX": LTX, "Decode": Decode, "Gain": Gain})
    return g, seen


@pytest.mark.parametrize("n", [1, 75, 149, 150, 153, 154, 200, 400, 1003])
def test_every_frame_comes_back_in_its_place(ls, n):
    g, seen = world(ls, n, lambda x, _: x)
    out = g.run("5")[0]
    assert out.shape == (n, 4, 6, 3) and torch.allclose(out[:, 1, 2, 0], torch.arange(n).float() * 2, atol=1e-3)
    assert len(seen) == len(ls.plan_parts(-(-(n - 1) // 8) * 8 + 1)) and all(k <= 153 for _, k in seen)
    assert g.ran.count("2") == 1                                        # what lies outside runs once
    if len(seen) > 1:
        assert [a for a, _ in seen] == [a for a, _ in ls.plan_parts(n)][1:] + [0]        # one after the other, the first one last


def test_no_jump_where_two_parts_meet(ls):
    """every part comes out a little lighter or darker"""
    g, _ = world(ls, 400, lambda x, k: torch.full_like(x, 0.1 * k))
    out = g.run("5")[0][:, 0, 0, 0]
    assert float((out[1:] - out[:-1]).abs().max()) < 0.06 and float(out.max() - out.min()) > 0.35


def test_a_stopped_run_goes_on_where_it_was(ls):
    ls._KEPT.clear()

    def matte(x, k):
        if k == stop:
            raise RuntimeError("out of memory")
        return x
    stop = 3
    g, seen = world(ls, 400, matte)
    with pytest.raises(RuntimeError):
        g.run("5")
    stop = 0
    g, seen = world(ls, 400, matte)
    out = g.run("5")[0]
    assert [a for a, _ in seen] == [0] and torch.allclose(out[:, 0, 0, 0], torch.arange(400).float() * 2, atol=1e-3)
    assert not ls._KEPT                                                 # all done: nothing is kept
    stop = 2
    g, seen = world(ls, 400, matte)
    with pytest.raises(RuntimeError):
        g.run("5")
    g, seen = world(ls, 400, lambda x, k: x)
    g.nodes["2"]["inputs"]["seed"] = 5                                  # another setting: from the start
    g.classes["Gain"].go = lambda self, seed: (0, 2.0)
    g.run("5")
    assert len(seen) == 3


def test_a_join_that_is_not_connected_right_is_explained(ls):
    g, _ = world(ls, 400, lambda x, _: x, wire=False)
    with pytest.raises(ValueError, match="Join Long Shot"):
        g.run("5")
    g, _ = world(ls, 100, lambda x, _: x, wire=False)                      # a short shot needs no Join
    assert len(g.run("1")[0]) == 105


def test_a_long_clip_goes_to_a_file_when_memory_is_short(ls, nodes_mod, monkeypatch):
    rp = importlib.import_module("roto_pick")
    monkeypatch.setattr(rp, "_free_memory", lambda: 0)
    folder = rp.folder_paths.get_temp_directory()
    x = rp.room(2, 8192, 8192, 3)
    x[1, 5, 5, 1] = 0.5
    assert len(os.listdir(folder)) == 1 and float(x[1, 5, 5, 1]) == 0.5 and x.shape == (2, 8192, 8192, 3)
    del x
    assert os.listdir(folder) == []
