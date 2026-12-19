# How the EHM Stats Pack Maker works

This page explains what the Pack Maker is, how it reads an EHM save, everything it puts in a pack, and what it does to keep hidden ratings out. The program is two files, plus the build script:

| File | Size | Job |
| --- | --- | --- |
| `make_stats_pack.py` | ~120 lines | The window: pick a save, pick where to write, show progress |
| `ehm_save_reader.py` | ~2,500 lines | Everything else: reads the save, builds the pack, checks it, writes it |
| `build_pack_exe.bat` | 17 lines | Builds the exe from the two files above with PyInstaller |

`make_stats_pack.py` imports only the Python standard library and `ehm_save_reader`. `ehm_save_reader.py` also needs numpy. Neither file uses the network, screen capture, OCR or a database. The exe is just these two files bundled with PyInstaller (`build_pack_exe.bat`), so you can rebuild it yourself and compare.

## What it's for

The **EHM Companion** is a front-office app for league GMs that runs beside Eastside Hockey Manager. GMs don't have the league save, so the host runs the Pack Maker on the save and shares the resulting `.ehmpack` file. The Companion reads that file to show stats, rosters, box scores, contracts and so on.

The pack is meant to carry what a GM could see in the game, and nothing more.

## Step by step

### 1. Find the sections in the save

An EHM `.sav` file is a container. Near the start is a table listing its sections, such as `fixtures_2026.tmp`, `match_stats_chunk_3.tmp` and the main database. Each entry gives the section's name, its offset in the file and its size.

`SaveFile` scans the first 384 KB of the save for that table and records where each section lives. The save is opened **read-only** and is never written to.

### 2. Unpack each section

Sections use a simple run-length packing. A byte of `0x80` or lower is a literal. A byte from `0x81` to `0xFF` means "repeat the next byte (value − 0x80) times." `unpack()` reverses that. There's no encryption involved.

### 3. Read the data

Each kind of data has its own small parser. The byte layouts were worked out by comparing saves with what the game shows on screen.

| Parser | What it reads |
| --- | --- |
| `parse_fixtures` | Schedule and results: score, OT, shootout, period scores |
| `parse_box_score` | Full box scores: goals and penalties with times, lines and PP/PK units, each player's line (TOI, shots, hits, faceoffs, rating) |
| `parse_roster_record` | Each dressed player's visible attributes on each game day |
| `parse_people` | Player bios: name, birth date, club, nationality, height, weight, shoots, positions, visible attributes, contract, injury |
| `parse_staff` | Staff name, job, club, nation, contract end, salary |
| `parse_careers` | Season-by-season career stat lines |
| `parse_moves`, `parse_drafts`, `parse_picks`, `parse_rights` | Transactions, draft history, owned picks, player rights |
| `parse_awards`, `parse_hall_of_fame`, `parse_iss_rankings` | Awards, Hall of Fame, ISS prospect rank order |
| `parse_league_rules`, `parse_club_finances` | League rules (cap and so on) and club finances, as the game shows them |

Team and competition names come from the save itself, so nothing about the NHL, AHL or ECHL is hard-coded. It works with any league set.

### 4. Build, stamp and check the pack

`build_pack()` gathers all of the above into one structure. Two more steps happen before anything is written:

- **`stamp_identity()`** gives the pack a league ID and a pack number. The league ID is a random 12-character code made the first time a pack is built from a game. It's kept in `league_data\league_identity.json` next to the exe, together with the pack counter, the last-game date and the names of up to 400 players. The names are only used to notice when a save from a *different* game is loaded, which then gets a new league ID, so packs from two leagues never mix. The pack number goes up each time a pack is made from a later point in the season. Nothing in the pack identifies the host or the PC.
- **`check_pack()`** runs a sanity check on the finished pack (see below).

### 5. Write the file

The pack is written as JSON compressed with gzip. It's a plain format: you can open any `.ehmpack` with 7-Zip or `gzip -d` and read the JSON yourself.

## Everything in a pack

These are all the top-level sections of an `.ehmpack`, in the order `build_pack()` writes them. Sections marked **Borderline** hold information that a GM may not see in the game for every club or player. They're listed so the league can decide whether to keep them.

**About the pack itself**

| Section | What it holds |
| --- | --- |
| `format`, `version`, `created` | File type, format version, when the pack was made |
| `save_name`, `last_game` | The save's file name and the date of its last played game |
| `league_id`, `pack_no` | League ID and pack number (see `stamp_identity()` above) |
| `read_seconds` | How long the read took |

**Labels and lookup tables** (names only, no player data)

| Section | What it holds |
| --- | --- |
| `skater_attrs`, `goalie_attrs` | The names of the visible attributes, in the order the values are stored |
| `row_fields`, `skater_career_fields`, `skater_more_fields`, `goalie_career_fields` | Column names for box-score and career rows |
| `event_types`, `penalty_names`, `injury_types`, `move_types`, `rule_names`, `team_status`, `bonus_slots` | Names for codes used elsewhere in the pack |

**League, clubs and games**

| Section | What it holds | Note |
| --- | --- | --- |
| `competitions`, `league_names` | Competition names and game counts | |
| `clubs`, `club_league`, `arenas` | Club names, which league each club plays in, arenas | |
| `affiliates` | Affiliate links between clubs | |
| `fixtures` | Schedule and results: score, OT, shootout, period scores | |
| `games` | Box scores: goals and penalties with times, lines, PP and PK units, each player's game line | |
| `league_rules` | League rules, as on the game's Information → Rules screen | |
| `club_gm`, `gm_history` | Who runs each club's hockey decisions, including human managers' names as entered in the save | **Borderline:** names the league's human GMs |
| `club_money` | Each club's weekly wages, wage budget, salaries paid out and bank balance | **Borderline:** in the game you mainly see your own club's finances |
| `club_finances` | Each club's income and spending lines (gate, TV, wages and so on) | **Borderline:** same as above |

**Players and staff**

| Section | What it holds | Note |
| --- | --- | --- |
| `players` | For each dressed player, their visible attributes on each game day (only when they change) | |
| `people` | Player bios: name, birth date, birthplace, club, nationality, height, weight, shoots, positions, visible attributes, salary, cap hit, contract terms, injury, transactions, draft, career stats, rights | See the two rows below |
| `people` → `positions` | A 1–20 rating for each position (G, LD, RD, LW, C, RW) | **Borderline:** the game shows positions, but not necessarily these numbers |
| `people` → `likes` | Favoured and disliked clubs and people | **Borderline:** check whether the game shows this |
| `people` → `injury` | Current injury with the exact days remaining, and past injuries | **Borderline:** the exact day count may be more precise than the game's own estimate |
| `staff` | Staff name, birth date, club, job, nation, contract end, salary | **Borderline:** other clubs' staff salaries |
| `retiring` | Players the game has already set to retire, with the date | **Borderline:** may be known to the game before it's announced |
| `picks`, `trade_picks`, `other_moves` | Owned draft picks, picks moved in trades, other transactions | |
| `awards`, `allstars`, `hall_of_fame` | Award winners, all-star teams, Hall of Fame | |
| `iihf_rankings` | IIHF country rankings | |
| `iss_rankings` | ISS prospect list: rank order and player ID only, no scores | |

## How hidden ratings are kept out

There are two layers. Together they make mistakes unlikely, but neither is a proof.

1. **The reader is written to read only visible attributes.** Attributes are read from fixed byte positions, listed in `_DB_ATTR`, `_FIRST`, `_SKATER_TECH` and `_GOALIE_TECH`. Every position listed there is a visible in-game attribute: 27 for skaters and 24 for goalies. The code has no byte position for Current Ability, Potential Ability or most hidden attributes, so it never looks for them. The byte positions were found by comparing saves with what the game shows. They're only as right as that work.
2. **`check_pack()` guards against obvious mistakes.** Just before the pack is written, it stops with an error if:
   - an attribute list names a hidden attribute (from the `HIDDEN` list: Consistency, Important Matches, Injury Proneness, Professionalism, Current Ability, Potential Ability and so on), or differs from the allow-list in any way
   - a player bio (`people`) has the wrong number of attribute values, or a game-day snapshot (`players`) has the wrong number of values
   - a player bio (`people`) or staff record (`staff`) has a field outside a fixed list
   - the ISS rankings hold anything besides rank order and a player ID

   That's all it covers. It checks only the names and lengths in those sections. The snapshots get a length check only, and box scores (`games`) and every other section aren't checked at all.

   It also can't tell whether a value is really the attribute its label says. That depends entirely on the hand-found byte positions in layer 1, which only comparing with the game can confirm. Layer 1 is trust in that work; `check_pack()` is a safety net for programming mistakes. Neither guarantees that nothing hidden is in the pack.

Attributes are stored at the precision the game shows: the 1–100 values are rounded to steps of 5 and saved on a 1–20 scale.

## Try it yourself

Read a save and write a pack without opening the window:

```
python ehm_save_reader.py export "C:\...\games\my_league.sav" league.ehmpack
```

Print a summary of any pack:

```
python ehm_save_reader.py info league.ehmpack
```

Or open the pack with 7-Zip and look through the JSON yourself. Every section in it is listed above.

## How it was made

Jordan (lerfooled) designs and tests the EHM Companion and the Pack Maker, and writes the code with Claude, Anthropic's AI assistant. Jordan sets the rules, for example that nothing hidden ever leaves the save. Claude writes and documents the code to those rules, and Jordan checks the results against the game.

The save format isn't documented by Sports Interactive. Every byte position in the reader was found by comparing save files with what the game displays.

Questions or problems: contact Jordan.
