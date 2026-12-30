"""the live picker, with a pretend SAM (see fake_world in test_roto_pick.py)"""
import importlib

import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("scipy")

from test_roto_pick import fake_world, rp  # noqa: E402,F401


@pytest.fixture
def world(rp, monkeypatch):  # noqa: F811
    lp = importlib.import_module("live_pick")
    monkeypatch.setattr(lp, "rp", rp)
    img, a, b, calls = fake_world(rp, monkeypatch)
    bag = torch.zeros(24, 96, 96, dtype=torch.bool)
    bag[:, 50:70, 20:33] = True                      # held by A

    def point(model, frame, pos, neg):
        f = round(float(frame[0, 0, 0, 0]) * 100)
        (x, y), = pos
        for m in (bag, a, b):
            if bool(m[f, int(y * 96), int(x * 96)]):
                return m[f].clone()
        return torch.zeros(96, 96, dtype=torch.bool)
    monkeypatch.setattr(rp, "segment_points", point)
    old = rp.track

    def track(model, images, masks, at):
        out = old(model, images, masks, at)
        for k, m in enumerate(masks):
            if torch.equal(m, bag[at]):
                out[:, k] = bag
        return out
    monkeypatch.setattr(rp, "track", track)
    return lp, img, a, b, bag


def new(world):
    return world[0].Picker(world[1], None, None)


share = lambda m, of: float((m & of).sum()) / float(of.sum())


def test_a_click_is_there_at_once_and_follows_later(world):
    lp, img, a, b, bag = world
    p = new(world)
    assert p.add_point(.7, .5, 15) == "Added" and not p.based
    assert [t["name"] for t in p.list()] == ["person"] and p.ids(15, (96, 96))[48, 67] == 1
    assert p.ids(20, (96, 96)).max() == 0
    p.finish()
    assert len(p.things) == 2 and p.ids(20, (96, 96))[48, 67] == 1       # the same person as the one found in the clip
    pick, hide, kind, _ = p.masks()
    assert kind == lp.rp.WHOLE and share(pick[12:], b[12:]) > .95 and not bool((pick & a).any()) and share(hide, a) > .9


def test_remove_takes_the_whole_thing_out_and_undo_brings_it_back(world):
    p = new(world)
    p.finish()
    for x in (.2, .7):
        p.handle({"do": "point", "add": True, "x": x, "y": .3, "frame": 15})
    assert sum(t.pick for t in p.things) == 2
    p.handle({"do": "point", "add": False, "x": .2, "y": .3, "frame": 15})
    assert p.said == "Removed" and [t["at"] >= 10 for t in p.list()] == [True]
    p.handle({"do": "undo"})
    assert len(p.list()) == 2
    p.handle({"do": "clear"})
    assert p.list() == [] and len(p.things) == 2                         # still known, so still hidden
    p.handle({"do": "undo"})
    assert len(p.list()) == 2


def test_only_a_part_can_be_cut_out(world):
    lp, img, a, b, bag = world
    p = new(world)
    p.finish()
    p.add_point(.2, .3, 0)
    assert p.remove_point(.27, .6, 0, part=True) == "Cut out"
    pick, hide, _, _ = p.masks()
    assert share(pick, a & ~bag) > .9 and share(pick, bag) < .1 and share(hide, bag) > .9
    assert p.add_point(.27, .6, 0) == "Put back" and not any(t.cut for t in p.things)


def test_a_held_thing_can_be_added_by_itself(world):
    lp, img, a, b, bag = world
    p = new(world)
    p.add_point(.27, .6, 0, part=True)
    pick, hide, kind, _ = p.masks()
    assert kind == lp.rp.PART and share(pick, bag) > .9 and share(pick, a & ~bag) < .1


def test_everybody_by_name_also_who_comes_in_later(world):
    lp, img, a, b, bag = world
    p = new(world)
    assert p.add_word("person", 0) == "Found: 1 × person"
    p.finish()
    assert len(p.list()) == 2
    p.remove_word("people", 0)
    assert p.list() == []


def test_a_saved_pick_is_the_same_after_loading(world, tmp_path):
    lp, img, a, b, bag = world
    for early in (True, False):                                          # GO before and after everything was followed
        p = new(world)
        if not early:
            p.finish()
        p.add_point(.2, .3, 0)
        p.remove_point(.27, .6, 0, part=True)
        if not early:
            p.finish()
        path = str(tmp_path / "x" / "pick.npz")
        p.save(path, "clip")
        q = new(world).load(path, "clip")
        for m, n in zip(p.masks()[:2], q.masks()[:2]):
            assert torch.equal(m, n)
    with pytest.raises(ValueError, match="another length"):
        new(world).load(path, "another")


def editor(world, monkeypatch, tmp_path):
    lp, img = world[:2]
    sp = lp.shot_plan
    monkeypatch.setattr(lp.rp.folder_paths, "get_temp_directory", lambda: str(tmp_path))
    plan = sp.Plan(str(tmp_path / "u"), send=lambda s: None, remaining=lambda: 1, watch=False)
    monkeypatch.setattr(sp, "_PLAN", plan)
    monkeypatch.setattr(sp, "check_stopped", lambda: None)
    return plan


def test_clicks_are_answered_while_sam_is_following(world, monkeypatch, tmp_path):
    lp, img = world[:2]
    plan = editor(world, monkeypatch, tmp_path)
    plan.show_single("v", "this video")
    p = new(world)
    ed = lp.Editor(plan, p, img, check=lambda: None)
    step, seen = ed.hook(None), []
    ed.text = "Following"

    def base():
        plan.command({"do": "point", "add": True, "x": .2, "y": .3, "frame": 0, "shot": "v"})
        step(1, 10)
        seen.append(len(p.list()))
        plan.go("pick", "v")
        step(2, 10)
        seen.append("never here")
    monkeypatch.setattr(p, "_base", base)
    assert ed.run() == "go" and seen == [1]


def test_go_without_a_pick_does_nothing(world, monkeypatch, tmp_path):
    lp, img = world[:2]
    plan = editor(world, monkeypatch, tmp_path)
    plan.show_single("v", "this video")
    ed = lp.Editor(plan, new(world), img, check=lambda: None)
    plan.go("pick", "v")
    assert ed._answer() and ed.end is None
    plan.command({"do": "skip", "shot": "v"})
    assert ed.run() == "skip"


def test_the_node_shows_saves_and_rotos(world, monkeypatch, tmp_path):
    lp, img, a, b, bag = world
    rp_, sp = lp.rp, lp.shot_plan
    plan = editor(world, monkeypatch, tmp_path)
    monkeypatch.setattr(rp_, "_blocker", lambda: lambda m: ("stop", m))
    monkeypatch.setattr(rp_, "_live_pick", lambda: lp)
    for name in ("given", "plan"):
        monkeypatch.setattr(rp_, name, getattr(sp, name))
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    shot = {"key": sp.key_of(str(video)), "name": "v", "label": "", "i": 0}
    node = rp_.RotoPick()
    run = lambda prompt: node.pick(img, None, None, True, "person", "", 0, "auto", .4, 8, wait_for_go=True, prompt=prompt)
    job = {}
    sp.give(job, shot, "auto")
    assert node.check_lazy_status(wait_for_go=True, prompt=job) == []    # SAM is not loaded for an automatic shot
    out = run(job)["result"]
    assert out[0] is img and out[1] is None
    job = {}
    sp.give(job, shot, "edit")
    assert node.check_lazy_status(wait_for_go=True, prompt=job) == ["sam_model", "sam_clip"]
    plan._show(shot, 1, 1)
    plan.command({"do": "point", "add": True, "x": .2, "y": .3, "frame": 0, "shot": shot["key"]})
    plan.go("pick", shot["key"])
    assert run(job)["result"] == (("stop", None),) * 3 and plan.is_saved(shot["key"]) and plan.owed == 1
    job = {}
    sp.give(job, shot, "saved")
    pick = run(job)["result"][1]["pick"]
    assert share(pick, a) > .95 and not bool((pick & b).any())
