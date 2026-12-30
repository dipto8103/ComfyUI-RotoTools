# ComfyUI-RotoTools

Small, focused nodes for **roto / alpha-matte workflows** in ComfyUI (built around LTX alpha-gen, but they work with any `IMAGE` batch).

## Nodes

### Save Image Sequence (TGA, RGBA)  — `image/save`
Saves an `IMAGE` batch as numbered **TGA** frames, keeping a real **alpha channel** when the batch is RGBA (feed it from *Join Image with Alpha*).

- **One zip instead of thousands of loose files** (`save_as_zip`, on by default).
- **Zip named after the source video**: connect the *Load Video* node to `source_video` and `clip.mp4` becomes `clip.zip`. Without it, `filename_prefix` is used.
- **One folder for every zip**: type or paste `output_folder` once; every run drops its zip there.
- Never overwrites an earlier result unless you turn `overwrite` on (`_v2`, `_v3` ...). If the old zip is open in Explorer / 7-Zip, the new one is saved under a new name instead of failing.
- Zip is written to `*.zip.part` and renamed when complete, so a crash never leaves a half-written zip that looks finished.
- Lossless RLE compression option, start number, zero padding, and a transparent preview of a few frames on the node.
- Optional `zip_name` input: an exact zip name from another node (wins over `source_video`).
- Output `saved_path`: the zip that was written (connect it to Roto Review's `after_save`).
- Turn `save_as_zip` off to get loose `.tga` files.

### Spec Readout (size / frames / fps)  — `image/monitor`
Drop it at any stage of a workflow to see `W x H | frames | fps | seconds` printed on the node itself while the graph runs.
Optional padding check (width/height multiple of 32, frames = 8n+1) and an optional `compare_to` input that shows **MATCHES** / **MISMATCH** against another batch (for example the original clip).

### Load Video Batch (Folders)  — `image/video`
Built for hundreds of clips in one go. Give it **one or more folders**; every video in their sub-folders is found automatically (natural sort, so `shot2` comes before `shot10`) and **one video per run** is sent on as a `VIDEO`.

```
batch_folder  = x\ep93, x\ep94          output_folder = D:\rotos
x\ep93\shot1\shot1.mp4   ->  D:\rotos\ep93\shot1.zip
x\ep94\shot1\shot1.mp4   ->  D:\rotos\ep94\shot1.zip
y\ep93\shot1\shot1.mp4   ->  D:\rotos\ep93 (y)\shot1.zip   (another folder named ep93)
```

**Adding folders** (any mix of drives):
- **+ Add folders…** on the preview opens the normal Windows folder dialog (macOS / Linux: the system one). Ctrl / Shift click to pick several. Open it again to add more from another drive; folders already in the list are not added twice.
- **✕ remove** on a folder's header takes it out of the batch; **Clear** empties the list (nothing is deleted on disk).
- Or type / paste into `batch_folder`: one folder per line or comma separated. Explorer's *Copy as path* (select the folders, Ctrl+Shift+C) can be pasted as is.
- The dialog opens on the computer running ComfyUI. Dragging folders onto the node is not possible: browsers never give a web page the full path of a dropped folder.

**Single videos** (no folder needed), mixed freely with folders:
- **Drop video files onto the node.** Like the normal *Load Video*, each dropped video is copied once into `ComfyUI\input\rototools_drops` and that copy is used. The same video dropped again reuses its copy.
- Or list video files in `batch_folder` like folders (no copy is made).
- Their zips go **straight into the save folder**: `SAVE FOLDER\clip_a.zip`. Two videos with the same name from different places become `clip_a` and `clip_a (misc)` (misc = the folder the second one sits in), and each keeps its zip name from run to run.
- The big ✕ in the middle of a single video's tile (hover) takes it out of the batch; **✕ remove all** on the *Single videos* header removes them all.

```
batch_folder  = D:\clips\clip_a.mp4          output_folder = D:\rotos
                x\ep93
D:\clips\clip_a.mp4      ->  D:\rotos\clip_a.zip
x\ep93\shot1\shot1.mp4   ->  D:\rotos\ep93\shot1.zip
```

1. Replace *Load Video* with this node and connect `video` where Load Video went.
2. Connect `zip_name` to the saver's `zip_name` input and `zip_folder` to the saver's `output_folder`.
   Each input folder gets its own folder inside `output_folder`, named after it; zips are named after the video file. Another input folder with the same name gets its location added: `y\ep93` becomes `ep93 (y)`. Each output folder remembers its input folder (a hidden `.rototools_source` file), so a folder keeps the same output folder from run to run, whether it is batched with the other ep93 or on its own. The preview shows the full path of each. Two videos with the same name inside one folder become `take`, `take_2`.
3. Set Run's **batch count** to the number "to do" on the preview bar (more is fine: extra runs are skipped in a moment). With `skip_if_zip_exists` on (default), **every run takes the next video that has no zip yet**, so a cancelled queue, a crash or a restart never skips videos: just press Run again. A slim "Last run: n / total …" line shows where the batch is.
4. A video whose run left no zip (failed or cancelled) is tried once more; after a second try it is passed over until ComfyUI restarts or you press Clear, so one broken video cannot use up the queue. Every decision is printed as `[LoadVideoBatchFolders] …` in ComfyUI's console.
5. **Leave shots out**: the big ✕ in the middle of a tile (hover) greys it out and it is not queued; **↺ undo** puts it back. This is saved with the workflow. **Clear** empties the node completely (list, left-out shots, last-run line).
   **Only a few shots of many** (10 of 500): leave those 10 out, then press **⇄ Inverse selection** on that folder's line: the 10 become the batch and the other 490 are left out; other folders keep their selection. Press it again to swap back. **⇄ Inverse all folders** on the bar swaps every folder at once (press it after adding and picking in all of them). Single videos are never inversed. Videos added to the folders afterwards are in the batch, as always.
6. `index` only matters with `skip_if_zip_exists` off: then the video at `index` is processed even if its zip exists (to redo one).

**Preview grid**: the node shows a thumbnail of every detected video, grouped per input folder (with its full path and output folder). Hover a tile to play it, click it for a full view in the node (✕ to go back to the grid). Resize the node or use the slider to change the tile size. ✓ = zip already exists; the yellow frame is the video of the last run. Videos the browser cannot play (some .mov/.mkv/.avi codecs) still get a thumbnail.

Outputs: `video`, `zip_name`, `video_path`, `index`, `total`, `zip_folder`, `shot_label` (where the shot comes from + its zip name, e.g. `ep93 / shot6` or `single / shot6`: unique even for same-named shots; connect it to Roto Review's `name`).

### Roto Review (A/B)  — `image/video`
A **preview-only** review player for checking roto work, based on [ComfyUI-KM-VideoReview](https://github.com/KasunMalinda/ComfyUI-KM-VideoReview) by Kasun Malinda (MIT). Connect the **original frames to `images_a`** and the **RGBA roto frames to `images_b`** (optionally Load Video Batch's `shot_label` to `name`, so same-named shots from different folders stay apart in the history and downloads). Nothing is written to ComfyUI's output folder: preview frames live in the temp folder.

- Everything of the original player: wipe (drag the line), side by side, difference, A/B flip, frame stepping and scrubbing, loop / bounce, fullscreen, exposure / gamma.
- **B** shows the roto over a **background** of your choice (red, green, blue, black, white, grey, checkerboard), as the **alpha matte**, or as is.
- **Light preview by default** (¼ resolution, low jpeg quality): it is only for looking; the **TGA zip is the full-quality master**. Raise `Playback resolution` / `quality` on the node if you want a sharper preview. `preview_format` png is pixel-exact but much bigger: keep jpeg for long batches.
- **Safe in long batches**: connect the TGA saver's `saved_path` to `after_save` and the preview is made after the zip is on disk, so a problem with the preview can never cost a finished shot. A preview that cannot be written is reported in the console and the batch goes on.
- **Layout**: the video fits exactly at the node's width (no black bars); the rest of the node's height is the history. The node keeps the size you give it (never smaller than its controls). The shot name sits under the controls, so a long name cannot hide them.
- **History**: every shot reviewed in this ComfyUI session as a grid of thumbnails with a count (scrolls when full); click one to review it again. Only if the drive gets low (under 10 GB free) are the oldest dropped. ComfyUI empties the temp folder on restart, so the strip starts fresh then.
- **⤓ Alpha matte**: downloads the shot's matte (white = subject on black, mp4) at **full resolution**, made from lossless full-size alpha frames, whatever the preview settings. Saved by your browser; nothing goes to ComfyUI's output folder. The background colour is only for viewing in the player.

### Roto Pick (SAM 3.1)  — `image/roto`
LTX alpha-gen rotos whatever it reads as the main subject. With this node **you** choose: one person out of a group, only the hair, a tattoo, the sky. SAM 3.1 finds and follows the pick; LTX is shown the real picture with everything else that could be rotoed painted away, and draws the soft edges.

**Many shots, one Run** (with *Load Video Batch* in the workflow)
1. Add the folders in *Load Video Batch*. All shots show up in Roto Pick as a grid; hover one to play it.
2. Every shot is **automatic** to begin with: LTX rotos it by itself and SAM is not even loaded. **Click a shot** to change it to **I pick**.
3. Press Run once with the number of shots as ComfyUI's batch count, or just press the green **▶ GO**: it queues all shots that are still to do, also more than ComfyUI's batch count allows.
4. The shots you pick yourself are shown first, one by one. GO **saves** the pick and shows the next one (1/4, 2/4, ...). Nothing is rotoed yet.
5. When they are all saved, press GO once more. The roto runs without stopping: your shots first, then the automatic ones.

**Picking in a shot**
- **+ Add**, then click a person or thing: it is found and coloured at once, and followed through the whole shot while you go on. **− Remove**, then click something coloured to take it out.
- **Only a part**: add just a hat, or cut a bag out of a person. A name works too: type `hair` or `red car` and press Enter.
- Move with the slider or the arrow keys (Shift = 10 frames) and add or remove on any frame, also somebody who only comes in halfway. **Undo** is Ctrl+Z; A and R switch between Add and Remove.
- **Make it automatic**: no pick in this shot after all.
- Picks are kept in ComfyUI's user folder (`rototools`), also after a restart. **✎ pick again** on a shot throws its pick away. When the video file changes, or the start frame or length you use of it, its pick is asked for again.

**One clip** (any other video loader): Run opens the clip in Roto Pick; GO starts its roto.

**More settings** on the node: `kind`, `confidence`, `hide_margin`, `also_hide`.

**From a script** (no browser to pick in): set `wait_for_go` off. Then `find`, `keep` and `clicks` decide for every shot, as in the versions before 0.8.0, and `manual_pick` off means automatic.

**Connecting it** (in an LTX alpha-gen workflow)
- `images`: the clip as LTX would get it (after padding). `sam_model` and `sam_clip`: *Load Checkpoint* with a SAM 3.1 checkpoint.
- `ltx_sees` goes where the clip went into LTX. `roto_pick` goes to Roto Finish. `pick_mask` is SAM's own hard mask, if you need it.

**Needs** ComfyUI 0.20 or newer (it has the SAM 3 nodes built in; tested on 0.49.3) and a SAM 3.1 checkpoint (tested with `sam3.1_multiplex_fp16.safetensors`). The other nodes of this pack work without them.

**Limits**
- One shot per clip. After a cut a person can get lost or mixed up; the node warns when it sees a cut.
- Skies are not always complete, and clothes behind confetti or heavy clutter can fail.
- Finding and following takes time on top of the LTX render.

### Roto Finish (RGBA)  — `image/roto`
Turns LTX's matte into the final RGBA frames for the TGA saver and Roto Review. Connect the original clip, LTX's decoded matte (cropped back to the original size) and Roto Pick's `roto_pick`.

- Keeps only what you picked. Without `roto_pick`, or with the pick switched off, it uses LTX's matte as it is.
- `clean_edges`: soft edges get the subject's own colour instead of the old background's (no halo), and gaps between loose curls are opened.
- `solid_above` / `clear_below`: matte values near white / black become fully solid / clear.
- `only_picked`: solid things you did not pick, like a bag in the hands of the person you picked, are cut away. Click the bag in Roto Pick to keep all of it.
- `fill_missing`: where LTX left a picked thing empty (thin poles, flat patches), SAM's shape is used.

### Split Long Shot / Join Long Shot  — `image/roto`
Long shots in one Run. LTX gets slow and runs out of memory on long clips, so Split cuts a shot of more than `max_frames` (149) frames into even parts, everything between the two nodes runs once per part, one after the other, and Join blends the mattes into one. 400 frames = 3 parts of at most 145 frames, one zip with 400 frames. Shorter shots go through untouched.

**Connecting it** (in an LTX alpha-gen workflow)
- Split: `images` = the clip for LTX (`ltx_sees` of Roto Pick, or the padded clip), `frames` = the real number of frames, before padding.
- `part` goes where the clip went into LTX. `part_frames` goes to the node that cuts LTX's extra frames off after decoding. `parts` goes to Join.
- Join: `images` = LTX's matte, cropped back to the original size. Its output goes to Roto Finish.

**Good to know**
- `overlap`: neighbouring parts share this many frames (plus one); the matte is blended there, so the edge does not jump.
- With Roto Pick, the person is followed through the whole shot before it is cut, so every part rotos the same person. In an automatic shot LTX decides for each part on its own and may decide differently.
- A shot three times as long takes about three times as long. The whole shot is still in memory while it runs.
- When a run fails or is stopped, the finished parts are kept until ComfyUI is closed: press Run again with the same settings and it goes on from there.
- If Windows runs out of memory, start ComfyUI with `--disable-pinned-memory` and close other big programs.

## App Mode
ComfyUI's App Mode shows a workflow without nodes and wires. The RotoTools panels are too big for its narrow settings column, so a workflow
can ask for them in the large middle, as steps. Add this to `extra` in the workflow file (node ids and widget names of your own workflow):

```json
"rototools_app": {
  "steps": [
    { "title": "Videos", "node": 133, "widget": "video_batch_preview", "hint": "Drop videos or folders here." },
    { "title": "Pick",   "node": 141, "widget": "roto_pick_view",      "hint": "Choose shots, pick, GO." },
    { "title": "Live",   "node": 110, "widget": "preview",             "hint": "The roto while it is being made." },
    { "title": "Review", "node": 134, "widget": "vr_player",           "hint": "Drag the line to compare." }
  ],
  "names": { "114": "Making the roto" },
  "readout": 131,
  "folder": [117, "value"],
  "advanced": [[141, "confidence"]]
}
```

`names` = what the status line says while that node runs, `readout` = a Spec Readout node and `folder` = the save folder, both shown under
Review, `advanced` = settings that go behind **More settings** (they must also be chosen as inputs of the app). All but `steps` can be left out.
Every step must sit on the main canvas, not inside a subgraph. They are the same panels as on the nodes: switch to the graph and back at any time.

**Queue**: *Run* adds one job (or *Number of runs*), also while another one is running. *Run all* / *Queue more* on the Videos step adds
every video that is still to do. *Clear waiting* empties the queue but finishes the running video, *Stop* stops only the running one.

## Install

**Comfy Registry / ComfyUI-Manager** (once published): search for `RotoTools` in ComfyUI-Manager, or run `comfy node install rototools`.

**Manual:**
```
cd ComfyUI/custom_nodes
git clone https://github.com/dipto8103/ComfyUI-RotoTools
```
Restart ComfyUI. No extra dependencies (uses Pillow and NumPy, which ComfyUI already ships).

## Notes on alpha

TGA stores straight (non-premultiplied) alpha. Make sure the alpha you feed into *Join Image with Alpha* has the direction your matte uses (ComfyUI's node treats its input as an inverted mask, so pass an inverted mask if your matte is white = subject).

## Development

```
pip install -r requirements-dev.txt
pytest
```
The tests stub `folder_paths`, so ComfyUI itself is not needed.

## Versions

[Semantic Versioning](https://semver.org/). See [CHANGELOG.md](CHANGELOG.md); maintainers see [RELEASING.md](RELEASING.md).

## License

MIT, see [LICENSE](LICENSE).

The Roto Review player (`review.py`, `web/js/roto_review*.js`) is based on [ComfyUI-KM-VideoReview](https://github.com/KasunMalinda/ComfyUI-KM-VideoReview), Copyright (c) 2026 Kasun Malinda, MIT License; its notice is kept in those files and in [LICENSE-KM-VideoReview](LICENSE-KM-VideoReview).
