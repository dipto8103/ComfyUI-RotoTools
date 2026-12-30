# Changelog

All notable changes are listed here. Versions follow [Semantic Versioning](https://semver.org/):
MAJOR = breaking change (renamed/removed node or input), MINOR = new node or backward-compatible feature, PATCH = bug fix.

## [0.8.0] - 2026-12-30
### Added
- **Roto Pick** shows all shots of *Load Video Batch* in a grid. Click the ones you want to pick by hand; all others are automatic. One Run (or GO) is enough for the whole batch: shots to pick are shown first, one by one, GO saves each and shows the next, and then everything is rotoed without stopping, your shots first.
- **Roto Pick**: live **+ Add** and **− Remove**. A click finds the thing and colours it at once, and it is followed through the shot in the background. *Only a part*, a word box, undo, and *Make it automatic*.
- Picks are saved per video in ComfyUI's user folder and survive a restart.
- GO queues all shots by itself, also more than ComfyUI's batch count allows.
### Changed
- **Automatic shots skip SAM completely**: LTX alone decides.
- **Roto Pick**: *Load video*, *Find*, the numbers and the *Wait for Go* switch are gone from the node. The old inputs still work from a script with `wait_for_go` off.
- **App Mode view**: the same grid and picker as in the graph; the *Automatic / Only what I pick* switch is gone, because this is now chosen per shot.
- **Load Video Batch**: a video that fails is tried again after all others, not at once. A new batch starts fresh: a video that was stopped in an earlier batch is not put at the end or passed over.
- **App Mode view**: says *Waiting for your GO* / *Waiting for your pick* while ComfyUI waits, and that the live preview can still show things you did not pick (they are cut away at the end).
### Fixed
- A batch count above 1 did not run as a batch with a manual pick, and GO started the roto instead of going on to the next video.
- **Roto Pick**: Go left out things that were only found on a later frame, although the preview showed them with a number.

## [0.7.1] - 2026-12-26
### Changed
- **Roto Pick**: **▶ GO** is now a big green button of its own above the picture, in the node and in the App Mode view. It lights up when it can be pressed; until then it says what to do first. After a finished roto it stays off until the next video is shown: pressed again, it would have rotoed the next video with the old pick.
- **App Mode view**: with *Wait for Go* on, the Pick step always says to press GO, also in workflows saved with the older text ("press Run").
### Fixed
- **Roto Pick**: Go on another video than the one you picked on no longer rotos it with the old pick: the run stops there and shows who is in it (`clip`, a hidden input). With *Wait for Go* off nothing changes: one pick for the whole batch.
- **Roto Pick**: numbers and clicks picked on one video were still used on the next one after *Load video*, or after opening a saved workflow. Another video now starts with a clean pick. Clicks saved in a workflow before this version are cleared too, because they do not say which video they belong to.

## [0.7.0] - 2026-12-26
### Added
- **Roto Pick**: **▶ Go** button and **Wait for Go** switch (on by default). A run now stops at Roto Pick, shows who is in the video and waits; LTX starts only when you press Go. Before, Run went straight on with everybody picked while you were still choosing. For big batches with the same words for every video, switch *Wait for Go* off: Run works as before.
- **Roto Finish**: `only_picked` (on by default) cuts away solid things you did not pick, like a bag in the hands of the person you picked. Click the bag in Roto Pick to keep it.
### Changed
- **Roto Pick**: when a run stops at the next video, the numbers and clicks of the video before are cleared.
- **App Mode view**: goes to Pick by itself when a run waits there. *Run all* is only shown when *Wait for Go* is off or the roto is automatic.
### Fixed
- **Roto Finish**: a held thing that was not picked was kept near the person and cut off in a straight line farther away.
- **Save Image Sequence (TGA, RGBA)**: values were rounded down, so a solid matte could be saved as 254 instead of 255.

## [0.6.0] - 2026-12-26
### Added
- **Split Long Shot** and **Join Long Shot** (`image/roto`): a shot of more than 149 frames is cut into even parts that overlap by 9 frames, LTX rotos them one after the other in the same Run, and the mattes are blended back into one of the original length: one TGA zip, one review entry. Shorter shots go through untouched. Pick a person once: the pick counts for the whole shot. A run that fails or is stopped goes on after the last finished part when you press Run again.
- **App Mode view**: in ComfyUI's App Mode a workflow can show the RotoTools panels large, one step at a time: Videos, Pick, Live, Review. The app opens Live and Review by itself during a run, shows what is running and how many videos wait, and has buttons to queue all videos, to empty the queue and to stop. Only for workflows that ask for it (`extra.rototools_app`, see the README).
### Changed
- **Roto Pick** / **Roto Finish**: need less memory (no second copy of the finished clip), and when a long shot would fill the memory, big clips lie in a file in ComfyUI's temp folder, which disappears by itself.
### Fixed
- **Load Video Batch (Folders)**: when ComfyUI runs low on memory it may run the node a second time in the same Run; it then gives the same video again, and that no longer counts as a second try.

## [0.5.0] - 2026-12-25
### Added
- **Roto Pick (SAM 3.1)** (`image/roto`): choose who or what gets rotoed, instead of whatever LTX alpha-gen takes for the main subject. **🎞 Load video** shows every frame; move frame by frame, click a person on any frame and press Run: they are followed from there back to the start and on to the end, and everything else is painted away before LTX sees the clip. **🔍 Find** looks through the whole clip and gives everybody a number and a colour, also people who come in later. Finds things by name too (`hair`, `tattoo`, `red car`, `sky`). A switch turns it off: automatic roto as before. Warns when a clip has a cut.
- **Roto Finish (RGBA)** (`image/roto`): turns LTX's matte into the final RGBA frames with only the pick in it, without the old background's colour in hair and soft edges (no halo).
### Changed
- **Load Video Batch (Folders)**: Roto Pick's Load video and Find show the next shot without counting as a try of it, and without claiming an output folder.

## [0.4.3] - 2026-11-25
### Fixed
- **Roto Review (A/B)**: ComfyUI could crash ("Windows fatal exception: access violation" in `WebPImagePlugin.py`) during long batches, because the transparent preview frames were always WebP, even with jpeg selected. WebP is gone: a roto frame is now a colour frame in the selected format plus a small PNG matte. The player looks the same and all views work as before.
- **Roto Review (A/B)**: a preview that cannot be written (disk full, out of memory) no longer stops the run; it is reported in the console and the batch goes on.
### Added
- **Save Image Sequence (TGA, RGBA)**: new output `saved_path` (the zip that was written).
- **Roto Review (A/B)**: new optional input `after_save`. Connect the saver's `saved_path` to it and the preview is made after the zip is on disk, so a problem with the preview can never cost a finished shot.
### Changed
- **Roto Review (A/B)**: `preview_format` is now `jpeg (low quality)` (default) or `png (best quality)`. Older workflows keep working: `webp (mid quality)` becomes jpeg, `webp lossless (best quality)` becomes png.
- **Roto Review (A/B)**: previews are written by 4 workers instead of 12, for less CPU load during a batch.

## [0.4.2] - 2026-11-24
### Added
- **Load Video Batch (Folders)**: **⇄ Inverse selection** on every folder's line. To run only a few shots of a big folder (10 of 500), leave those few out (✕) and press it: they become the batch and all the others of that folder are left out. Press it again to swap back. Other folders are not touched. **⇄ Inverse all folders** (on the bar) does every folder at once. Single videos are never inversed. A folder's line shows how many of its videos are in and left out.
### Fixed
- **Roto Review (A/B)**: a very long shot name pushed the B view (Roto / Alpha / As is), BG and Alpha matte controls out of the node. The name now has its own line under them (two lines at most, full name in the tooltip).
- **Roto Review (A/B)**: no control row is cut on a small node any more: the history and then the video shrink first, and the node cannot be made smaller than its controls.
- **Load Video Batch (Folders)**: the preview's buttons wrap on a narrow node instead of being squeezed; leaving out a video whose path contains a comma works.

## [0.4.1] - 2026-10-29
### Added
- **Load Video Batch (Folders)**: new last output `shot_label`, where the shot comes from + its zip name (`ep93 / shot6`, `ep93 (y) / shot6`, `single / shot6`), unique even when shots in different folders (or a dropped video) have the same name. Existing connections are unchanged.
### Changed
- **Roto Review (A/B)**: connect `shot_label` to `name` and the history shows `ep93 / shot6` instead of three identical `shot6`; downloads get matching names (`ep93_shot6_alpha.mp4`).
- **Roto Review (A/B)** layout: the video area fits the video exactly at the node's width (no black bars) and the history becomes a multi-row grid that fills the rest of the node, with a scroll bar when full. The node keeps the size you give it (it only grows when it is too small for the video and one row of history).

## [0.4.0] - 2026-10-29
### Added
- **Roto Review (A/B)** (`image/video`): a preview-only review player for roto work, based on [ComfyUI-KM-VideoReview](https://github.com/KasunMalinda/ComfyUI-KM-VideoReview) by Kasun Malinda (MIT; notice kept in the copied files and in `LICENSE-KM-VideoReview`). All of the original player is kept (wipe H/V, side by side, difference, A/B flip, frame-accurate transport, loop/bounce, fullscreen, exposure/gamma, info). Added on top:
  - an **RGBA B** (the roto) keeps its alpha: show it over a background (red, green, blue, black, white, grey, checkerboard), as the **alpha matte**, or as is
  - a **history strip** of every shot reviewed in this session, with a count (the oldest are only dropped when the drive has under 10 GB free); click one to review it again
  - **⤓ Alpha matte** download (white on black mp4) at **full resolution**, made from lossless full-size alpha frames, whatever the preview settings; saved by the browser, nothing goes to ComfyUI's output folder
  - the lightest preview by default (¼ resolution, quality 50): the TGA zip is the full-quality master
  - optional `name` input (e.g. `zip_name`) for the history and download names

## [0.3.6] - 2026-10-29
### Changed
- **Load Video Batch (Folders)** preview: the ✕ that leaves a shot out is a large round button in the middle of the tile (on hover), easier to hit.
- The **Refresh** button is gone; the preview re-reads the folders by itself when the list changes, after every run, and when you come back to the ComfyUI tab (e.g. after adding shots in Explorer). Only **Clear** is left.
- The "… to do: set Run batch count to …" line wraps onto a second line instead of being cut off.

## [0.3.5] - 2026-10-27
### Changed
- **Load Video Batch (Folders)**: each preview tile shows the shot name with its **duration and frame count** (`55 · 2.96 s · 74 frames`) instead of the list number and the name (which looked doubled when shots are named by number). The list number is in the tile's tooltip. Read from the video header only, once the tile is on screen.

## [0.3.4] - 2026-10-27
### Changed
- **Load Video Batch (Folders)**: with `skip_if_zip_exists` on (the default), every run now takes **the next video that has no zip yet**, whatever `index` says. Cancelled queues, restarts or a queue that ran ahead can no longer skip videos (a 372-video batch had skipped 84). A video whose run left no zip is tried once more; after a second try it is passed over (until ComfyUI restarts or Clear), so one broken video cannot use up the queue. Every decision is logged as `[LoadVideoBatchFolders] …` in ComfyUI's console. `index` is only used with `skip_if_zip_exists` off (to redo a video).
### Added
- ✕ on every preview tile leaves that video out of the batch (greyed, **↺ undo** puts it back), saved with the workflow. The bar counts what is left to do.
- Browser console lines `[RotoTools] …` for drops, scans, Clear and runs.
### Fixed
- After **Clear**, dropping a video that was in the earlier list did nothing (the preview still remembered the old list) until the page was reloaded.
- **Clear** now empties everything: the list, the left-out videos, the "Last run" line, `index` and the failed-video memory.
- The preview asks for its scan with a POST, so very long lists always fit.

## [0.3.3] - 2026-10-23
### Fixed
- **Load Video Batch (Folders)**: `index` now goes back to 0 when the list of folders / videos changes, and when it is past the last video. Before, it kept counting from the previous batch, so a new list ran as "index 9 is past the last video" and nothing was processed. Works with both "control after generate" and "control before generate".
- An empty list now says "The batch list is empty: add folders or drop videos …" instead of "No videos … found under (no folder)".

## [0.3.2] - 2026-10-23
### Fixed
- **Load Video Batch (Folders)**: the "n / total" run status is now one slim line in the preview ("Last run: …") instead of ComfyUI's large progress-text box under the node.

## [0.3.1] - 2026-10-23
### Added
- **Load Video Batch (Folders)**: single videos. Drop videos onto the node (they are copied into `ComfyUI\input\rototools_drops`, like the normal Load Video does) or list video files in `batch_folder`, mixed freely with folders. Their zips go straight into the save folder (`SAVE FOLDER\clip.zip`); same-named videos from different places get their folder added (`clip (misc)`), and each zip name stays with its video from run to run (hidden `.rototools_singles.json`). ✕ on a single video's tile removes it.

## [0.3.0] - 2026-10-23
### Added
- **Load Video Batch (Folders)**: **+ Add folders…** button on the preview opens the system folder dialog (several folders at once, can be opened again to add folders from other drives); **✕ remove** per folder and **Clear**.
- `batch_folder` is now a multi-line box (one folder per line) and accepts Explorer's *Copy as path* lists.
### Changed
- Another input folder with the same name now gets its location added (`y\ep93` -> `ep93 (y)`) instead of `ep93_2`. Each output folder records its input folder (hidden `.rototools_source` file), so a folder keeps the same output folder from run to run and never writes into another folder's.

## [0.2.0] - 2026-10-23
### Added
- **Load Video Batch (Folders)**: several folders at once (comma separated); a preview grid of every detected video on the node (hover = play, click = full view, resizable tiles, done marks); new `zip_folder` output.
### Changed (Load Video Batch only; the node was new in 0.1.0)
- Each input folder gets its own output folder named after it (`output\ep93\shot5.zip`; a repeated name becomes `ep93_2`), and zips are named after the video file only.
- `zips_folder` is now `output_folder` (the parent of those folders); `use_subfolder_in_name` was removed.
  Workflows saved with the 0.1.0 batch node need this node re-added.

## [0.1.0] - 2026-10-23
### Added
- **Save Image Sequence (TGA, RGBA)**: RGBA TGA frames, saved as one zip (default) or loose files; zip named after the source video or an exact `zip_name`; no overwrite (`_v2`, `_v3`); locked-zip fallback.
- **Spec Readout (size / frames / fps)**: on-node size / frames / fps display with padding and match checks.
- **Load Video Batch (Folders)**: loads one video per run from a folder of folders, with an `n / total` readout and skip-if-zip-exists resume.
