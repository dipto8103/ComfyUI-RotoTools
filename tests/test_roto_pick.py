import importlib
import os
import sys

import numpy as np
import pytest

torch = pytest.importorskip("torch")      # CI has no torch: these run where ComfyUI is
pytest.importorskip("scipy")


@pytest.fixture
def rp(nodes_mod, monkeypatch):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    mod = importlib.import_module("roto_pick")
    monkeypatch.setattr(mod, "_device", lambda: torch.device("cpu"))
    return mod


def disc(h, w, cx, cy, r):
    y, x = np.mgrid[0:h, 0:w]
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def test_words_and_numbers(rp):
    assert rp.split_terms("person, red car;hair\nPerson ,, ") == ["person", "red car", "hair"]
    assert rp.parse_numbers("1, 3-5") == {1, 3, 4, 5} and rp.parse_numbers("2 4") == {2, 4}
    assert rp.parse_numbers("") == set() and rp.parse_numbers("x") == set()
    assert rp._is_surface(["sky"]) and rp._is_surface(["wet floor", "sky"])
    assert rp._is_surface(["brick walls"]) and rp._is_surface(["the floor of the hall"]) and rp._is_surface(["wall behind her"])
    assert not any(rp._is_surface([t]) for t in ("water bottle", "wall clock", "road sign", "beach ball"))
    assert not rp._is_surface(["person"]) and not rp._is_surface(["sky", "person"]) and not rp._is_surface([])
    assert rp.RotoPick._clicked('[[0.1,0.2,1],[0.3,0.3,0],[0.5,0.5,1]]') == [([(0.1, 0.2)], [(0.3, 0.3)], 0, 0, False), ([(0.5, 0.5)], [], 0, 0, False)]
    assert rp.RotoPick._clicked("not json") == [] and rp.RotoPick._clicked("") == []


def test_the_same_thing_found_twice_counts_once(rp):
    a, b = torch.from_numpy(disc(60, 80, 30, 30, 15)), torch.from_numpy(disc(60, 80, 31, 30, 15))
    c = torch.from_numpy(disc(60, 80, 65, 30, 8))
    assert len(rp.dedupe([a, b, c])) == 2


def test_grow_distance_and_blur(rp):
    m = torch.from_numpy(disc(64, 64, 32, 32, 10))[None]
    assert int((rp.grow(m, 5) > 0).sum()) > int(m.sum()) > int((rp.grow(m, -4) > 0).sum()) > 0
    d = rp.distance(m, 20)
    assert float(d[0, 32, 32]) == 0 and 5 <= float(d[0, 32, 48]) <= 7 and float(d.max()) <= 20
    x = rp.blur(torch.ones(1, 20, 20), 2.0)
    assert torch.allclose(x, torch.ones_like(x), atol=1e-5)


def test_hidden_things_are_gone_and_pick_and_background_untouched(rp):
    h, w = 90, 160
    img = torch.full((2, h, w, 3), 0.5)
    pick = torch.from_numpy(np.stack([disc(h, w, 50, 45, 20)] * 2))
    hide = torch.from_numpy(np.stack([disc(h, w, 110, 45, 20)] * 2))
    img[pick] = torch.tensor([1.0, 0.0, 0.0])
    img[hide] = torch.tensor([0.0, 0.0, 1.0])
    out = rp.build_view(img, pick, hide, 4)
    assert torch.allclose(out[pick], img[pick]) and torch.allclose(out[:, :, :20], img[:, :, :20])
    assert float((out[hide] - 0.5).abs().max()) < 0.06                 # filled with the background around it
    assert torch.equal(rp.build_view(img, pick, torch.zeros_like(hide), 4), img)


def test_a_stray_hand_goes_back_but_a_real_arm_in_front_stays(rp):
    h, w = 120, 200
    me = disc(h, w, 60, 60, 45)
    hand = disc(h, w, 60, 60, 10)
    other = disc(h, w, 175, 60, 22)
    arm = np.zeros((h, w), bool)
    arm[70:80, 100:170] = True                                          # reaches over me from the other one's body
    pick, rival = rp.give_back_strays((me & ~disc(h, w, 60, 60, 13) & ~arm)[None].copy(), (other | hand | arm)[None].copy())
    assert pick[0][hand].all() and not rival[0][hand].any()            # even with an unlabelled gap around it
    assert rival[0][arm].all() and not pick[0][arm].any()
    near = np.zeros((h, w), bool)
    near[50:70, 60:80] = True                                          # a detached hand, but close to its own body
    body = np.zeros((h, w), bool)
    body[40:80, 100:140] = True
    pick, rival = rp.give_back_strays((disc(h, w, 60, 60, 36) & ~near)[None].copy(), (near | body)[None].copy())
    assert rival[0][near].all()


def test_a_hand_claimed_by_both_goes_to_the_one_it_does_not_lie_on(rp):
    h, w = 120, 200
    me, hand = disc(h, w, 60, 60, 45), disc(h, w, 70, 60, 10)
    other = disc(h, w, 160, 60, 30)
    other[55:65, 78:140] = True                                        # the arm to the hand on my shoulder
    p, q = rp.settle_overlaps(me[None].copy(), (other | hand)[None].copy())
    assert q[0][hand].all() and not p[0][hand].any() and not (p & q).any()
    p, q = rp.settle_overlaps((other | hand)[None].copy(), me[None].copy())     # the same shot, the other one picked
    assert p[0][hand].all() and not q[0][hand].any()


def test_specks_go_small_real_parts_stay(rp):
    m = disc(400, 600, 200, 200, 100) | disc(400, 600, 500, 100, 12) | disc(400, 600, 450, 350, 2)
    out = rp.drop_specks(torch.from_numpy(m[None]))[0].numpy()
    assert not out[340:360, 440:460].any() and out[disc(400, 600, 500, 100, 12)].all() and out[disc(400, 600, 200, 200, 100)].all()


def test_people_are_settled_one_by_one(rp):
    h = w = 1008
    me, hand = disc(h, w, 360, 500, 240), disc(h, w, 420, 500, 60)
    friend = disc(h, w, 850, 500, 140)
    friend[470:530, 470:760] = True
    beside = disc(h, w, 60, 500, 70)                                   # a small person standing right next to me
    tr = torch.from_numpy(np.stack([me, friend | hand, beside])[None])
    p, q = (x[0].numpy() for x in rp.settle_people(tr, [0], [1, 2]))
    assert not (p & q).any() and q[hand].mean() > 0.96                 # her hand on my shoulder is hers
    assert not p[beside & ~me].any() and q[beside & ~me].all()         # and nobody else is taken for a piece of me
    assert p[me & ~hand & ~friend].mean() > 0.99
    alone = rp.settle_people(tr[:, :1], [0], [])
    assert torch.equal(alone[0], tr[:, 0]) and not alone[1].any()


def test_an_unsure_hand_goes_to_the_owner_of_its_dots(rp):
    h, w = 200, 300
    me, hand = disc(h, w, 100, 100, 80), disc(h, w, 110, 100, 25)
    y, x = np.mgrid[:h, :w]
    dots = hand & (x % 4 == 0) & (y % 3 == 0)
    p, r = rp.settle_overlaps((me & ~dots)[None].copy(), hand[None].copy())     # the dots are only theirs
    assert r[0][hand].mean() > 0.98 and p[0][hand].mean() < 0.02
    p, r = rp.settle_overlaps(me[None].copy(), (hand & ~dots)[None].copy())     # the dots are only mine
    assert p[0][hand].mean() > 0.98 and not (p & r).any()


def test_a_hand_from_outside_the_picture_is_no_stray(rp):
    h, w = 200, 200
    me, friend = disc(h, w, 150, 100, 90), disc(h, w, 0, 100, 50)
    hand = np.zeros((h, w), bool)
    hand[185:200, 130:160] = True
    p, r = rp.give_back_strays((me & ~hand)[None].copy(), (friend | hand)[None].copy())
    assert r[0][hand].all() and not p[0][hand].any()


def test_lips_belong_to_the_face_but_gaps_in_hair_stay(rp):
    h, w = 200, 200
    face, lips, big = disc(h, w, 100, 100, 70), disc(h, w, 130, 100, 10), disc(h, w, 80, 100, 30)
    m = torch.from_numpy(np.stack([face & ~lips, face & ~big, face]))
    out = rp.close_holes(m).numpy()
    assert (out[0] == face).all()                         # small and closed in: filled
    assert (out[1] == (face & ~big)).all()                # a big opening is real
    assert (out[2] == face).all()
    gaps = rp.RotoPick._has_gaps
    assert gaps(["hair"]) and gaps(["curly hair"]) and gaps(["tattoos"]) and gaps(["earring"])
    assert not gaps(["face"]) and not gaps(["tank top"]) and not gaps(["hat"]) and not gaps(["jacket"])


def test_a_dark_head_before_dark_trees_is_solid_but_gaps_between_curls_stay(rp):
    h, w = 200, 200
    head = torch.from_numpy(disc(h, w, 100, 100, 60))[None]
    alpha = head.float()
    core = torch.from_numpy(disc(h, w, 100, 100, 45))[0:h]
    # LTX half sees the dark hair in front of dark trees
    dark = torch.full((1, h, w, 3), 0.10)
    dark[head] = torch.tensor([0.07, 0.06, 0.08])
    out = rp.keep_solid(alpha * 0.55, head, dark)
    assert float(out[0][core].min()) > 0.95
    assert float(out[0][~head[0]].max()) == 0                        # nothing is added outside
    # brown curls in front of a cream wall, with a gap SAM did not see
    wall = torch.tensor([0.95, 0.85, 0.65])
    curls = wall.expand(1, h, w, 3).clone()
    curls[head] = torch.tensor([0.30, 0.18, 0.10])
    gap = torch.from_numpy(disc(h, w, 100, 100, 5))
    curls[0][gap] = wall
    a = alpha.clone()
    a[0][gap] = 0.5
    out = rp.keep_solid(a, head, curls)
    assert float(out[0][gap].max()) < 0.6
    # what LTX sees as clear (between arm and body) stays clear
    a[0][gap] = 0.05
    assert float(rp.keep_solid(a, head, dark)[0][gap].max()) < 0.1


def test_crumbs_go_to_the_side_they_lie_in(rp):
    h = w = 400
    me, friend = disc(h, w, 130, 200, 90), disc(h, w, 310, 200, 60)
    crumb, dot, far = disc(h, w, 130, 200, 3), disc(h, w, 310, 200, 3), disc(h, w, 20, 20, 3)
    p, q = (torch.from_numpy(x[None].copy()) for x in ((me & ~crumb) | dot | far, (friend & ~dot) | crumb))
    a, b = (x[0].numpy() for x in rp.swap_specks(p, q))
    assert a[crumb].all() and not b[crumb].any() and b[dot].all() and not a[dot].any()
    assert a[far].all() and (a | b).sum() == (p | q).sum() and not (a & b).any()
    assert p[0].numpy()[dot].all()                                     # the input is left alone


def test_tracks_are_paired_with_finds_and_single_frame_mistakes_vanish(rp):
    a, b, c = (torch.from_numpy(disc(60, 120, x, 30, 14)) for x in (20, 60, 100))
    shifted = torch.from_numpy(disc(60, 120, 63, 31, 14))
    assert rp.match(torch.stack([a, b]), torch.stack([c, shifted, a])) == {0: 2, 1: 1}
    assert rp.match(torch.stack([a]), torch.zeros((0, 60, 120), dtype=torch.bool)) == {}
    clip = torch.stack([a, a, b, a, a])
    assert all(torch.equal(f, a) for f in rp.steady(clip))


def test_a_fast_hand_is_not_voted_away_but_mistakes_are(rp):
    h, w = 270, 480
    hair, hand = torch.from_numpy(disc(h, w, 240, 135, 110)), torch.from_numpy(disc(h, w, 240, 135, 45))
    clip = torch.stack([hair, hair & ~hand, hair])                     # a hole on one frame only
    rows = (0.25 + 0.15 * torch.sin(torch.arange(h + 9) * 1.3))[:, None, None].expand(h + 9, w, 3)
    camera = torch.stack([rows[k * 2:k * 2 + h] for k in range(3)])    # strands, and the camera moves 2 px per frame
    assert torch.equal(rp.steady(clip, camera)[1], hair)               # nothing is there: a mistake, repaired
    skin = camera.clone()
    skin[1][hand] = torch.tensor([0.85, 0.65, 0.5])
    a = rp.steady(clip, skin)[1]
    assert not a[torch.from_numpy(disc(h, w, 240, 135, 38))].any()     # a hand is there: it stays out


def test_a_head_above_an_arm_is_no_stray(rp):
    h, w = 200, 200
    arm = np.zeros((h, w), bool)
    arm[90:120, 10:190] = True                                         # my arm around her: her head above, body below
    head, body = disc(h, w, 100, 45, 40), np.zeros((h, w), bool)
    body[150:200, 40:160] = True
    p, r = rp.give_back_strays(arm[None].copy(), (head | body)[None].copy())
    assert r[0][head & ~arm].all() and not p[0][head & ~arm].any()


def test_gaps_between_curls_are_opened_and_clean_edges_stay(rp):
    h, w = 200, 300
    wall, hair = torch.tensor([0.93, 0.85, 0.7]), torch.tensor([0.25, 0.13, 0.08])
    true = torch.zeros(h, w)
    true[:, :120] = 1
    for y in range(4, h, 12):
        true[y:y + 4, 120:170] = 1                                     # strands with the wall between them
    rgb = (true[..., None] * hair + (1 - true[..., None]) * wall)[None]
    ltx = true.clone()
    ltx[:, 120:170] = torch.where(true[:, 120:170] > 0, 1.0, 0.8)      # LTX calls the gaps nearly solid
    a = rp.open_gaps(rgb, ltx[None])[0]
    gap = (true == 0) & (ltx > 0)
    assert a[gap].mean() < 0.1 and a[true > 0].min() > 0.95 and bool((a <= ltx + 1e-6).all())
    # a dark jacket with a white shirt at its edge, before a white wall, cut cleanly: nothing may be cut open
    ltx = torch.zeros(h, w)
    ltx[:, :150] = 1
    ltx[:, 150] = 0.5
    rgb = wall.expand(h, w, 3).clone()
    rgb[:, :140] = hair
    assert torch.allclose(rp.open_gaps(rgb[None], ltx[None])[0], ltx, atol=0.02)


def test_kind_is_guessed(rp):
    person = torch.from_numpy(disc(100, 100, 50, 50, 40))
    hair, other = torch.from_numpy(disc(100, 100, 50, 25, 14)), torch.from_numpy(disc(100, 100, 5, 5, 5))
    g = rp.RotoPick._guess_kind
    assert g(["hair"], hair, [person]) == rp.PART and g(["person"], person, [person]) == rp.WHOLE
    assert g(["ball"], other, [person]) == rp.WHOLE and g(["sky"], other, [person]) == rp.SURFACE


def soft_disc(h, w, cx, cy, r, s=3.0):
    y, x = np.mgrid[0:h, 0:w]
    return np.clip((r + s - np.hypot(x - cx, y - cy)) / (2 * s), 0, 1).astype(np.float32)


def test_finish_keeps_only_the_pick_and_removes_the_halo(rp):
    h, w = 100, 180
    a, b = soft_disc(h, w, 55, 50, 25), soft_disc(h, w, 125, 50, 25)
    red, blue, white = np.float32([.8, .1, .1]), np.float32([.1, .1, .8]), np.float32([1, 1, 1])
    img = white * (1 - a - b)[..., None] + red * a[..., None] + blue * b[..., None]
    matte = np.repeat((a + b)[None, ..., None], 3, -1)
    pick = {"pick": torch.from_numpy(a > .5)[None], "hide": torch.from_numpy(b > .5)[None], "kind": rp.WHOLE, "px": 1.0}
    img, matte = torch.from_numpy(img)[None].float(), torch.from_numpy(matte)
    rgba, alpha = rp.RotoFinish().finish(img, matte, True, 1.0, 0.0, pick)
    al = alpha[0].numpy()
    assert rgba.shape == (1, h, w, 4) and al[b > .1].max() < 0.02      # the other one is gone
    assert np.abs(al - a)[a > .02].mean() < 0.06                       # mine keeps LTX's soft edge
    edge = (al > .2) & (al < .9)
    clean, raw = rgba[0, ..., :3].numpy()[edge], img[0].numpy()[edge]
    assert np.abs(clean - red).max() < 0.25 and np.abs(clean - red).mean() < 0.4 * np.abs(raw - red).mean()
    same = rp.RotoFinish().finish(img, matte, False, 1.0, 0.0)[0]      # no pick, no cleaning: as before
    assert torch.allclose(same[..., :3], img) and np.allclose(same[0, ..., 3].numpy(), a + b, atol=1e-5)
    with pytest.raises(ValueError):
        rp.RotoFinish().finish(img, matte[:, :50], True, 1.0, 0.0)


def test_sky_is_cut_around_the_person_by_ltx(rp):
    h, w = 100, 160
    person = soft_disc(h, w, 80, 70, 28)
    sky = np.zeros((h, w), bool)
    sky[:60] = True
    img = np.where(sky[..., None], np.float32([.5, .7, 1]), np.float32([.3, .25, .2])) * (1 - person[..., None]) + .1 * person[..., None]
    pick = {"pick": torch.from_numpy(sky & (person < .3))[None], "hide": torch.zeros(1, h, w, dtype=torch.bool), "kind": rp.SURFACE, "px": 1.0}
    al = rp.RotoFinish().finish(torch.from_numpy(img)[None].float(), torch.from_numpy(np.repeat(person[None, ..., None], 3, -1)), False, 1.0, 0.0, pick)[1][0].numpy()
    assert al[5:30, 5:155].min() > 0.95 and al[85:, :30].max() < 0.05 and al[70, 80] < 0.02
    assert al[72:, :].max() < 0.1                                      # it does not creep down around the person


def test_switched_off_changes_nothing(rp):
    img = torch.rand(3, 20, 30, 3)
    out = rp.RotoPick().pick(img, None, None, False, "person", "", 0, "auto", 0.4, 8)
    assert out["result"][0] is img and out["ui"]["rotopick"][0] == {"off": True}


def test_wall_between_curls_is_cut_only_when_the_pick_is_hair(rp):
    rgb = torch.zeros(1, 160, 160, 3) + torch.tensor([.88, .74, .62])                    # cream wall
    rgb[:, 20:140, 40:120] = torch.tensor([.25, .15, .10])                               # dark hair
    alpha = torch.zeros(1, 160, 160)
    alpha[:, 20:140, 40:120] = 1.0
    rgb[:, 60:66, 60:66] = torch.tensor([.88, .74, .62])                                 # the wall seen through the hair
    rgb[:, 90:96, 60:66] = torch.tensor([.55, .38, .28])                                 # a shiny strand
    hair, person = rp.open_gaps(rgb, alpha, loose=True), rp.open_gaps(rgb, alpha)
    assert hair[0, 62, 62] < 0.1 and person[0, 62, 62] == 1                              # a white button stays on a person
    assert hair[0, 92, 62] > 0.95 and hair[0, 120, 80] == 1


def fake_world(rp, monkeypatch, n=24):
    """a clip with A on every frame and B from frame 10 on. "Tracking" gives back whoever the mask lies on."""
    a, b = torch.zeros(n, 96, 96, dtype=torch.bool), torch.zeros(n, 96, 96, dtype=torch.bool)
    a[:, 20:80, 10:35] = True
    b[10:, 20:80, 60:85] = True
    calls = []

    def track(model, images, masks, at):
        calls.append(at)
        return torch.stack([a if float((m & a[at]).sum()) > float((m & b[at]).sum()) else b for m in masks], 1).clone()

    def look(images):            # which frames of the clip are these? frame k is painted k / 100
        return [round(float(f[0, 0, 0]) * 100) for f in images]

    def search(model, conds, images, confidence, fine=(), size=288, order=None):
        for k in look(images if order is None else images[order]):
            ms = torch.stack([m[k] for m in (a, b) if bool(m[k].any())])
            yield {t: (lambda ids, ms=ms: ms[ids].any(0), ms, torch.full((len(ms),), 0.9)) for t in conds}
    monkeypatch.setattr(rp, "track", track)
    monkeypatch.setattr(rp, "search_clip", search)
    monkeypatch.setattr(rp, "_cond", lambda *x: None)
    monkeypatch.setattr(rp, "find_objects", lambda model, clip, f, t, c, **k: [m[look(f)[0]] for m in (a, b) if bool(m[look(f)[0]].any())])
    monkeypatch.setattr(rp.RotoPick, "_preview", staticmethod(lambda images, items, chosen, at, where=None: {
        "names": [t for t, _, _ in items], "chosen": [i + 1 for i in chosen], "ats": [x for _, _, x in items]}))
    rp._SEEN.clear()
    return (torch.arange(n).float() / 100)[:, None, None, None].expand(n, 96, 96, 3).clone(), a, b, calls


def test_who_comes_in_later_gets_a_number_and_is_followed_both_ways(rp, monkeypatch):
    img, a, b, calls = fake_world(rp, monkeypatch)
    node = rp.RotoPick()
    ui = node.pick(img, None, None, True, "person", "", 0, "auto", 0.4, 8, only_find=True)["ui"]["rotopick"][0]
    assert ui["names"] == ["person", "person"] and ui["ats"][0] == 0 and ui["ats"][1] >= 10
    done = len(calls)
    out = node.pick(img, None, None, True, "person", "2", 0, "auto", 0.4, 8)["result"]
    assert len(calls) == done                                         # Run uses what Find has seen
    pick, hide = out[1]["pick"], out[1]["hide"]
    assert not bool(pick[:9].any()) and float((pick[12:] & b[12:]).sum()) > 0.95 * float(b[12:].sum())
    assert not bool((pick & a).any()) and bool(hide[0].any())
    out = node.pick(img, None, None, True, "person", "1", 0, "auto", 0.4, 8)["result"][1]          # only the first one
    assert not bool((out["pick"] & b).any()) and float((out["hide"][12:] & b[12:]).sum()) > 0.9 * float(b[12:].sum())


def test_with_everybody_picked_nobody_who_comes_later_is_left_out(rp, monkeypatch):
    img, a, b, calls = fake_world(rp, monkeypatch)
    pick = rp.RotoPick().pick(img, None, None, True, "person", "", 0, "auto", 0.4, 8)["result"][1]["pick"]
    assert float((pick[12:] & b[12:]).sum()) > 0.95 * float(b[12:].sum()) and float((pick & a).sum()) > 0.95 * float(a.sum())


def test_searching_for_a_man_hides_who_comes_in_later_but_not_a_rim_of_the_man(rp, monkeypatch):
    img, a, b, _ = fake_world(rp, monkeypatch)
    wide = rp.grow(a, 2) > 0                                            # as a "person" he is found a little bigger
    which = lambda t: {"man": [a], "person": [wide, b], "horse": []}[t]

    def search(model, conds, images, confidence, fine=(), size=288, order=None):
        for f in images if order is None else images[order]:
            k, out = round(float(f[0, 0, 0]) * 100), {}
            for t in conds:
                ms = [m[k] for m in which(t) if bool(m[k].any())]
                ms = torch.stack(ms) if ms else torch.zeros((0, 96, 96), dtype=torch.bool)
                out[t] = (lambda ids, ms=ms: ms[ids].any(0), ms, torch.full((len(ms),), 0.9))
            yield out
    monkeypatch.setattr(rp, "search_clip", search)
    monkeypatch.setattr(rp, "find_objects", lambda model, clip, f, t, c, **k: [
        m[round(float(f[0, 0, 0, 0]) * 100)] for m in which(t) if bool(m[round(float(f[0, 0, 0, 0]) * 100)].any())])
    for at in (0, 15):                                                   # B is not there yet / is there on the pick frame
        out = rp.RotoPick().pick(img, None, None, True, "man", "", at, "auto", 0.4, 8, also_hide="horse")["result"][1]
        assert float((out["pick"] & a).sum()) > 0.95 * float(a.sum()) and not bool((out["pick"] & b).any())
        assert float((out["hide"][12:] & b[12:]).sum()) > 0.95 * float(b[12:].sum())
        assert not bool((out["hide"] & wide).any())


def test_a_cut_is_noticed_and_a_fast_pan_is_not(rp):
    a, b = torch.rand(1, 64, 64, 3).expand(6, -1, -1, -1), torch.rand(1, 64, 64, 3).expand(5, -1, -1, -1)
    assert rp.find_cuts(torch.cat([a, b])) == [6] and rp.find_cuts(a) == [] and rp.find_cuts(a[:1]) == []
    ramp = torch.linspace(0, 1, 512)[None, :, None].expand(64, -1, 3)
    wave = (ramp * 40).sin() * 0.5 + 0.5
    pan = torch.stack([wave[:, s:s + 128] for s in [0, 0, 0, 5, 20, 45, 70, 90, 100, 104, 104]])
    assert rp.find_cuts(pan) == []


def test_somebody_clicked_in_the_middle_is_followed_to_the_start_and_the_end(rp, monkeypatch):
    """scrub to a frame in the middle, click, Run: nothing was searched before"""
    img, a, b, calls = fake_world(rp, monkeypatch)
    node = rp.RotoPick()
    run = lambda clicks, keep="", **k: node.pick(img, None, None, True, "person", keep, 0, "auto", 0.4, 8, clicks=clicks, **k)
    got = run("[[0.75,0.5,1,15,1,0]]")                                  # B, who comes in on frame 10
    pick, ui = got["result"][1]["pick"], got["ui"]["rotopick"][0]
    assert ui["chosen"] == [2] and ui["clicks"] == [] and ui["names"] == ["person", "person"]       # the number B has anyway
    assert calls == [15] and ui["ats"] == [15, 15]                      # one go, from the clicked frame
    assert float((pick[12:] & b[12:]).sum()) > 0.95 * float(b[12:].sum()) and not bool((pick & a).any())
    pick = run("[[0.2,0.5,1,15,1,0]]")["result"][1]["pick"]             # A: there from the first to the last frame
    assert all(float((pick[k] & a[k]).sum()) > 0.9 * float(a[k].sum()) for k in range(len(a))) and not bool((pick & b).any())
    # nobody was found there: what lies under the click is an object of its own, next to the ones kept
    c = torch.zeros(96, 96, dtype=torch.bool)
    c[85:95, 40:55] = True
    monkeypatch.setattr(rp, "segment_points", lambda model, f, pos, neg: c)
    ui = run("[[0.5,0.93,1,15,2,1]]", "1", only_find=True)["ui"]["rotopick"][0]
    assert calls.count(15) >= 1 and ui["names"][-1] is None and ui["chosen"] == [1, 3] and ui["clicks"] == [[0.5, 0.93, 1, 15]]


def test_every_frame_can_be_scrubbed(rp, monkeypatch, tmp_path):
    monkeypatch.setattr(rp.folder_paths, "get_temp_directory", lambda: str(tmp_path), raising=False)
    rp._FRAMES.clear()
    img = torch.rand(9, 32, 48, 3)
    d = rp.RotoPickFrames().frames(img)["ui"]["rotopick"][0]
    assert [v["at"] for v in d["views"]] == list(range(9)) and d["total"] == 9 and d["size"] == [48, 32]
    assert all((tmp_path / v["frame"]["filename"]).is_file() for v in d["views"])
    padded = torch.cat([img, img[-1:].expand(6, -1, -1, -1)])                    # what the workflow adds for LTX is not shown
    assert rp.RotoPickFrames().frames(padded)["ui"]["rotopick"][0]["total"] == 9
    rp._FRAMES.clear()
    d = rp.RotoPickFrames().frames(img)["ui"]["rotopick"][0]
    m = torch.zeros(32, 48, dtype=torch.bool)
    m[4:20, 4:20] = True
    cast = rp.Cast()
    cast.add("person", 5, m, torch.stack([m & (k >= 3) for k in range(9)]))
    e = rp.RotoPick._preview(img, [("person", m, 5)], [0], 0, [(cast, 0)])
    assert [v["frame"] for v in e["views"]] == [v["frame"] for v in d["views"]]          # the pictures are written once
    assert [v["ids"] is not None for v in e["views"]] == [k >= 3 for k in range(9)] and e["first"] == [3]


def test_a_click_belongs_to_its_frame(rp):
    c = rp.RotoPick._clicked
    assert c("[[0.1,0.2,1],[0.3,0.4,0],[0.5,0.6,1,40,1,1]]", 7) == [([(0.1, 0.2)], [(0.3, 0.4)], 7, 0, False), ([(0.5, 0.6)], [], 40, 1, True)]
    assert c("") == [] and c("nonsense") == []


def test_the_same_person_coming_back_keeps_the_number(rp):
    c = rp.Cast()
    first, again = torch.zeros(6, 16, 20, dtype=torch.bool), torch.zeros(6, 16, 20, dtype=torch.bool)
    first[:2, 3:9, 3:9] = True
    again[4:, 5:11, 5:11] = True
    c.add("person", 0, None, first)
    c.join(0, again)
    assert torch.equal(c.one(0), first | again) and c.seen(0).tolist() == [True, True, False, False, True, True]


def test_a_run_stops_until_go(rp, monkeypatch):
    img, a, b, calls = fake_world(rp, monkeypatch)
    monkeypatch.setattr(rp, "_blocker", lambda: lambda msg: ("stop", msg))
    node = rp.RotoPick()
    run = lambda keep="", **k: node.pick(img, None, None, True, "person", keep, 0, "auto", 0.4, 8, **k)
    out = run(wait_for_go=True)
    ui = out["ui"]["rotopick"][0]
    assert ui["waiting"] is True and ui["names"] == ["person", "person"]        # everybody is shown, also who comes in later
    assert out["result"] == (("stop", None),) * 3                               # and nothing after this node runs
    out = run("2", wait_for_go=True, go=True)
    pick = out["result"][1]["pick"]
    assert "waiting" not in out["ui"]["rotopick"][0] and not bool((pick & a).any()) and bool((pick & b).any())
    assert isinstance(run(wait_for_go=False)["result"][1], dict) and isinstance(run()["result"][1], dict)      # as before
    assert "waiting" not in run(wait_for_go=True, only_find=True)["ui"]["rotopick"][0]
    assert not rp.waits(False, wait_for_go=True)                                # automatic roto never waits


def test_a_pick_is_not_used_on_another_video(rp, monkeypatch):
    img, a, b, calls = fake_world(rp, monkeypatch)
    monkeypatch.setattr(rp, "_blocker", lambda: lambda msg: ("stop", msg))
    node, this = rp.RotoPick(), rp._clip_key(img)[0]
    run = lambda **k: node.pick(img, None, None, True, "person", "2", 0, "auto", 0.4, 8, **k)
    assert isinstance(run(wait_for_go=True, go=True, clip=this)["result"][1], dict)            # picked on this one
    out = run(wait_for_go=True, go=True, clip="another")                                        # Go, but the next video came in
    ui = out["ui"]["rotopick"][0]
    assert out["result"] == (("stop", None),) * 3 and ui["waiting"] is True and ui["other"] is True
    assert ui["chosen"] == [1, 2]                                                               # and nothing of the old pick is left
    old = "[[0.2,0.6,1,0],[0.1,0.6,1,0]]"                                                       # clicks saved by an older version
    ui = run(wait_for_go=True, clicks=old, clip="")["ui"]["rotopick"][0]
    assert ui["other"] is True and ui["names"] == ["person", "person"]
    assert isinstance(run(wait_for_go=False, clip="another")["result"][1], dict)                # a batch: the same pick for every video


def test_a_bag_in_the_hands_is_rotoed_only_when_picked(rp):
    h, w = 200, 300
    person, bag = np.zeros((h, w), bool), np.zeros((h, w), bool)
    person[20:200, 40:110] = True
    bag[90:160, 110:260] = True                                                 # reaches far past the pick
    strand = np.zeros((h, w), bool)
    strand[30:34, 110:140] = True                                               # hair SAM has missed
    rgb = np.full((h, w, 3), .1, np.float32)
    rgb[person | strand], rgb[bag] = (.8, .6, .5), (.5, .4, .6)
    matte = torch.from_numpy(np.repeat((person | bag | strand)[None, ..., None], 3, -1).astype(np.float32))
    pack = lambda m: {"pick": torch.from_numpy(m)[None], "hide": torch.zeros(1, h, w, dtype=torch.bool), "kind": rp.WHOLE, "px": 1.0}
    run = lambda m, **k: rp.RotoFinish().finish(torch.from_numpy(rgb)[None], matte, False, 1.0, 0.0, pack(m), **k)[1][0].numpy()
    al = run(person)
    assert al[92:158, 114:258].max() < 0.02 and al[person][...].mean() > 0.98 and al[31:33, 112:138].min() > 0.9
    assert run(person | bag)[bag].mean() > 0.98                                 # clicked: all of it, no bite
    assert run(person, only_picked=False)[100:150, 115:150].min() > 0.9         # switched off: as before


def test_go_rotos_everything_the_preview_showed(rp, monkeypatch):
    img, a, b, calls = fake_world(rp, monkeypatch)
    monkeypatch.setattr(rp, "_blocker", lambda: lambda msg: ("stop", msg))
    node = rp.RotoPick()
    run = lambda **k: node.pick(img, None, None, True, "person", "", 0, "auto", 0.4, 8, wait_for_go=True, **k)
    shown = run()["ui"]["rotopick"][0]
    done = len(calls)
    out = run(go=True)
    assert out["ui"]["rotopick"][0]["names"] == shown["names"] == ["person", "person"]          # the second comes in later
    assert out["result"][1]["pick"][12:].any() and float((out["result"][1]["pick"] & b).sum()) > 0.95 * float(b.sum())
    assert len(calls) == done                                                                   # known from the preview
