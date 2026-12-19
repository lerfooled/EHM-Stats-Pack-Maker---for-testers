# EHM Stats Pack Maker (beta)

The EHM Stats Pack Maker reads an Eastside Hockey Manager save and writes a **stats pack** (`.ehmpack`) for the **EHM Companion**. The league host makes the packs and shares them with the league's GMs.

It reads one file (your save) and writes one file (the pack). The save is never changed.

## What's in a pack

A pack is meant to contain only data you can see in the game. The reader has no way to read Current Ability (CA), Potential Ability (PA) or most hidden attributes: it only knows where the visible ones are stored. Every section of a pack is listed in [HOW_IT_WORKS.md](HOW_IT_WORKS.md).

Before writing, the program runs a sanity check: if an attribute list or a player record contains anything outside a fixed list of allowed names, it stops with an error and writes nothing. That check guards against obvious mistakes; it isn't a guarantee.

## Download

1. Open the **EHM Stats Pack Maker** folder in this repo, or the latest release if there is one.
2. Download the folder and unzip it somewhere you can save files, such as your Desktop or Documents.

Run the program from the unzipped folder, not from inside the zip.

## Make a pack

1. Save your game in EHM.
2. Double-click **EHM Stats Pack Maker.exe**. It can take a few seconds to open.
   If Windows warns about an unknown app, click **More info → Run anyway**.
3. Click **Choose save and make pack…** and pick your save (`.sav`). Saves are usually in:
   `Documents\Sports Interactive\EHM\games`
4. Choose where to save the pack.
5. Wait for the progress bar to finish. The window then shows where the pack is saved and the date of the last game in it.

Share the `.ehmpack` with your GMs. In the EHM Companion, they open it with **Load database**.

## Keep the `league_data` folder

The first pack you make creates `league_data\league_identity.json` next to the exe. It holds a random league ID, a pack counter, the last-game date and up to 400 player names (used only to spot a save from a different game). Every pack from your league gets the same league ID, so the Companion knows the packs belong together.

- Don't delete this folder.
- If you move the exe, move the folder with it.

## How the Companion uses packs

Each pack carries the save's last-game date. The Companion uses that date to tell a newer pack from an older one. Every newer pack moves a GM's career forward: money is settled, XP is awarded and a staff debrief is written.

Make a new pack whenever you want GMs to catch up, for example after each sim block.

## For auditors: run or build from source

The whole program is two files:

| File | What it does |
| --- | --- |
| `make_stats_pack.py` | The window and the "make pack" button |
| `ehm_save_reader.py` | The save parser, including the `check_pack()` sanity check |
| `build_pack_exe.bat` | Builds the exe from the two files above |

It uses no OCR, no screen capture, no network, no database and no other part of the Companion.

**Run from source** (needs Python with numpy):

```
python make_stats_pack.py
```

**Build the exe** (Windows): double-click `build_pack_exe.bat`. The first time, it installs numpy and PyInstaller, then builds `EHM Stats Pack Maker.exe` from the two files above. Anyone can rebuild the exe themselves and compare it with the shared one.

## Report a problem

Send Jordan:

- what you did and what went wrong
- a screenshot of any error message
