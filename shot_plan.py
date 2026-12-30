"""
ComfyUI-RotoTools - which shot comes next, and what the person still has to do.

One Run with batch count N is N jobs. The Load Video Batch node asks this plan at the start of every job:

  mark    the person marks shots in the grid as "I pick" (all others are automatic), then presses GO
  pick    every marked shot is shown once, one job each: things are added and removed live, GO saves and goes on
  ready   everything is saved; one more GO
  run     the saved shots are rotoed first, then the automatic ones. It never stops to ask again

Showing a shot uses up a job of the queue, so for each one the browser that started the batch adds one job (`owed`).
Marks and saved picks are kept in ComfyUI's user folder: they survive a restart. No torch in this file.
"""
import hashlib
import json
import os
import threading
import time
from collections import deque

import folder_paths


def _folder():
    try:
        base = folder_paths.get_user_directory()
    except AttributeError:
        base = folder_paths.get_temp_directory()
    return os.path.join(base, "rototools")


def key_of(path):
    return os.path.normcase(os.path.abspath(path))


def _sig(path):
    try:
        st = os.stat(path)
        return [st.st_size, st.st_mtime_ns]
    except OSError:
        return None


class Plan:
    def __init__(self, folder=None, send=None, remaining=None, watch=True):
        self.folder = folder or _folder()
        self.send, self.remaining, self.watch = send or _send, remaining or _remaining, watch
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.marks, self.picks, self.marks_rev = {}, {}, 1       # key -> True; key -> signature of the video it was made on
        self._watcher = None
        self.current = {}                                        # the shot of the job that is going on
        self.editor = None                                       # what the Pick node shows (see live_pick.py)
        self.reset()
        self._read()

    def reset(self):
        """a new batch starts with the marking again"""
        with self.lock:
            self.phase, self.marked, self.released, self.round = "idle", False, False, []
            self.early = False               # GO was pressed before the first job was in the queue
            self.pressed, self.commands, self.tries, self.bad = None, deque(), {}, set()
            self.shot, self.work, self.owed, self.client, self.now = None, None, 0, None, None

    # ---------------------------------------------------------------- kept on disk
    def _read(self):
        try:
            with open(os.path.join(self.folder, "plan.json"), encoding="utf-8") as f:
                d = json.load(f)
            self.marks = {str(k): True for k in d.get("marks", [])}
            self.picks = {str(k): v for k, v in d.get("picks", {}).items()}
        except (OSError, ValueError, AttributeError):
            pass

    def _write(self):
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, "plan.json")
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump({"marks": sorted(self.marks), "picks": self.picks}, f, ensure_ascii=False)
        os.replace(path + ".part", path)
        self.marks_rev += 1

    def file_of(self, key):
        return os.path.join(self.folder, "picks", hashlib.sha1(key.encode("utf-8")).hexdigest() + ".npz")

    def is_saved(self, key):
        """a pick counts only for the very file it was made on"""
        return key in self.picks and self.picks[key] == _sig(key) and os.path.isfile(self.file_of(key))

    # ---------------------------------------------------------------- what the person does
    def mark(self, keys, manual):
        with self.lock:
            for k in keys:
                if manual:
                    self.marks[k] = True
                else:
                    self.marks.pop(k, None)
            self._write()
            self.tell()

    def again(self, key):
        """throw the saved pick away: the shot is shown once more"""
        with self.lock:
            self.picks.pop(key, None)
            self.marks[key] = True
            self._write()
            self.tell()

    def go(self, phase, shot=None):
        """GO counts for what the person was looking at: a second press that arrives late does nothing"""
        with self.wake:
            if phase == "pick":
                if self.phase == "pick" and self.shot and self.shot["key"] == shot:
                    self.commands.append({"do": "go"})
            elif phase in ("mark", "ready"):
                if self.phase == phase:
                    self.pressed = phase
                elif phase == "mark" and self.phase == "idle":   # Run was pressed, but the first job is not that far yet
                    self.marked = self.early = True
                    self.start_watch()
            self.wake.notify_all()
            self.tell()

    def command(self, c):
        with self.wake:
            if self.phase == "pick" and self.shot and self.shot["key"] == c.get("shot"):
                self.commands.append(c)
                self.wake.notify_all()

    def next_command(self, wait=0.0):
        with self.wake:
            if not self.commands and wait:
                self.wake.wait(wait)
            return self.commands.popleft() if self.commands else None

    def claim(self, client):
        """how many jobs this browser has to add, because showing shots used some up. Only once each"""
        with self.lock:
            if self.client and client != self.client:
                return 0
            n, self.owed = self.owed, 0
            return n

    # ---------------------------------------------------------------- the jobs
    def _gate(self, phase, check):
        with self.wake:
            if phase == "mark" and self.marked:                  # GO came in at this very moment
                return
            self.phase, self.pressed, self.shot, self.work, self.now = phase, None, None, None, None
            self.tell()
        while True:
            check()
            with self.wake:
                if self.pressed == phase:
                    self.pressed = None
                    return
                self.wake.wait(0.1)

    def next_shot(self, todo, check=lambda: None, client=None):
        """todo: [{"i", "path", "name", "label", "tries"}] in the order of the grid -> (one of them, "edit" / "saved" /
        "auto") or (None, None). Waits for GO where the person has something to do; check() raises when the job is stopped"""
        self.client = client
        self.start_watch()
        todo = [dict(t, key=key_of(t["path"])) for t in todo]
        while True:
            if not self.marked:
                self._gate("mark", check)
                self.marked = True
            with self.lock:
                left = [t for t in todo if t["key"] not in self.bad]
                ask = [t for t in left if t["key"] in self.marks and not self.is_saved(t["key"])]
                rest = [t for t in left if t not in ask]
                if ask and not (self.released and rest):         # marked during the roto: those come last
                    self.released = False
                    t = ask[0]
                    self.tries[t["key"]] = self.tries.get(t["key"], 0) + 1
                    if self.tries[t["key"]] > 2:                 # it cannot even be opened: do not use up the queue on it
                        self.bad.add(t["key"])
                        self.round = [k for k in self.round if k != t["key"]]
                        print("[RotoPlan] %s could not be opened twice: passing over it" % t["path"])
                        continue
                    names = [a["key"] for a in ask]
                    self.round = [k for k in self.round if k in names or self.is_saved(k)]
                    self.round += [k for k in names if k not in self.round]
                    self._show(t, len([k for k in self.round if k not in names]) + 1, len(self.round))
                    return t, "edit"
                gate = bool(self.round) and not self.released
            if gate:
                self._gate("ready", check)
                with self.lock:
                    if not any(t["key"] in self.marks and not self.is_saved(t["key"]) for t in left):
                        self.released, self.round = True, []
                continue
            with self.lock:
                self.released = True
                if not rest:
                    return None, None
                t = min(rest, key=lambda t: (t.get("tries", 0), t["key"] not in self.marks, t["i"]))
                how = "saved" if t["key"] in self.marks else "auto"
                self.phase, self.shot, self.work = "run", None, None
                self.now = {"key": t["key"], "name": t["name"], "how": how}
                self.tell()
                return t, how

    def _show(self, t, at, of, direct=False):
        self.commands.clear()
        self.editor = None
        self.phase, self.now, self.work = "pick", None, {"text": "Opening the shot"}
        self.shot = {"key": t["key"], "name": t["name"], "label": t.get("label", ""), "at": at, "of": of, "direct": direct}
        self.tell()

    def show_single(self, key, name):
        """a video that does not come from the batch: picked and rotoed in the same job"""
        with self.lock:
            self.start_watch()
            self._show({"key": key, "name": name}, 1, 1, True)

    def opened(self, editor):
        with self.lock:
            self.editor, self.work = editor, None
            if self.shot:
                self.tries.pop(self.shot["key"], None)
            self.tell()

    def closed(self, saved, single=False):
        """the shot has been looked at. saved: with a pick (its file is written), else it becomes automatic"""
        with self.lock:
            key = self.shot["key"]
            if not single:
                if saved:
                    self.picks[key] = _sig(key)
                    self.marks[key] = True
                else:
                    self.marks.pop(key, None)
                    self.round = [k for k in self.round if k != key]
                self._write()
                self.owed += 1
            self.editor, self.work, self.now = None, {"text": "Saved. Next ..." if saved else "Automatic. Next ..."}, None
            if single:
                name = self.shot["name"]
                self.phase, self.shot = "run", None
                self.now = {"key": key, "name": name, "how": "saved" if saved else "auto"}
            self.tell()

    def outdated(self, key):
        """the saved pick does not fit the clip any more (other start frame, length or crop): ask again, after the others"""
        with self.lock:
            self.owed += 1                       # this job rotoed nothing
            self.now = None
            self.again(key)

    def working(self, text, part=None, every=0.25):
        now = time.monotonic()
        with self.lock:
            fresh = not self.work or self.work.get("text") != text
            self.work = {"text": text, "part": part} if text else None
            if fresh or now - getattr(self, "_told", 0) > every:
                self._told = now
                self.tell()

    # ---------------------------------------------------------------- what the browser is told
    def state(self, full=False):
        with self.lock:
            d = {"phase": self.phase, "marked": self.marked, "shot": self.shot, "work": self.work, "now": self.now,
                 "owed": self.owed, "client": self.client, "marks_rev": self.marks_rev,
                 "editor": self.editor.describe() if self.editor else None}
            if full:
                d["marks"] = sorted(self.marks)
                d["saved"] = sorted(k for k in self.picks if self.is_saved(k))
                d["bad"] = sorted(self.bad)
            return d

    def tell(self):
        self.send(self.state())

    # ---------------------------------------------------------------- the batch is over when the queue is empty
    def start_watch(self):
        with self.lock:
            if not self.watch or self._watcher and self._watcher.is_alive():
                return
            self._watcher = threading.Thread(target=self._watch, daemon=True, name="rototools-plan")
            self._watcher.start()

    def _watch(self):
        since = None
        while True:
            time.sleep(0.5)
            with self.lock:
                if self.remaining():
                    since, self.early = None, False
                    continue
                since = since or time.monotonic()
                if time.monotonic() - since > (30 if self.early else 10 if self.owed else 1.5):    # those jobs are on their way
                    self.reset()
                    self.editor, self._watcher = None, None
                    self.tell()
                    return


def _send(state):
    try:
        from server import PromptServer
        PromptServer.instance.send_sync("rototools.plan", state)
    except Exception:
        pass            # not inside ComfyUI (tests)


def _remaining():
    try:
        from server import PromptServer
        return PromptServer.instance.prompt_queue.get_tasks_remaining()
    except Exception:
        return 0


def client_id():
    try:
        from server import PromptServer
        return PromptServer.instance.client_id
    except Exception:
        return None


def check_stopped():
    """raises when the person pressed ComfyUI's stop"""
    import comfy.model_management as mm
    mm.throw_exception_if_processing_interrupted()


# the shot of the job that is going on: the batch loader gives it out, Roto Pick asks what to do with it
def give(prompt, shot, how):
    plan().current = {"prompt": prompt, "shot": shot, "how": how}


def given(prompt):
    """(shot, "edit" / "saved" / "auto"), (None, None) for a video that does not come from the batch loader"""
    c = plan().current
    return (c["shot"], c["how"]) if prompt is not None and c.get("prompt") is prompt else (None, None)


_PLAN = None


def plan():
    global _PLAN
    if _PLAN is None:
        _PLAN = Plan()
    return _PLAN


def guided(prompt):
    """does this workflow have a Roto Pick that asks the person?"""
    return any(isinstance(n, dict) and n.get("class_type") == "RotoPick" and asks(**(n.get("inputs") or {}))
               for n in (prompt or {}).values())


def asks(manual_pick=True, wait_for_go=False, only_find=False, **_):
    return manual_pick is not False and wait_for_go is True and only_find is not True


def _register_routes():
    try:
        from aiohttp import web
        from server import PromptServer
        routes = PromptServer.instance.routes
    except Exception:
        return  # not inside ComfyUI (tests)
    import asyncio

    @routes.get("/rototools/plan")
    async def _state(request):
        return web.json_response(await asyncio.get_running_loop().run_in_executor(None, plan().state, True))

    @routes.post("/rototools/plan")
    async def _do(request):
        c, p = await request.json(), plan()
        do = c.get("do")
        run = lambda f, *a: asyncio.get_running_loop().run_in_executor(None, f, *a)
        if do == "mark":
            await run(p.mark, [str(k) for k in c.get("keys", [])], bool(c.get("manual")))
        elif do == "again":
            await run(p.again, str(c.get("key")))
        elif do == "go":
            await run(p.go, c.get("phase"), c.get("shot"))
        elif do == "claim":
            return web.json_response({"n": p.claim(c.get("client"))})
        elif do in ("point", "word", "undo", "clear", "toggle", "skip"):
            await run(p.command, c)
        else:
            return web.json_response({"error": "unknown: %s" % do}, status=400)
        return web.json_response({"ok": True})

    @routes.get("/rototools/plan/frame")
    async def _frame(request):
        ed = plan().editor
        try:
            return web.FileResponse(ed.frame_file(int(request.rel_url.query.get("frame", 0))), headers={"Cache-Control": "max-age=3600"})
        except (AttributeError, ValueError, IndexError):
            return web.Response(status=404)

    @routes.get("/rototools/plan/ids")
    async def _ids(request):
        """the picture of thing numbers for one frame of the shot that is open"""
        ed = plan().editor
        if ed is None:
            return web.Response(status=404)
        try:
            f = int(request.rel_url.query.get("frame", 0))
            data = await asyncio.get_running_loop().run_in_executor(None, ed.ids_png, f)
        except (ValueError, IndexError):
            return web.Response(status=404)
        return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "no-store"})


_register_routes()
