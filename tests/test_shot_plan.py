"""which shot comes next: the marks, the saved picks, and GO"""
import importlib
import os
import sys
import threading

import pytest


@pytest.fixture
def sp(nodes_mod):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return importlib.import_module("shot_plan")


@pytest.fixture
def shots(tmp_path):
    out = []
    for i in range(5):
        p = tmp_path / ("shot%d.mp4" % i)
        p.write_bytes(b"v%d" % i)
        out.append({"i": i, "path": str(p), "name": "shot%d" % i, "label": "ep", "tries": 0})
    return out


@pytest.fixture
def plan(sp, tmp_path):
    return sp.Plan(str(tmp_path / "user"), send=lambda s: None, remaining=lambda: 1, watch=False)


def pressing(plan, *phases):
    """a person who presses GO at every stop, in this order"""
    seen = []

    def check():
        if plan.phase in ("mark", "ready") and plan.pressed is None and len(seen) < len(phases):
            assert plan.phase == phases[len(seen)]
            seen.append(plan.phase)
            plan.go(plan.phase)
        elif plan.pressed is None and len(seen) >= len(phases):
            raise AssertionError("stopped at %s without need" % plan.phase)
    check.seen = seen
    return check


def pick(sp, plan, saved=True):
    key = plan.shot["key"]
    if saved:
        os.makedirs(os.path.dirname(plan.file_of(key)), exist_ok=True)
        open(plan.file_of(key), "wb").close()
    plan.closed(saved)


def test_your_picks_first_then_automatic_and_go_only_where_needed(sp, plan, shots):
    plan.mark([sp.key_of(shots[k]["path"]) for k in (1, 3)], True)
    check, todo, order = pressing(plan, "mark", "ready"), list(shots), []
    t, how = plan.next_shot(todo, check)
    assert (t["name"], how, plan.shot["at"], plan.shot["of"]) == ("shot1", "edit", 1, 2)
    pick(sp, plan)
    t, how = plan.next_shot(todo, check)
    assert (t["name"], how, plan.shot["at"], plan.shot["of"]) == ("shot3", "edit", 2, 2) and check.seen == ["mark"]
    pick(sp, plan)
    assert plan.claim(None) == 2 and plan.claim(None) == 0           # two jobs were used up for showing, asked for once
    while todo:
        t, how = plan.next_shot(todo, check)
        order.append((t["name"], how))
        todo = [x for x in todo if x["i"] != t["i"]]
    assert order == [("shot1", "saved"), ("shot3", "saved"), ("shot0", "auto"), ("shot2", "auto"), ("shot4", "auto")]
    assert check.seen == ["mark", "ready"]


def test_without_manual_shots_one_go_is_enough(plan, shots):
    check = pressing(plan, "mark")
    assert [plan.next_shot(shots[k:], check)[1] for k in range(5)] == ["auto"] * 5


def test_a_shot_made_automatic_while_picking_is_not_asked_again(sp, plan, shots):
    plan.mark([sp.key_of(shots[0]["path"])], True)
    check = pressing(plan, "mark")                                   # nothing was saved: no second GO
    plan.next_shot(shots, check)
    pick(sp, plan, saved=False)
    assert plan.next_shot(shots, check)[1] == "auto"


def test_pick_again_at_the_last_stop(sp, plan, shots):
    key = sp.key_of(shots[2]["path"])
    plan.mark([key], True)
    plan.next_shot(shots, pressing(plan, "mark"))
    pick(sp, plan)
    state = {"n": 0}

    def check():
        if plan.phase == "ready" and plan.pressed is None:
            state["n"] += 1
            if state["n"] == 1:
                plan.again(key)
            plan.go("ready")
    t, how = plan.next_shot(shots, check)
    assert (t["name"], how) == ("shot2", "edit")
    pick(sp, plan)
    assert plan.next_shot(shots, check)[1] == "saved"


def test_marked_during_the_roto_comes_last_and_does_not_stop_it(sp, plan, shots):
    check = pressing(plan, "mark", "ready")
    todo = list(shots)
    todo.remove(plan.next_shot(todo, check)[0] and shots[0])
    plan.mark([sp.key_of(shots[1]["path"])], True)
    names = []
    for _ in range(3):
        t, how = plan.next_shot(todo, check)
        names.append((t["name"], how))
        todo = [x for x in todo if x["i"] != t["i"]]
    assert names == [("shot2", "auto"), ("shot3", "auto"), ("shot4", "auto")]
    assert plan.next_shot(todo, check)[1] == "edit"


def test_a_failed_video_is_tried_again_after_all_others(plan, shots):
    shots[0]["tries"] = 1
    check = pressing(plan, "mark")
    assert plan.next_shot(shots, check)[0]["name"] == "shot1"
    assert plan.next_shot(shots[:1], check)[0]["name"] == "shot0"


def test_a_shot_that_cannot_be_opened_does_not_use_up_the_queue(sp, plan, shots):
    plan.mark([sp.key_of(shots[0]["path"])], True)
    check = pressing(plan, "mark")
    got = [plan.next_shot(shots, check) for _ in range(3)]           # the job fails before the picker opens
    assert [(t["name"], how) for t, how in got] == [("shot0", "edit"), ("shot0", "edit"), ("shot1", "auto")]


def test_marks_and_picks_survive_a_restart_but_not_a_changed_video(sp, plan, shots, tmp_path):
    key = sp.key_of(shots[0]["path"])
    plan.mark([key], True)
    plan.next_shot(shots, pressing(plan, "mark"))
    pick(sp, plan)
    new = sp.Plan(plan.folder, send=lambda s: None, remaining=lambda: 1, watch=False)
    assert new.state(True)["marks"] == [key] and new.state(True)["saved"] == [key]
    assert new.next_shot(shots, pressing(new, "mark"))[1] == "saved"  # known already: one GO, straight to the roto
    with open(shots[0]["path"], "wb") as f:
        f.write(b"another cut")
    assert not new.is_saved(key)


def test_late_or_double_go_does_nothing(sp, plan, shots):
    plan.mark([sp.key_of(shots[0]["path"])], True)
    plan.next_shot(shots, pressing(plan, "mark"))
    plan.go("mark")                                                  # pressed twice
    plan.go("pick", "another shot")
    plan.command({"do": "point", "shot": "another shot"})
    assert plan.next_command() is None and plan.pressed is None
    plan.go("pick", plan.shot["key"])
    assert plan.next_command() == {"do": "go"}


def test_go_before_the_first_job_has_come_that_far(plan, shots):
    plan.go("mark")
    assert plan.next_shot(shots, pressing(plan))[1] == "auto"


def test_stop_gets_through_while_waiting(plan, shots):
    class Stopped(Exception):
        pass

    def check():
        raise Stopped()
    with pytest.raises(Stopped):
        plan.next_shot(shots, check)


def test_an_empty_queue_starts_a_new_batch(sp, tmp_path, shots, monkeypatch):
    left, told = [1], threading.Event()
    p = sp.Plan(str(tmp_path / "u"), send=lambda s: told.set() if s["phase"] == "idle" else None, remaining=lambda: left[0])
    p.next_shot(shots, pressing(p, "mark"))
    assert p.phase == "run"
    told.clear()
    left[0] = 0
    assert told.wait(8) and p.phase == "idle" and not p.marked


def test_which_workflows_ask(sp):
    pick = lambda **k: {"1": {"class_type": "RotoPick", "inputs": k}}
    assert sp.guided(pick(manual_pick=True, wait_for_go=True)) and not sp.guided(pick(manual_pick=False, wait_for_go=True))
    assert not sp.guided(pick(manual_pick=True)) and not sp.guided(pick(wait_for_go=True, only_find=True)) and not sp.guided(None)


def test_go_is_not_forgotten_while_the_first_job_is_slow_to_arrive(sp, tmp_path, shots):
    """GO on an empty queue: ComfyUI needed more than two seconds to take the first job, and the marking was asked again"""
    jobs = [0]
    p = sp.Plan(str(tmp_path / "u"), send=lambda s: None, remaining=lambda: jobs[0])
    p.go("mark")
    import time
    time.sleep(2.6)
    assert p.marked
    jobs[0] = 1
    time.sleep(0.6)
    shot, how = p.next_shot(shots)
    assert how == "auto"
    jobs[0] = 0
    time.sleep(3)
    assert p.phase == "idle" and not p.marked


def test_a_pick_that_does_not_fit_any_more_is_asked_again_after_the_others(sp, plan, shots):
    key = sp.key_of(shots[0]["path"])
    plan.mark([key], True)
    os.makedirs(os.path.dirname(plan.file_of(key)), exist_ok=True)
    open(plan.file_of(key), "wb").close()
    plan.picks[key] = sp._sig(key)
    assert plan.next_shot(shots, pressing(plan, "mark"))[1] == "saved"
    plan.outdated(key)
    assert plan.owed == 1
    for i in range(1, 5):
        shot, how = plan.next_shot([shots[0]] + shots[i:], pressing(plan))
        assert (shot["name"], how) == ("shot%d" % i, "auto")
    assert plan.next_shot(shots[:1], pressing(plan))[1] == "edit"
