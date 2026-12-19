"""EHM save reader for the league version of EHM Companion.

Reads an Eastside Hockey Manager 1 save (.sav) and builds a *stats pack*: a small file holding only what
players can see in the game. It never reads hidden attributes, CA or PA.

    python ehm_save_reader.py export  "C:/.../games/my_league.sav"  league_stats.ehmpack
    python ehm_save_reader.py info    league_stats.ehmpack

What goes in the pack
  * fixtures for every competition the save schedules (score, OT, shootout, period scores)
  * full box scores for every stored game (leagues run at full detail): goals and penalties with times,
    lines / pairs / PP and PK units, and every player's line (TOI, shots, hits, faceoffs, ratings ...)
  * a snapshot of each dressed player's VISIBLE attributes on each game day (only when they change)
  * team and competition names, taken from the save itself, so any set of leagues is recognised

The reader is league-agnostic: nothing about the NHL, AHL or ECHL is hard coded.
"""
import datetime as _dt
import gzip
import json
import os
import re
import struct
import sys
import time

PACK_FORMAT = "ehm-league-pack"
PACK_VERSION = 1

# ----------------------------------------------------------------------------------------------- allow-list
# Visible attributes only (what the in-game profile shows). Values are stored 1-20; the game shows them x5 (1-100).
SKATER_ATTRS = ["Checking", "Deflections", "Deking", "Faceoffs", "Hitting", "Off The Puck", "Passing", "Pokecheck",
                "Positioning", "Slapshot", "Stickhandling", "Wristshot",
                "Aggression", "Anticipation", "Bravery", "Creativity", "Determination", "Flair", "Influence",
                "Teamwork", "Work Rate",
                "Acceleration", "Agility", "Balance", "Speed", "Stamina", "Strength"]
GOALIE_ATTRS = ["Blocker", "Glove", "Passing", "Pokecheck", "Positioning", "Rebound Control", "Recovery", "Reflexes",
                "Stickhandling",
                "Aggression", "Anticipation", "Bravery", "Creativity", "Determination", "Flair", "Influence",
                "Teamwork", "Work Rate",
                "Acceleration", "Agility", "Balance", "Speed", "Stamina", "Strength"]
# Never put in a pack (used by the self-check). The reader has no offsets for most of these at all.
HIDDEN = ["Consistency", "Important Matches", "Injury Proneness", "Dirtiness", "Decisions", "Natural Fitness",
          "Fighting", "Agitation", "Temperament", "Sportsmanship", "Pressure", "Defensive Role", "Offensive Role",
          "Pass Tendency", "Adaptability", "Ambition", "Loyalty", "Professionalism", "Versatility", "One On Ones",
          "Current Ability", "Potential Ability", "CA", "PA"]

# byte offsets inside a roster-snapshot block, counted from F (= player anchor + 96); u16 = 20*value + 100
_FIRST = {"Strength": 0, "Stamina": 2, "Speed": 6, "Acceleration": 8, "Agility": 10, "Balance": 14,
          "Influence": 18, "Bravery": 22, "Flair": 28, "Aggression": 30, "Work Rate": 44, "Teamwork": 46,
          "Determination": 48}
_SKATER_TECH = {"Faceoffs": 0, "Stickhandling": 2, "Slapshot": 6, "Wristshot": 8, "Deflections": 14, "Deking": 16,
                "Passing": 22, "Creativity": 24, "Anticipation": 26, "Off The Puck": 28, "Positioning": 30,
                "Checking": 34, "Pokecheck": 48, "Hitting": 50}          # from the start of the skater block (F+145)
_SKATER_TECH_START = 145
_SKATER_BALANCE_COPY = 32                                                # Balance is repeated here: alignment check
_GOALIE_TECH = {"Glove": 148, "Blocker": 150, "Passing": 152, "Anticipation": 156, "Positioning": 158,
                "Stickhandling": 162, "Rebound Control": 164, "Recovery": 168, "Reflexes": 170, "Pokecheck": 174}
_GOALIE_AGILITY_COPY = 166

# event types in a box score: 1 goal, 9 power-play goal, 11 empty-net goal; penalties 12 minor (2 min),
# 13 major (5 min), 14 misconduct (10 min), 15 game misconduct, 16 match penalty. Others are not named yet.
# shootout attempts: 7 goal, 8 miss (their "time" is just the attempt order)
EVENT_TYPES = {1: "G", 7: "SO_GOAL", 8: "SO_MISS", 9: "PPG", 10: "SHG", 11: "ENG", 12: "MINOR", 13: "MAJOR", 14: "MISC",
               15: "GM", 16: "MATCH"}
PENALTY_TYPES = (12, 13, 14, 15, 16)
# penalty codes (third player byte of a penalty event), matched to the game's own penalty lists
PENALTY_NAMES = {5: "Charging", 7: "Clipping", 8: "Cross-checking", 9: "Delay of game", 11: "Elbowing",
                 12: "Fighting", 16: "High-sticking", 17: "Holding", 18: "Holding the stick", 19: "Hooking",
                 20: "Instigating", 21: "Interference", 24: "Roughing", 25: "Slashing", 27: "Tripping", 30: "Misconduct",
                 31: "Game Misconduct", 32: "Match"}
PENALTY_MINUTES = {12: 2, 13: 5, 14: 10}

# player-row byte offsets inside a box score (record A)
_ROW = dict(jersey=20, slot=21, con=24, g=25, ga=26, att=29, sog=30, a=31, rat=33, toi_m=47, toi_s=48,
            ppt_m=49, ppt_s=50, pkt_m=51, pkt_s=52, shf=53, plus=54, minus=55, sb=64, ht=65, ta=66, gv=67,
            fot=68, fow=69, pen=71, pim=76)
ROW_FIELDS = ["team", "pid", "jersey", "slot", "pos", "g", "a", "plus", "minus", "pim", "att", "sog", "toi", "ppt",
              "pkt", "shf", "ht", "sb", "ta", "gv", "fot", "fow", "pen", "con", "rat", "ga", "sv"]


# ------------------------------------------------------------------------------------------------ unpacking
_HI = re.compile(rb"[\x81-\xff]")


def unpack(src):
    """EHM section packing: byte <= 0x80 is a literal; 0x81..0xFF = next byte repeated (b - 0x80) times."""
    out = bytearray(); n = len(src); p = 0; search = _HI.search
    try:
        while p < n:
            m = search(src, p)
            if m is None:
                out += src[p:]; break
            q = m.start()
            if q > p:
                out += src[p:q]
            x = src[q]
            out += bytes((src[q + 1],)) * (x - 0x80)
            p = q + 2
    except IndexError:
        pass                                     # a section can end in the middle of its last token
    return bytes(out)


class SaveFile:
    """The section table at the start of a .sav, and the unpacked sections on demand."""
    _NAME = re.compile(rb"([\x20-\x7e]{3,80}\.(?:tmp|dat|bin|zdb))\x00")

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            head = f.read(0x60000)
        self.sections = {}
        for m in self._NAME.finditer(head):
            o = m.start()
            if o < 12:
                continue
            _flag, off, size = struct.unpack("<III", head[o - 12:o])
            name = m.group(1).decode("ascii", "replace")
            if name not in self.sections and size > 0:
                self.sections[name] = (off, size)

    def names(self, prefix=""):
        return sorted(n for n in self.sections if n.startswith(prefix))

    def read(self, name):
        off, size = self.sections[name]
        with open(self.path, "rb") as f:
            f.seek(off); raw = f.read(size)
        return unpack(raw)


# -------------------------------------------------------------------------------------------------- helpers
def game_date(year, day):
    """Dates in the save are (year, day of year counted from 0)."""
    try:
        return (_dt.date(year, 1, 1) + _dt.timedelta(days=day)).isoformat()
    except Exception:
        return None


def season_of(date_iso):
    """2040-10-12 -> 2040 (the 2040-41 season). Summer dates belong to the season that is starting."""
    y, m = int(date_iso[:4]), int(date_iso[5:7])
    return y if m >= 7 else y - 1


def _ustr(b, o, allow_empty=False, max_len=80):
    if o + 4 > len(b):
        return None, o
    n = struct.unpack("<I", b[o:o + 4])[0]
    if not ((allow_empty and n == 0) or 1 <= n <= max_len) or o + 4 + 2 * n > len(b):
        return None, o
    try:
        s = b[o + 4:o + 4 + 2 * n].decode("utf-16le")
    except UnicodeDecodeError:
        return None, o
    if not s.isprintable():
        return None, o
    return s, o + 4 + 2 * n


def _strings(b, start, end, max_len=80):
    """All length-prefixed UTF-16 strings between start and end, in order: [(offset, text)]."""
    out = []; k = start
    while k < end - 4:
        s, nk = _ustr(b, k, max_len=max_len)
        if s is not None and len(s) >= 1:
            out.append((k, s)); k = nk
        else:
            k += 1
    return out


def _string_before(b, end, max_len=40):
    """The length-prefixed UTF-16 string that ends exactly at `end` (names sit just before a player's Id)."""
    for n in range(1, max_len + 1):
        o = end - 2 * n - 4
        if o < 0:
            break
        if struct.unpack("<I", b[o:o + 4])[0] == n:
            try:
                s = b[o + 4:end].decode("utf-16le")
                if s.isprintable():
                    return s, o
            except UnicodeDecodeError:
                pass
    return None, end


def _attr(v):
    """Stored u16 -> 1..20 as the game shows it, or None when the slot does not hold an attribute.
    Some technical values are stored above 20 (e.g. 580); the game shows 20, so the pack keeps 20 - never more."""
    if 90 <= v <= 1100:
        return max(1, min(20, int(round((v - 100) / 20.0))))
    return None


def _u16(b, o):
    return struct.unpack("<H", b[o:o + 2])[0] if 0 <= o and o + 2 <= len(b) else -1


# ------------------------------------------------------------------------------------------------- fixtures
_FIX_REC = 84


def parse_fixtures(data, year):
    """fixtures_YYYY.tmp (one calendar year) -> list of fixtures. 84-byte records; the match id is the same one
    the box score uses. The season of each game comes from its date."""
    def plausible(o):
        if o + _FIX_REC > len(data):
            return False
        mid, h, a = struct.unpack("<III", data[o:o + 12])
        y1, d1, y2, d2 = struct.unpack("<HHHH", data[o + 16:o + 24])
        return (0 < mid < 10_000_000 and 0 < h < 65_536 and 0 < a < 65_536 and h != a and d1 < 366 and d2 < 366
                and year - 1 <= y2 <= year + 1 and (y1 == 0 or year - 2 <= y1 <= year + 2))
    out = []; o = 0; n = len(data)
    while o <= n - _FIX_REC:                                  # records are 84 bytes; resync after any gap
        if not plausible(o):
            o += 1; continue
        mid, h, a, comp = struct.unpack("<IIII", data[o:o + 16])
        y2, d2 = struct.unpack("<HH", data[o + 20:o + 24])
        sc = data[o + 49:o + 65]
        played = sc[0] != 255 and sc[1] != 255
        y1, d1 = struct.unpack("<HH", data[o + 16:o + 20])
        date = game_date(y2, d2)
        fx = dict(mid=mid, season=season_of(date), comp=comp, date=date, home=h, away=a, played=played)
        if d2 == 0 and y1:
            fx["_alt"] = game_date(y1, d1)               # day 0 = Jan 1, or a blank day (see fix_blank_dates)
        if played:
            fx["hs"], fx["as"] = sc[0], sc[1]
            if sc[2] != 255:
                fx["ot"] = [sc[2], sc[3]]
            if sc[4] != 255:
                fx["so"] = [sc[4], sc[5]]
            per = [[sc[8], sc[9]], [sc[10], sc[11]], [sc[12], sc[13]]]
            if all(p[0] != 255 for p in per):
                fx["periods"] = per
            if sc[14] != 255:
                fx["ot_goals"] = [sc[14], sc[15]]
        out.append(fx); o += _FIX_REC
    return out


def fix_blank_dates(fixtures):
    """Day 0 is January 1 (New Year's Day games are real). Only when Jan 1 falls long before every other game of
    that competition and season (a playoff game, say) is it a blank day: then the record's other date is used."""
    first = {}
    for f in fixtures:
        if "_alt" not in f:
            k = (f["comp"], f["season"])
            first[k] = min(first.get(k, "9999"), f["date"])
    for f in fixtures:
        alt = f.pop("_alt", None)
        if alt and first.get((f["comp"], f["season"]), "0000") > _dt.date.fromisoformat(f["date"]).replace(
                month=2, day=1).isoformat():
            # the real day is not stored: two days after the previous game between the same teams (a playoff series)
            prev = [x["date"] for x in fixtures if x is not f and x["comp"] == f["comp"] and x["mid"] < f["mid"]
                    and {x["home"], x["away"]} == {f["home"], f["away"]} and "_alt" not in x
                    and x["date"] > f["date"]]
            if prev:
                f["date"] = (_dt.date.fromisoformat(max(prev)) + _dt.timedelta(days=2)).isoformat()
            else:
                f["date"] = alt
            f["season"] = season_of(f["date"]); f["date_estimated"] = True
    return fixtures


# --------------------------------------------------------------------------------------------- box scores (A)
_GAME_HDR = re.compile(rb"[\x00-\xff]{2}[\x00-\x03]\x00[\x00-\xff]{2}[\x00-\x03]\x00[\x00-\xff][\x00\x01][\x6c-\xff]\x07")
_GAME_HDR_LOOK = re.compile(rb"(?=[\x00-\xff]{2}[\x00-\x03]\x00[\x00-\xff]{2}[\x00-\x03]\x00[\x00-\xff][\x00\x01][\x6c-\xff]\x07)")


def _rows(A):
    """Player rows of a box score (84 bytes each)."""
    out = []; o = 20
    while o < len(A) - 80:
        d, y = struct.unpack("<HH", A[o + 16:o + 20])
        ok = False
        if 1940 <= y <= 2100 and d < 366:
            pid, n, x2, x3 = struct.unpack("<IIII", A[o:o + 16])
            if 0 < pid < 5_000_000 and n < 5_000_000 and A[o + 23] == 0 and A[o + 24] <= 100 and A[o + 21] < 60:
                ok = True
        if ok:
            r = A[o:o + 84]
            row = {k: r[v] for k, v in _ROW.items()}
            row["pid"], row["n"], row["off"] = pid, n, o
            row["dob"] = game_date(y, d)
            out.append(row); o += 84
        else:
            o += 1
    return out


def _tables(A):
    """Line tables: 70 bytes starting 00 01 (the two goalie slots), then 4 even-strength rows of D D LW C RW ..."""
    res = []
    for m in re.finditer(rb"\x00\x01", A):
        o = m.start(); t = A[o:o + 22]
        if len(t) < 22:
            continue
        vals = [v for v in t[2:] if v != 255]
        if len(vals) >= 15 and all(1 < v < 40 for v in vals) and len(set(vals)) == len(vals):
            res.append(o)
    return res


def _unit(seq):
    return [v for v in seq if v != 255]


def parse_box_score(A):
    """Record A of a stored game -> dict (header, events, lines and units, player rows)."""
    h, a, day, year, mid, att = struct.unpack("<IIHHII", A[:20])
    g = dict(mid=mid, home=h, away=a, date=game_date(year, day), att=att, events=[], lines=[None, None], rows=[])
    p = 0x30
    while p + 8 <= len(A) and len(g["events"]) < 200:
        t, s, a1, a2, typ, det = A[p:p + 6]
        sec = struct.unpack("<H", A[p + 6:p + 8])[0]
        if t not in (0, 1) or sec > 20000:
            break
        g["events"].append([t, s, a1, a2, typ, det, sec]); p += 8
    rows = _rows(A)
    groups = {}                                      # a row sits at team base + slot * 84 (empty slots leave gaps)
    for r in rows:
        groups.setdefault(r["off"] - 84 * r["slot"], []).append(r)
    # Each team's rows are a fixed array: read every slot of it directly. The scan above finds a team's array, but
    # rejects some real rows (a per-player flag at +23 is sometimes 1), which dropped about one player in ten games.
    for base in [k for k in groups if len(groups[k]) >= 6]:
        have = {r["slot"] for r in groups[base]}
        for s in range(40):
            o = base + 84 * s
            if o < 0 or o + 84 > len(A):
                break
            if s in have:
                continue
            seg = A[o:o + 84]
            pid, n = struct.unpack("<II", seg[:8])
            d, y = struct.unpack("<HH", seg[16:20])
            if 0 < pid < 5_000_000 and seg[21] == s and 1940 <= y <= 2100 and d < 366:
                row = {k: seg[v] for k, v in _ROW.items()}
                row["pid"], row["n"], row["off"] = pid, n, o
                row["dob"] = game_date(y, d)
                groups[base].append(row)
        groups[base].sort(key=lambda r: r["slot"])
    teams = [groups[k] for k in sorted(groups) if len(groups[k]) >= 6][:2]
    while len(teams) < 2:
        teams.append([])
    tabs = sorted(_tables(A))
    for ti, tr in enumerate(teams):
        if not tr:
            continue
        before = [o for o in tabs if o < tr[0]["off"]]
        if not before:
            continue
        T = A[before[-1]:before[-1] + 70]
        g["lines"][ti] = dict(
            g=_unit(T[0:2]),
            es=[dict(d=_unit(T[2 + 5 * i:4 + 5 * i]), f=_unit(T[4 + 5 * i:7 + 5 * i])) for i in range(4)],
            pp=[_unit(T[22:27]), _unit(T[27:32])],
            pk=[_unit(T[42:46]), _unit(T[46:50])],
            pk3=[_unit(T[50:53]), _unit(T[53:56])],
            four=[_unit(T[56:60]), _unit(T[60:64])])
        pos = {}
        for s in _unit(T[0:2]):
            pos[s] = "G"
        for i in range(4):
            row = T[2 + 5 * i:7 + 5 * i]
            for s, lab in zip(row, ("LD", "RD", "LW", "C", "RW")):
                if s != 255:
                    pos.setdefault(s, lab)
        for r in tr:
            r["team"] = ti
            r["pos"] = pos.get(r["slot"], "G" if r["slot"] in (0, 1) else "")
    for ti, tr in enumerate(teams):
        for r in tr:
            r.setdefault("team", ti); r.setdefault("pos", "G" if r["slot"] in (0, 1) else "")
            g["rows"].append(r)
    return g


def _row_out(r):
    toi = r["toi_m"] * 60 + r["toi_s"]; is_g = r["pos"] == "G"
    vals = dict(team=r["team"], pid=r["pid"], jersey=r["jersey"], slot=r["slot"], pos=r["pos"], g=r["g"], a=r["a"],
                plus=r["plus"], minus=r["minus"], pim=r["pim"], att=r["att"], sog=r["sog"], toi=toi,
                ppt=r["ppt_m"] * 60 + r["ppt_s"], pkt=r["pkt_m"] * 60 + r["pkt_s"], shf=r["shf"], ht=r["ht"],
                sb=0 if is_g else r["sb"], ta=r["ta"], gv=r["gv"], fot=r["fot"], fow=r["fow"], pen=r["pen"],
                con=r["con"], rat=r["rat"], ga=r["ga"] if is_g else 0, sv=r["sb"] if is_g else 0)
    return [vals[k] for k in ROW_FIELDS]


# ----------------------------------------------------------------------------------------- roster snapshot (B)
def _valid_first_set(B, F):
    vals = [_u16(B, F + 2 * i) for i in range(25)]
    good = sum(1 for v in vals if 120 <= v <= 500 and (v - 100) % 20 == 0)
    return good >= 20


def _snapshot(B, anchor, goalie):
    """Visible attributes from a player's block, or None. Reads only allow-listed offsets."""
    F = anchor + 96
    if not _valid_first_set(B, F):
        return None
    vals = {}
    for k, o in _FIRST.items():
        vals[k] = _attr(_u16(B, F + o))
    if goalie:
        if abs(_u16(B, F + _GOALIE_AGILITY_COPY) - _u16(B, F + _FIRST["Agility"])) > 40:
            return None
        for k, o in _GOALIE_TECH.items():
            vals[k] = _attr(_u16(B, F + o))
        vals["Creativity"] = 1                       # the game gives every goalie Creativity 1 (no stored value)
        order = GOALIE_ATTRS
    else:
        t = F + _SKATER_TECH_START
        bal = _u16(B, F + _FIRST["Balance"])
        if _u16(B, t + _SKATER_BALANCE_COPY) != bal:
            t = None
            for cand in range(F + 120, F + 260):                 # the technical block can shift by a few bytes
                if _u16(B, cand + _SKATER_BALANCE_COPY) == bal and _attr(_u16(B, cand)) and _attr(_u16(B, cand + 22)):
                    t = cand; break
            if t is None:
                return None
        for k, o in _SKATER_TECH.items():
            vals[k] = _attr(_u16(B, t + o))
        order = SKATER_ATTRS
    return [vals.get(k) for k in order]


def parse_roster_record(B, rows):
    """Record B -> competition name, trophy, team names and each dressed player's name + visible attributes."""
    info = dict(comp=None, trophy=None, teams=[None, None], players={})
    strs = _strings(B, 20, min(len(B), 700))
    if strs:
        info["comp"] = strs[0][1]
        if len(strs) > 1 and strs[1][0] - strs[0][0] < 200 and " " in strs[1][1] and strs[1][1][0].isupper():
            info["trophy"] = strs[1][1]
    trip = []
    allstr = _strings(B, 20, len(B), max_len=60)
    for i in range(len(allstr) - 2):
        a, b_, c = allstr[i][1], allstr[i + 1][1], allstr[i + 2][1]
        if re.fullmatch(r"[A-Z0-9]{2,4}", c) and len(a) >= len(b_) >= 2 and a not in (info["comp"], info["trophy"]):
            if not trip or trip[-1]["name"] != a:
                trip.append(dict(name=a, short=b_, abbr=c))
        if len(trip) == 2:
            break
    for i, t in enumerate(trip[:2]):
        info["teams"][i] = t
    for r in rows:
        key = struct.pack("<II", r["pid"], r["n"])
        k = B.find(key)
        if k < 0 or B[k + 8:k + 14] != b"\xff" * 6:
            continue
        last, o = _string_before(B, k)
        first, _ = _string_before(B, o) if last else (None, o)
        snap = _snapshot(B, k, r["pos"] == "G")
        info["players"][r["pid"]] = dict(name=" ".join(x for x in (first, last) if x), snap=snap,
                                         goalie=r["pos"] == "G")
    return info


# ----------------------------------------------------------------------------------------------- clubs (DB)
def parse_clubs(db):
    """Club table from the database section: {id: {name, short, abbr}}. Reads names only."""
    clubs = {}; recs = []
    pat = re.compile(rb"[\x00-\xff]{2}[\x00-\xff][\x00\x07][\x01-\x3c]\x00\x00\x00")
    for m in pat.finditer(db):
        o = m.start(); yr = struct.unpack("<H", db[o + 2:o + 4])[0]
        day = struct.unpack("<H", db[o:o + 2])[0]
        if not (1850 <= yr <= 2100 or (yr == 0 and 0 < day <= 10000)):     # year 0 = no founding date stored
            continue
        n1, p = _ustr(db, o + 4, max_len=60)
        if not n1:
            continue
        n2, p = _ustr(db, p, max_len=60)
        if n2 is None:
            continue
        n3, p = _ustr(db, p, max_len=6)
        if n3 is None or not 1 <= len(n3) <= 5:
            continue
        n4, p = _ustr(db, p, allow_empty=True, max_len=60)
        if n4 is None or p + 16 > len(db):
            continue
        f = struct.unpack("<I", db[p + 12:p + 16])[0]
        recs.append((f, n1, n2, n3))
    # the id field (= id + 1) rises through the table; the few records that break the run use another layout
    ok = [False] * len(recs); last = 0
    for i, (f, n1, n2, n3) in enumerate(recs):
        if last < f <= last + 500:
            ok[i] = True; last = f
            clubs[f - 1] = dict(name=n1, short=n2, abbr=n3)
    # a record with another layout sitting alone between two neighbours whose ids differ by 2 takes the id between
    for i in range(1, len(recs) - 1):
        if not ok[i] and ok[i - 1] and ok[i + 1] and recs[i + 1][0] - recs[i - 1][0] == 2:
            f, n1, n2, n3 = recs[i]
            clubs.setdefault(recs[i - 1][0], dict(name=n1, short=n2, abbr=n3))
    return clubs


# ------------------------------------------------------------------------------------------------- injuries
def parse_injury_types(db):
    """The game's injury catalogue (database): index -> name. 89 types in EHM 1 (ACL sprain ... virus)."""
    start = db.find("ACL sprain".encode("utf-16le"))
    if start < 8:
        return []
    o = start - 8; names = []
    while len(names) < 200:
        n = struct.unpack("<I", db[o + 4:o + 8])[0]
        nm = db[o + 8:o + 8 + 2 * n].decode("utf-16le", "replace") if 1 <= n <= 40 else ""
        if not (nm and nm.isascii() and nm.isprintable() and nm[0].isalpha()):
            nm = "MCL sprain" if len(names) == 1 else None      # the second entry's length field is unusual
        if nm is None:
            break
        names.append(nm)
        p, nxt = o + 8 + 2 * max(n, 0), None
        for k in range(p, p + 80):
            m = struct.unpack("<I", db[k + 4:k + 8])[0]
            if 1 <= m <= 40:
                t = db[k + 8:k + 8 + 2 * m].decode("utf-16le", "replace")
                if t.isprintable() and t[0].isalpha():
                    nxt = k; break
        if nxt is None:
            break
        o = nxt
        if names[-1] == "virus":                             # last injury; currencies follow
            break
    return names


def parse_injuries(status, history, game_day):
    """injury_manager.dat + injury_history.tmp -> {player id: {"now": [type, date, days_left] or None,
    "past": [[date, type], ...]}}. Row = player id (44 bytes): +12 index of his latest injury in the
    current list, +24 / +28 first / last past injury in the history (52-byte records linked by +48)."""
    rows = None
    for r in range(1000, len(status) // 44):                  # the 44-byte table is followed by a count + records
        c = struct.unpack("<I", status[r * 44:r * 44 + 4])[0]
        q = r * 44 + 4
        if 0 < c < 200000 and q + c * 52 <= len(status) and status[q + 4:q + 8] == b"\x1f\x00\x6c\x07" \
                and struct.unpack("<I", status[q:q + 4])[0] < 200:
            rows, cur, ncur = r, status[q:q + c * 52], c
            break
    if rows is None:
        return {}
    out = {}
    def rec_date(rec):
        d, y = struct.unpack("<HH", rec[36:40])
        return game_date(y, d) if 1900 < y < 2200 and d < 366 else None
    for pid in range(rows):
        row = status[pid * 44:pid * 44 + 44]
        a = struct.unpack("<I", row[24:28])[0]
        past = []; k = 0
        while a != 0xFFFFFFFF and a + 52 <= len(history) and k < 300:
            rec = history[a:a + 52]; t = struct.unpack("<I", rec[:4])[0]; dt = rec_date(rec)
            if dt and t < 200:
                past.append([dt, t])
            a = struct.unpack("<I", rec[48:52])[0]; k += 1
        now = None
        i = struct.unpack("<H", row[12:14])[0]
        if i < ncur:
            rec = cur[i * 52:i * 52 + 52]; t = struct.unpack("<I", rec[:4])[0]; dt = rec_date(rec)
            left = struct.unpack("<h", rec[48:50])[0]
            if dt and t < 200 and left > 0 and game_day and dt <= game_day and \
                    (_dt.date.fromisoformat(game_day) - _dt.date.fromisoformat(dt)).days < 400:
                now = [t, dt, left]
        if past or now:
            out[pid] = {"now": now, "past": sorted(past)}
    return out


# ----------------------------------------------------------------------------------------- all players (DB)
ATTR_STEP = 5            # base attributes are rounded to this step on the game's 1-100 scale (never finer)
_DB_ATTR = {"Acceleration": 8, "Aggression": 10, "Agility": 11, "Anticipation": 12, "Balance": 13, "Blocker": 14,
            "Bravery": 15, "Checking": 16, "Deflections": 19, "Deking": 20, "Faceoffs": 22, "Flair": 23, "Glove": 25,
            "Hitting": 26, "Influence": 29, "Off The Puck": 30, "Speed": 33, "Passing": 34, "Pokecheck": 36,
            "Positioning": 37, "Rebound Control": 38, "Recovery": 39, "Reflexes": 40, "Slapshot": 41, "Stamina": 42,
            "Stickhandling": 43, "Strength": 44, "Teamwork": 45, "Creativity": 47, "Work Rate": 48, "Wristshot": 49}
POSITIONS = ["G", "LD", "RD", "LW", "C", "RW"]


def _name_tables(db):
    """First-name and surname tables: entries of u32 index, u32 code, u32 length, UTF-16 name, 7 bytes."""
    ents = []; k = 0
    pat = re.compile(rb"[\x01-\x28]\x00\x00\x00[\x00-\xff][\x00-\x05]")
    for m in pat.finditer(db):
        k = m.start() - 8
        if k < 0:
            continue
        idx, code, L = struct.unpack("<III", db[k:k + 12])
        if not (idx < 400000 and 0 < code < 10_000_000):
            continue
        try:
            nm = db[k + 12:k + 12 + 2 * L].decode("utf-16le")
        except UnicodeDecodeError:
            continue
        if nm.isprintable() and len(nm) == L and (nm[0].isalpha() or nm[0] == "'"):
            ents.append((k, idx, nm))
    tables = []; cur = []
    for e in ents:
        if cur and e[0] - cur[-1][0] > 200:
            tables.append(cur); cur = []
        cur.append(e)
    tables.append(cur)
    tables = sorted((t for t in tables if len(t) > 3000), key=len)
    if len(tables) < 2:
        return {}, {}
    # the surname table is the largest; first names the next largest
    sur = {i: nm for _, i, nm in tables[-1]}; first = {i: nm for _, i, nm in tables[-2]}
    return first, sur


def _nations(db):
    """Nation table near the start of the database: name, short name, adjective; id stored as id + 1."""
    out = {}; k = 0
    while k < 400000:
        a, p = _ustr(db, k, max_len=40)
        if a and a[0].isupper():
            b, p2 = _ustr(db, p, max_len=40)
            c, p3 = _ustr(db, p2, max_len=40) if b else (None, p2)
            if b and c and len(c) >= 4 and p3 + 17 <= len(db):
                nid = struct.unpack("<I", db[p3 + 13:p3 + 17])[0] - 1
                if 0 <= nid < 1000 and nid not in out:
                    out[nid] = dict(name=a, adjective=c)
                k = p3; continue
        k += 1
    return out


def _cities(db, nations):
    """City table: records of u32, f32 lat, f32 lon, i32 region, i32 nation, i32 length, UTF-16 name, 6 bytes.
    A person's birthplace is the city's position in this table. Returns [(name, nation abbreviation or name)]."""
    def rec(o):
        if o + 24 > len(db):
            return None
        _a, lat, lon, _reg, nat, L = struct.unpack("<Iffiii", db[o:o + 24])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 < L < 80 and 0 <= nat < 400):
            return None
        try:
            nm = db[o + 24:o + 24 + 2 * L].decode("utf-16le")
        except UnicodeDecodeError:
            return None
        return (nm, nat, o + 24 + 2 * L + 6)
    start = None
    for o in range(0, min(len(db), 3_000_000)):
        if db[o + 21:o + 24] != b"\x00\x00\x00" or not 0 < db[o + 20] < 80:
            continue
        r = rec(o)
        if not r or not r[0][:1].isalpha():
            continue
        n = 0; q = o
        while r and n < 200:
            q = r[2]; r = rec(q); n += 1
        if n >= 200:
            start = o; break
    out = []
    o = start
    while o is not None:
        r = rec(o)
        if not r:
            break
        nat = nations.get(r[1])
        out.append((r[0], nat["name"] if nat else ""))
        o = r[2]
    return out


def _relationship_table(db):
    """Per-person table of 52-byte rows: u32 person id, then 12 slots (-1 = empty): favourite clubs (3),
    disliked clubs (3), favourite people (3), disliked people (3). Returns {person id: (12 slots)}."""
    import numpy as np
    best = None
    for al in range(4):
        v = np.frombuffer(db[al:al + (len(db) - al) // 4 * 4], dtype=np.uint32)
        n = len(v) - 13
        slot_ok = (v == 0xFFFFFFFF) | (v < 400000)
        row_ok = v[:n] < 400000
        for j in range(1, 13):
            row_ok &= slot_ok[j:n + j]
        # a real row has at least one empty slot or a small id; plain zero runs are not rows
        good = row_ok[:n - 13] & row_ok[13:n] & ((v[1:n - 12] == 0xFFFFFFFF) | (v[12:n - 1] == 0xFFFFFFFF))
        for r in range(13):
            g = good[r::13].astype(np.int8)
            if not g.any():
                continue
            d = np.diff(np.concatenate(([0], g, [0])))
            starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
            k = int(np.argmax(ends - starts))
            if best is None or ends[k] - starts[k] > best[0]:
                best = (int(ends[k] - starts[k]), al + 4 * (r + 13 * int(starts[k])))
    out = {}
    if not best or best[0] < 2000:
        return out

    def valid(o):
        if o < 0 or o + 52 > len(db):
            return None
        row = struct.unpack("<13I", db[o:o + 52])
        return row if row[0] < 400000 and all(x == 0xFFFFFFFF or x < 400000 for x in row[1:]) else None
    o = best[1]
    while valid(o - 52):                    # walk back to the first row, then read to the last
        o -= 52
    while True:
        row = valid(o)
        if not row:
            break
        if row[0] and any(x != 0xFFFFFFFF for x in row[1:]):
            out.setdefault(row[0], row[1:])
        o += 52
    return out


def _contract_terms(contracts, at, weekly):
    """One contract's public terms (the player's Contract screen): two-way clause, minor-league wage %, date signed,
    expiry, and the yearly wage for each season (slot 0 = the season it was signed in; seasons end June 30)."""
    try:
        two_way = contracts[at + 204] == 1
        pct = contracts[at + 207]
        sd, sy = struct.unpack("<HH", contracts[at + 208:at + 212])
        ed, ey = struct.unpack("<HH", contracts[at + 213:at + 217])
        if not (1900 < sy < 2200 and sd < 366 and 1900 < ey < 2200 and ed < 366):
            return None
        signed = game_date(sy, sd); expires = game_date(ey, ed)
        first = sy if signed[5:] >= "07-01" else sy - 1               # the season the deal was signed in
        wages = []
        for k, w in enumerate(weekly):
            if w and first + k < ey:                                   # nothing after the contract ends
                y = w * 52
                wages.append([first + k, int(round(y / 1000.0)) * 1000 if y >= 100000 else int(round(y / 10.0)) * 10])
        status = contracts[at + 251] if at + 251 < len(contracts) else 0
        bonuses = []
        for k in range(6):                                              # one slot per bonus type, in the game's order
            o = at + 68 + 8 * k
            amt = struct.unpack("<I", contracts[o + 4:o + 8])[0]
            if 0 < amt < 50_000_000:
                bonuses.append([k, contracts[o], amt])                  # [slot, threshold, amount]
        return dict(two_way=two_way, minor_pct=pct if two_way else None, signed=signed, expires=expires, wages=wages,
                    status=status if 1 <= status <= 7 else None, bonuses=bonuses)
    except Exception:
        return None


def parse_people(db, contracts=None, numbers=None):
    """Every player in the database: identity, club, contract, size, positions and visible attributes.
    Reads only allow-listed fields. Returns {player id: {...}}."""
    import numpy as np
    first, sur = _name_tables(db)
    nations = _nations(db)
    try:
        cities = _cities(db, nations)
    except Exception:
        cities = []
    b = np.frombuffer(db, dtype=np.uint8); n = len(b) - 80
    # player records: 6 position bytes (1-20, one is 20) then attributes 1-100; internal number 23 bytes before
    ok = np.ones(n, bool); mx = np.zeros(n, np.uint8)
    for i in range(6):
        s_ = b[i:i + n]; ok &= (s_ >= 1) & (s_ <= 20); mx = np.maximum(mx, s_)
    ok &= mx == 20
    for off in range(8, 50):
        s_ = b[off:off + n]; ok &= (s_ >= 1) & (s_ <= 100)
    by_n = {}
    for o in np.nonzero(ok)[0]:
        o = int(o)
        if o >= 23:
            nn = struct.unpack("<i", db[o - 23:o - 19])[0]
            if 0 <= nn < 1_000_000:
                by_n.setdefault(nn, o)
    # person records: the two name references sit just before the birth date
    yr = b[2:n + 2].astype(np.uint16) | (b[3:n + 3].astype(np.uint16) << 8)
    dy = b[0:n].astype(np.uint16) | (b[1:n + 1].astype(np.uint16) << 8)
    cand = np.nonzero((yr >= 1940) & (yr <= 2100) & (dy < 366))[0]
    wage = {}; caphit = {}; cterms = {}
    if contracts:
        # contract records: u32 player id, u32 club id, two u32 fields, then the weekly wage (one u32 per season)
        v = np.frombuffer(contracts[:len(contracts) // 4 * 4], dtype=np.uint32)
        m = len(v) - 5
        sel = np.nonzero((v[:m] > 0) & (v[:m] < 400000) & (v[1:m + 1] < 100000) &
                         (v[4:m + 4] > 0) & (v[4:m + 4] < 2_000_000))[0]
        for i in sel:
            wage.setdefault((int(v[i]), int(v[i + 1])), int(v[i + 4]))
            ch = int(v[i + 15]) if i + 15 < len(v) else 0          # weekly cap hit (the game's Salary Cap Chart)
            if 0 < ch < 2_000_000:
                caphit.setdefault((int(v[i]), int(v[i + 1])), ch)
            key_ = (int(v[i]), int(v[i + 1]))
            if key_ not in cterms:
                cterms[key_] = _contract_terms(contracts, int(i) * 4, [int(x) for x in v[i + 4:i + 14]])
    out = {}; everyone = {}
    for h in cand:
        h = int(h)
        if h < 80:
            continue
        f, l = struct.unpack("<II", db[h - 8:h])
        if f not in first or l not in sur:
            continue
        pid = struct.unpack("<I", db[h - 72:h - 68])[0]
        if not 0 < pid < 400000 or pid in out:
            continue
        everyone.setdefault(pid, f"{first[f]} {sur[l]}")
        nn = struct.unpack("<i", db[h - 44:h - 40])[0]
        o = by_n.get(nn) if nn >= 0 else None
        if o is None:
            continue                                   # staff and others without a player record
        club, club_c = struct.unpack("<II", db[h - 28:h - 20])
        d, y = struct.unpack("<HH", db[h:h + 4]); ed, ey = struct.unpack("<HH", db[h + 20:h + 24])
        nat = nations.get(struct.unpack("<I", db[h - 52:h - 48])[0])
        rec = dict(name=f"{first[f]} {sur[l]}", dob=game_date(y, d),
                   club=None if club == 0xFFFFFFFF else club, contracted=None if club_c == 0xFFFFFFFF else club_c,
                   contract_end=game_date(ey, ed) if 1900 < ey < 2200 and ed < 366 else None,
                   nation=nat["name"] if nat else None, nationality=nat["adjective"] if nat else None,
                   height_cm=db[o - 6] or None, weight_kg=db[o - 5] or None,
                   shoots="L" if db[o - 1] == 1 else "R",
                   positions={POSITIONS[i]: db[o + i] for i in range(6)})
        ci = struct.unpack("<I", db[h - 12:h - 8])[0]
        if ci < len(cities):
            rec["born_in"] = f"{cities[ci][0]}, {cities[ci][1]}" if cities[ci][1] else cities[ci][0]
        det = db[h + 42]
        vals = {k: db[o + off] for k, off in _DB_ATTR.items()}
        vals["Determination"] = det * 5 if 1 <= det <= 20 else 5
        rec["goalie"] = rec["positions"]["G"] >= 15
        # the game's 1-20 scale (one step = 5 on the database's 1-100 scale), in the same order as the snapshots
        names = GOALIE_ATTRS if rec["goalie"] else SKATER_ATTRS
        rec["attrs"] = [min(20, max(1, int(round(vals[k] / ATTR_STEP)))) for k in names]
        cw = (wage.get((pid, club_c)) if club_c != 0xFFFFFFFF else None) or (wage.get((pid, club)) if club != 0xFFFFFFFF else None)
        yearly = cw * 52 if cw else 0
        rec["salary"] = (int(round(yearly / 1000.0)) * 1000 if yearly >= 100000 else int(round(yearly / 10.0)) * 10) or None
        ck = (caphit.get((pid, club_c)) if club_c != 0xFFFFFFFF else None) or (caphit.get((pid, club)) if club != 0xFFFFFFFF else None)
        if ck:
            rec["cap_hit"] = ck * 52
        ct = (cterms.get((pid, club_c)) if club_c != 0xFFFFFFFF else None) or (cterms.get((pid, club)) if club != 0xFFFFFFFF else None)
        if ct:
            rec["contract"] = ct
        out[pid] = rec
        if numbers is not None:
            numbers[pid] = nn
    try:
        rel = _relationship_table(db)
    except Exception:
        rel = {}
    for pid, rec in out.items():
        r = rel.get(pid)
        if not r:
            continue
        def ppl(ids):
            return [[everyone[x], x in out] for x in ids if x != 0xFFFFFFFF and x in everyone]
        clubs_ = lambda ids: [x for x in ids if x != 0xFFFFFFFF]
        likes = dict(fav_clubs=clubs_(r[0:3]), bad_clubs=clubs_(r[3:6]), fav_people=ppl(r[6:9]), bad_people=ppl(r[9:12]))
        if any(likes.values()):
            rec["likes"] = likes
    return out


_RIGHTS_MARK = b"\x01\x1f\x00\x6c\x07"


def parse_rights(d, player_ids, club_ids):
    """Who holds each player's NHL signing rights, from player_rights_manager.dat: {pid: [club, kind]}.
    Pro record:    <pid u32><01 00 00 00><00 00 00 00><club u32>.
    Junior record: <pid u32><02 00 00 00><league u32><jr-club u32><01 1f 00 6c 07><00*7><club u32>."""
    out = {}
    u32 = lambda o: struct.unpack_from("<I", d, o)[0]
    for m in re.finditer(rb"(?s)\x01\x00\x00\x00\x00\x00\x00\x00", d):
        o = m.start()
        if o < 4 or o + 12 > len(d):
            continue
        pid, club = u32(o - 4), u32(o + 8)
        if pid in player_ids and club in club_ids:
            out.setdefault(pid, [club, "pro"])
    for m in re.finditer(rb"(?s)\x02\x00\x00\x00[\x40-\x60]\x00\x00\x00", d):
        o = m.start()
        if o < 4 or o + 28 > len(d) or d[o + 12:o + 17] != _RIGHTS_MARK:
            continue
        pid, club = u32(o - 4), u32(o + 24)
        if pid in player_ids and club in club_ids:
            out.setdefault(pid, [club, "junior"])
    return out


STAFF_JOBS = {1: "Chairman", 2: "General Manager", 3: "President", 4: "Director Of Personnel", 5: "Manager",
              6: "Assistant GM", 7: "Head Coach", 8: "Assistant Coach", 9: "Scout", 10: "Physio"}


def parse_staff(db, contracts, clubs_wanted):
    """Club staff (people with no player record): name, birth date, nationality, club, job, contract end and
    salary. Visible on the game's Personnel screen. No staff attributes or reputation are read."""
    import numpy as np
    first, sur = _name_tables(db)
    nations = _nations(db)
    b = np.frombuffer(db, dtype=np.uint8); n = len(b) - 80
    yr = b[2:n + 2].astype(np.uint16) | (b[3:n + 3].astype(np.uint16) << 8)
    dy = b[0:n].astype(np.uint16) | (b[1:n + 1].astype(np.uint16) << 8)
    cand = np.nonzero((yr >= 1900) & (yr <= 2100) & (dy < 366))[0]
    wage = {}
    if contracts:
        v = np.frombuffer(contracts[:len(contracts) // 4 * 4], dtype=np.uint32)
        m = len(v) - 5
        sel = np.nonzero((v[:m] > 0) & (v[:m] < 400000) & (v[1:m + 1] < 100000) & (v[2:m + 2] == 0) &
                         (v[4:m + 4] > 0) & (v[4:m + 4] < 2_000_000))[0]
        for i in sel:
            wage.setdefault((int(v[i]), int(v[i + 1])), int(v[i + 4]))
    out = {}
    for h in cand:
        h = int(h)
        if h < 80:
            continue
        f, l = struct.unpack("<II", db[h - 8:h])
        if f not in first or l not in sur:
            continue
        if struct.unpack("<i", db[h - 44:h - 40])[0] != -1:
            continue                                     # players
        pid = struct.unpack("<I", db[h - 72:h - 68])[0]
        club_c = struct.unpack("<I", db[h - 24:h - 20])[0]
        job = db[h + 39]
        if not 0 < pid < 400000 or pid in out or club_c not in clubs_wanted or job not in STAFF_JOBS:
            continue
        d, y = struct.unpack("<HH", db[h:h + 4]); ed, ey = struct.unpack("<HH", db[h + 20:h + 24])
        nat = nations.get(struct.unpack("<I", db[h - 52:h - 48])[0])
        w = wage.get((pid, club_c))
        yearly = w * 52 if w else 0
        out[pid] = dict(name=f"{first[f]} {sur[l]}", dob=game_date(y, d), club=club_c, job=STAFF_JOBS[job],
                        nation=nat["name"] if nat else None,
                        contract_end=game_date(ey, ed) if w and 1900 < ey < 2200 and ed < 366 else None,
                        salary=(int(round(yearly / 1000.0)) * 1000 if yearly >= 100000 else
                                int(round(yearly / 10.0)) * 10) or None)
    # head scout: the club record lists its key staff in order (chairman, president, director, -, GM,
    # assistant GM, head coach, head scout); find it from the head coach and take the next slot
    by_club = {}
    for pid, S in out.items():
        by_club.setdefault(S["club"], {}).setdefault(S["job"], []).append(pid)
    for cid, jobs in by_club.items():
        scouts = set(jobs.get("Scout", []))
        for hc in jobs.get("Head Coach", []):
            k = struct.pack("<I", hc); o = db.find(k)
            while o != -1:
                nxt = struct.unpack("<I", db[o + 4:o + 8])[0] if o + 8 <= len(db) else None
                prev = struct.unpack("<I", db[o - 4:o])[0] if o >= 4 else None
                if nxt in scouts and (prev in out and out[prev]["club"] == cid or prev == 0xFFFFFFFF):
                    out[nxt]["job"] = "Head Scout"; break
                o = db.find(k, o + 1)
    return out


# --------------------------------------------------------------------------------------------- moves
MOVE_TYPES = {0: "signed", 2: "moved", 3: "contract ended", 4: "signed from", 6: "claimed", 7: "traded", 9: "joined"}
_MOVE_TAIL = re.compile(rb"(?=\x00\x00\x00\x00\xff\xff\xff\xff\xff\xff\xff\xff)")


def parse_moves(sv, first=None, sur=None, picks_out=None):
    """Signings, trades and contract ends: {player id: [[date, type, to club, from club, fee, deal, name], ...]} from
    the yearly transfer files (past seasons) and the transfer manager (this season).
    A 48-byte record: +0 player id, +4 first-name ref, +8 surname ref, +12 to club, +16 from club, +20 fee,
    +24 type, +25 day, +27 year, +32 deal, +36 flag, +40 / +44 a traded draft pick (original club, year << 11 | round).
    Every offset is tested for a valid record (known type, real date, a real name - or a valid traded pick), so no
    record is lost to what its last bytes hold. picks_out (a list) receives the traded picks:
    [date, deal, to club, from club, original club, draft year, round]."""
    import numpy as np
    names = [n for n in sv.sections if re.match(r"transfers_\d{4}\.tmp$", n)] + \
            [n for n in ("transfer_manager.dat",) if n in sv.sections]
    first = first or {}; sur = sur or {}
    seen = set(); out = {}; pseen = set()
    types = np.zeros(256, bool)
    for t in MOVE_TYPES:
        types[t] = True
    for nm in names:
        d = sv.read(nm)
        if len(d) < 48:
            continue
        b = np.frombuffer(d, dtype=np.uint8); n = len(b) - 47
        yr = b[27:27 + n].astype(np.uint16) | (b[28:28 + n].astype(np.uint16) << 8)
        day = b[25:25 + n].astype(np.uint16) | (b[26:26 + n].astype(np.uint16) << 8)
        cand = np.nonzero(types[b[24:24 + n]] & (yr >= 1990) & (yr <= 2200) & (day < 366))[0]
        for o in cand:
            o = int(o)
            pid, fn, sn, a, bb, fee = struct.unpack("<6I", d[o:o + 24])
            deal, flag, porig, pcode = struct.unpack("<4I", d[o + 32:o + 48])
            t = d[o + 24]; dy, y = struct.unpack("<HH", d[o + 25:o + 29])
            to = None if a == 0xFFFFFFFF else a; fr = None if bb == 0xFFFFFFFF else bb
            if to is None and fr is None:
                continue
            if pid == 0xFFFFFFFF:                       # a traded draft pick
                if t == 7 and porig != 0xFFFFFFFF and 1990 <= (pcode >> 11) <= 2200 and 1 <= (pcode & 0xFF) <= 20 \
                        and picks_out is not None:
                    rec = (game_date(y, dy), deal if deal != 0xFFFFFFFF else None, to, fr, porig, pcode >> 11, pcode & 0xFF)
                    if rec not in pseen:
                        pseen.add(rec); picks_out.append(list(rec))
                continue
            if not 0 < pid < 400000 or fn not in first or sn not in sur:
                continue
            key = (pid, y, dy, t, to, fr)
            if key in seen:
                continue
            seen.add(key)
            out.setdefault(pid, []).append([game_date(y, dy), t, to, fr, fee if 0 < fee < 0xFFFFFFFF else 0,
                                            deal if deal != 0xFFFFFFFF else None, f"{first[fn]} {sur[sn]}".strip()])
    for v in out.values():
        v.sort()
    if picks_out is not None:
        picks_out.sort()
    return out


# --------------------------------------------------------------------------------------------- awards
# past_year_awards.tmp holds one 68-byte block per award per season: +0 u16 season-end year (+2 flags),
# then 3 x 20 bytes (first-name ref, surname ref, person id, value, club) - winner first - and +64 the offset of
# the same award's next season. Each award is one chain, which starts with the real history in the database,
# so an award is named by the first season it was handed out (placeholder 1900 entries skipped).
AWARD_FIRST_SEASON = {1924: "Hart Trophy", 1925: "Lady Byng Trophy", 1927: "Vezina Trophy", 1933: "Calder Trophy",
                      1948: "Art Ross Trophy", 1954: "Norris Trophy", 1965: "Conn Smythe Trophy",
                      1968: "Masterton Trophy", 1971: "Ted Lindsay Award", 1974: "Jack Adams Award",
                      1978: "Selke Trophy", 1982: "Jennings Trophy", 1988: "King Clancy Trophy",
                      1999: "Rocket Richard Trophy", 2007: "Mark Messier Leadership Award",
                      2010: "GM of the Year"}


def parse_awards(d, first=None, sur=None):
    """past_year_awards.tmp -> [[season-end year, award, [[name, person id, club, value], ...]], ...] for the
    NHL awards (winner first). Names come from the name refs, so a recycled person id never mislabels a winner."""
    first = first or {}; sur = sur or {}
    blk = {}
    for p in range(0, len(d) - 67, 4):
        if p % 68:
            continue
        y = struct.unpack_from("<H", d, p)[0]
        if not 1900 <= y <= 2200:
            continue
        blk[p] = (y, struct.unpack_from("<I", d, p + 64)[0])
    pointed = {v[1] for v in blk.values() if v[1] in blk and v[1]}    # 0 = end of a chain
    out = []
    for h in sorted(blk):
        if h in pointed:
            continue
        chain = []; p = h; seen = set()
        while p in blk and p not in seen:
            seen.add(p); chain.append(p); p = blk[p][1] or -1
        real = [blk[q][0] for q in chain if blk[q][0] > 1900]
        name = AWARD_FIRST_SEASON.get(real[0]) if len(chain) >= 15 and real else None
        if not name:
            continue
        for q in chain:
            y = blk[q][0]
            if y <= 1900:
                continue
            noms = []
            for k in range(3):
                fn, sn, pid, val, club = struct.unpack_from("<IIIiI", d, q + 4 + 20 * k)
                if sn not in sur:
                    continue
                noms.append([f"{first.get(fn, '')} {sur[sn]}".strip(), None if pid == 0xFFFFFFFF else pid,
                             None if club == 0xFFFFFFFF else club, val])
            if noms:
                out.append([y, name, noms])
    out.sort()
    return out


def parse_allstar_teams(d, first=None, sur=None):
    """past_team_awards.tmp -> the season all-star teams: [[season-end year, kind flag, [[name, person id, club,
    average rating], ...]], ...]. A team is six 24-byte entries (person id, first-name ref, surname ref, club, -,
    float average rating) followed by a 16-byte footer (ffff, start year, -, ffff, end year, -, count, kind flag, -).
    For NHL clubs the flag is 255 = First All-Star Team, 0 = Second, 5 = All-Rookie (the ratings match each player's
    own regular-season Av R)."""
    first = first or {}; sur = sur or {}
    out = []; cur = []; o = 0
    while o + 16 <= len(d):
        if d[o:o + 2] == b"\xff\xff" and d[o + 5:o + 7] == b"\xff\xff":
            y2 = struct.unpack_from("<H", d, o + 7)[0]
            if cur and 1900 < y2 < 2200:
                out.append([y2, d[o + 11], cur])
            cur = []; o += 16
            continue
        if o + 24 > len(d):
            break
        pid, fn, sn, club = struct.unpack_from("<IIII", d, o)
        avr = struct.unpack_from("<f", d, o + 20)[0]
        if sn in sur and 0 < avr < 11:
            cur.append([f"{first.get(fn, '')} {sur[sn]}".strip(), None if pid == 0xFFFFFFFF else pid,
                        None if club == 0xFFFFFFFF else club, round(avr, 2)])
            o += 24
        else:
            o += 4
    return out


def parse_hall_of_fame(d, first=None, sur=None):
    """hof_entries.tmp -> inductees, 84-byte records: +0 person id, +4 first-name ref, +8 surname ref, +12 nation,
    +16 birth year, +21 induction year, +24 / +26 first and last NHL season, +32 GP, G, A, PIM (u16), +40 goalie wins,
    +52 goalie shutouts. [[inducted, name, person id, born, first season, last season, GP, G, A, PIM, W, SO, goalie]].
    The career totals are the NHL regular season (Jagr's record reads 1733 GP, 766 G, 1155 A)."""
    first = first or {}; sur = sur or {}
    out = []
    for o in range(0, len(d) - 83, 84):
        pid, fn, sn = struct.unpack_from("<III", d, o)
        if sn not in sur:
            continue
        born = struct.unpack_from("<H", d, o + 16)[0]; iy = struct.unpack_from("<H", d, o + 21)[0]
        fy, ly = struct.unpack_from("<HH", d, o + 24)
        if not (1900 < born < 2200 and 1900 < iy < 2200 and 1900 < fy <= ly < 2200):
            continue
        gp, g, a, pim = struct.unpack_from("<4H", d, o + 32)
        w = struct.unpack_from("<H", d, o + 40)[0]; so = struct.unpack_from("<I", d, o + 52)[0]
        goalie = g == 0 and w > 0
        out.append([iy, f"{first.get(fn, '')} {sur[sn]}".strip(), None if pid == 0xFFFFFFFF else pid, born, fy, ly,
                    gp, 0 if goalie else g, 0 if goalie else a, 0 if goalie else pim,
                    w if goalie else 0, so if goalie and so < 1000 else 0, goalie])
    out.sort()
    return out


def parse_retiring(d, people_ids):
    """retire.dat -> players the game has set to retire: u32 count, then 20-byte entries (+0 person id, +4 club,
    +12 kind, +13 day, +15 year). Kind 0 = a veteran (or staff) retiring on that date; kind 1 = juniors aging out on
    June 30 (left out). Only players are kept: {person id: retirement date}."""
    out = {}
    if len(d) < 4:
        return out
    n = struct.unpack_from("<I", d, 0)[0]
    for i in range(min(n, (len(d) - 4) // 20)):
        o = 4 + 20 * i
        pid = struct.unpack_from("<I", d, o)[0]; kind = d[o + 12]
        day, yr = struct.unpack_from("<HH", d, o + 13)
        if kind == 0 and str(pid) in people_ids and 1900 < yr < 2200 and day < 366:
            out[str(pid)] = game_date(yr, day)
    return out


def parse_iihf_rankings(d, nations):
    """iihf_rankings.dat -> the IIHF World Ranking: [[rank, previous rank, points, nation], ...]. u32 count, then
    44-byte rows in nation order: +0 nation index, +12 float points, +16 u16 rank, +18 u16 previous rank, +20 the
    yearly points (6 x u32). Unranked nations (0 points) are left out."""
    out = []
    if len(d) < 4:
        return out
    n = struct.unpack_from("<I", d, 0)[0]
    for i in range(min(n, (len(d) - 4) // 44)):
        o = 4 + 44 * i
        idx = struct.unpack_from("<I", d, o)[0]; pts = struct.unpack_from("<f", d, o + 12)[0]
        rk, prev = struct.unpack_from("<HH", d, o + 16)
        nat = nations.get(idx)
        if pts > 0 and 0 < rk < 500 and nat:
            out.append([rk, prev if 0 < prev < 500 else None, int(round(pts)), nat["name"]])
    out.sort()
    return out


def parse_iss_rankings(d, people_ids=None):
    """draft_manager.dat -> the ISS ranking for the coming draft: [[rank, person id], ...]. The list is a run of
    12-byte records: u32 person id, u8 list flag (0 = the coming draft; other flags are later years), u16 rank,
    a 0 byte, then a u32 score. Only the order is kept - the score is never read, since it may come from
    hidden ratings. The longest flag-0 run whose ranks count up from 1 is the list."""
    best = []
    n = len(d)
    o = 0
    while o + 12 <= n:
        if d[o + 4] == 0 and d[o + 7] == 0 and struct.unpack_from("<H", d, o + 5)[0] == 1:
            run, p, want = [], o, 1
            while p + 12 <= n and d[p + 4] == 0 and d[p + 7] == 0 and struct.unpack_from("<H", d, p + 5)[0] == want:
                run.append([want, struct.unpack_from("<I", d, p)[0]]); want += 1; p += 12
            if len(run) > len(best):
                best = run
            if len(run) > 1:
                o = p
                continue
        o += 1
    if len(best) < 10:
        return []
    if people_ids is not None and sum(pid in people_ids for _r, pid in best) < 0.9 * len(best):
        return []                                    # not a list of real players: some other table
    return best


def parse_arenas(db, clubs):
    """Each club's home arena from the database: {club id: {"name", "capacity", "seated"}}.
    Arena records: u32 arena id, u32 key, u32 capacity, u32 seated capacity, u32 capacity, u32 city, u32 -,
    u32 name length, UTF-16 name. The club record holds its arena id 524 bytes before the club's full name."""
    import numpy as np
    arenas = {}
    for sh in range(4):
        v = np.frombuffer(db[sh:sh + (len(db) - sh) // 4 * 4], dtype=np.uint32); m = len(v) - 8
        sel = np.nonzero((v[:m] < 100000) & (v[1:m + 1] >= 0x100000) & (v[1:m + 1] < 0x200000) &
                         (v[2:m + 2] >= 200) & (v[2:m + 2] <= 150000) & (v[3:m + 3] <= v[2:m + 2]) &
                         (v[7:m + 7] >= 2) & (v[7:m + 7] <= 60))[0]
        for i in sel:
            o = sh + 4 * int(i); L = int(v[i + 7])
            try:
                nm = db[o + 32:o + 32 + 2 * L].decode("utf-16le")
            except UnicodeDecodeError:
                continue
            if nm.isprintable() and nm[:1].isalnum():
                arenas.setdefault(int(v[i]), dict(name=nm, capacity=int(v[i + 2]), seated=int(v[i + 3])))
    out = {}
    for cid, c in clubs.items():
        full = c.get("name") or ""
        k = full.encode("utf-16le"); o = db.find(k)
        while o != -1 and struct.unpack_from("<I", db, o - 4)[0] != len(full):
            o = db.find(k, o + 1)
        if o < 528:
            continue
        a = arenas.get(struct.unpack_from("<I", db, o - 524)[0])
        if a:
            out[cid] = a
    return out


# --------------------------------------------------------------------------------------------- drafts
_DRAFT = re.compile(rb"(?=[\x00-\xff][\x00\x01][\xc0-\xff]\x07[\x00-\xff]{4}\x3c\x00\x00\x00)")


def parse_drafts(hist):
    """Draft selections from the history section: {player id: [[year, round, pick, club, date], ...]}.
    Record: u32 year, u32 round, u32 pick (from 0) ... u16 day, u16 year, u16, u16 club, u32 60, u32 player id."""
    out = {}
    for m in _DRAFT.finditer(hist):
        k = m.start() + 12                      # the player id follows the 60 marker
        if k < 40 or k + 4 > len(hist):
            continue
        yr, rnd, pick = struct.unpack("<3I", hist[k - 40:k - 28])
        day, y2, _c, club = struct.unpack("<HHHH", hist[k - 12:k - 4])
        pid = struct.unpack("<I", hist[k:k + 4])[0]
        if not (1990 <= yr <= 2200 and y2 == yr and day < 366 and 1 <= rnd <= 30 and pick < 1000 and 0 < pid < 400000):
            continue
        rec = [yr, rnd, pick + 1, club, None]
        lst = out.setdefault(pid, [])
        if rec not in lst:
            lst.append(rec)
    for v in out.values():
        v.sort()
    return out


DRAFT_KINDS = {0: "NHL Entry Draft", 3: "OHL Priority Selection", 4: "QMJHL Draft", 5: "WHL Bantam Draft",
               6: "CHL Import Draft"}
_DB_DRAFT = re.compile(rb"(?=[\x00-\x0f]\x00\x00\x00[\x00-\xff]{3}\x00[\x00-\xff]{3}\x00\x00{8}"
                       rb"[\x00-\xff][\x07\x08][\x00-\xff][\x00-\x03][\x01-\x1e])")


_PICK = re.compile(rb"(?s)\xff\xff\xff\xff(..)(..)(..)....\x00\x00([\x01-\x0f])\xff\x00")


def parse_picks(d, clubs):
    """Future draft picks from draft_manager.dat: [original club, owner, year, round] per pick.
    20-byte records: ff*4, original club u16, owner u16, year u16, 6 bytes, round u8, ff 00, flag."""
    out = {}
    for m in _PICK.finditer(d):
        o, w, y = (struct.unpack("<H", m.group(i))[0] for i in (1, 2, 3))
        if 1990 <= y <= 2200 and o in clubs and w in clubs:
            out.setdefault((o, y, m.group(4)[0]), w)
    return [[o, w, y, r] for (o, y, r), w in sorted(out.items())]


def parse_db_drafts(db, clubs):
    """Drafts held in the database (those before the save began): 29-byte records
    u32 draft kind, u32 player id, u32 club, 8 zero bytes, u16 year, u16 pick, u8 round, u32 record id."""
    out = {}
    for m in _DB_DRAFT.finditer(db):
        o = m.start()
        t, pid, club = struct.unpack("<3I", db[o:o + 12])
        yr, pick = struct.unpack("<HH", db[o + 20:o + 24]); rnd = db[o + 24]
        if t not in DRAFT_KINDS or not (1950 <= yr <= 2200 and 1 <= pick <= 800 and 0 < pid < 400000 and club in clubs):
            continue
        rec = [yr, rnd, pick, club, DRAFT_KINDS[t]]
        lst = out.setdefault(pid, [])
        if rec not in lst:
            lst.append(rec)
    return out


def comps_named(fixtures, comp_names):
    """{competition code: most common name seen for it in the stored games}."""
    out = {}
    for code in {f["comp"] for f in fixtures}:
        names = comp_names.get(int(code), {})
        if names:
            out[code] = max(names.items(), key=lambda kv: kv[1])[0][0]
    return out


# --------------------------------------------------------------------------------------------- careers
CAREER_SCOPES = {0x08: "R", 0x10: "P", 0x20: "O", 0x30: "I"}      # regular season, playoffs, other, international
SKATER_CAREER_FIELDS = ["year", "club", "league", "scope", "gp", "g", "a", "pm", "pim", "sog", "rat", "more"]
GOALIE_CAREER_FIELDS = ["year", "club", "league", "scope", "gp", "w", "l", "t", "mins", "ga", "sv", "rat", "so"]
# 'more' (seasons since the save began): offsets in the 92-byte row, u8 unless marked u16
SKATER_MORE_FIELDS = ["ppg", "shg", "ppa", "sha", "gwg", "gt", "fg", "sb", "ht", "ta", "gv", "fot", "fow", "minors",
                      "majors", "fights", "toi_min", "ppt_min", "pkt_min", "misconducts"]
_MORE = [(46, 1), (47, 1), (48, 1), (49, 1), (50, 1), (51, 1), (52, 1), (56, 2), (58, 2), (60, 2), (62, 2), (64, 2),
         (66, 2), (70, 2), (72, 1), (78, 2), (32, 2), (36, 2), (40, 2), (73, 1)]


def parse_careers(man, hist):
    """Season-by-season career lines: {player number: [rows]}.
    player_stats_man.dat holds a 68-byte slot per player number (marker 'fe ff 00 00' at +4, first row at +36,
    last row at +40). player_stats_hist.tmp holds 92-byte rows chained by the pointer at +88:
    +0 year, +2 club, +4 competition, +6 GP (u8), +7 G (u8), +8 GA (goalies), +12 A, +14 plus, +16 minus,
    +18 W (u8), +19 L (u8), +22 sum of game ratings, +30 SOG, +32 minutes, +54 ties, +56 saves, +76 PIM;
    +84 low byte & 0x38 = scope (08 regular, 10 playoffs, 20 other, 30 international, 38 season total)."""
    import collections
    hits = collections.Counter()
    for m in re.finditer(rb"\xfe\xff\x00\x00", man):
        hits[(m.start() - 4) % 68] += 1
    if not hits:
        return {}, hist, man
    r = hits.most_common(1)[0][0]
    base = next(m.start() - 4 for m in re.finditer(rb"\xfe\xff\x00\x00", man) if (m.start() - 4) % 68 == r)
    L = len(hist)
    u16 = lambda o: hist[o] | (hist[o + 1] << 8)
    out = {}
    for n in range((len(man) - base) // 68):
        o = base + 68 * n
        if man[o + 4:o + 8] != b"\xfe\xff\x00\x00":
            continue
        head, tail = struct.unpack("<II", man[o + 36:o + 44])
        s = head; rows = []; seen = set(); now_at = None
        while 0 <= s <= L - 92 and s not in seen and 1990 <= u16(s) <= 2100 and len(seen) < 3000:
            seen.add(s)
            scope = CAREER_SCOPES.get(hist[s + 84] & 0x38)
            gp = hist[s + 6]
            if scope == "R" and (now_at is None or u16(s) >= now_at[0]):
                now_at = (u16(s), u16(s + 2), u16(s + 4))    # latest regular-season club and league
            if scope and gp:
                rows.append((s, scope))
            if s == tail:
                break
            s = struct.unpack("<I", hist[s + 88:s + 92])[0]
        # this season's lines in the main leagues: 74-byte records (the 92-byte layout without year/club/competition)
        # at 8 + 74 * index; the slot lists the regular-season record at +16 and the playoff record at +20
        for k, scope in ((16, "R"), (20, "P")):
            idx = struct.unpack("<I", man[o + k:o + k + 4])[0]
            ro = 8 + 74 * idx - 6                      # so the 92-byte offsets (+6 GP ...) apply unchanged
            if idx != 0xFFFFFFFF and 0 <= ro and ro + 80 <= len(man) and man[ro + 6]:
                rows.append((("now", ro), scope))
        if rows:
            out[n] = rows
    return out, hist, man


def career_rows(rows, hist, goalie, man=None, season=None, club=None, main_teams=()):
    """A player's season lines. For the season in progress the save keeps a running record per scope: the season so
    far at the team he plays for now (it restarts when he is traded, but a farm assignment and recall continue it).
    When he leaves a team, a snapshot of that team's stint is written to the history. So this season's history rows
    for his current team are already inside the running record and are left out; rows for other teams are separate
    stints and are kept."""
    out = []
    lines = set()
    now_scopes = {scope for s, scope in rows if isinstance(s, tuple)} if (man is not None and season is not None
                                                                           and club is not None) else set()
    u16h = lambda o: hist[o] | (hist[o + 1] << 8)
    rows = [(s, scope) for s, scope in rows
            if isinstance(s, tuple) or not (scope in now_scopes and u16h(s) == season and u16h(s + 2) == club)]
    for s, scope in rows:
        src = hist
        if isinstance(s, tuple):                           # a current-season record in the stats index
            if man is None or season is None:
                continue
            src = man; s = s[1]
            if season is None or club is None:
                continue
        u16 = lambda o, b=src: b[o] | (b[o + 1] << 8)
        hist_ = src
        if src is man:
            year, cl, lg = season, club, (0 if club in main_teams else 0xFFFF)   # this season, at his club now
        else:
            year, cl, lg = u16(s), u16(s + 2), u16(s + 4)
        rat = u16(s + 22)
        rat = None if rat == 0xFFFF else rat               # seasons from the starting database have no ratings
        if goalie:
            out.append([year, cl, lg, scope, hist_[s + 6], hist_[s + 18], hist_[s + 19], hist_[s + 54], u16(s + 32),
                        u16(s + 8), u16(s + 56), rat, hist_[s + 55]])
        else:
            more = [(hist_[s + o] if w == 1 else u16(s + o)) for o, w in _MORE] if rat is not None else None
            out.append([year, cl, lg, scope, hist_[s + 6], hist_[s + 7], u16(s + 12), u16(s + 14) - u16(s + 16),
                        u16(s + 76), u16(s + 30), rat, more])
        key = (out[-1][0], out[-1][3], tuple(out[-1][4:11]))
        if src is man and key in lines:                    # lower leagues keep this season in the history too
            out.pop()
        else:
            lines.add(key)
    return out


# --------------------------------------------------------------------------------------------- league alignment
_NHL_NAMES = {"Boston": "Atlantic", "Pittsburgh": "Metropolitan", "Chicago": "Central", "Los Angeles": "Pacific"}


def _components(teams, linked):
    seen = set(); out = []
    for t in teams:
        if t in seen:
            continue
        grp = []; todo = [t]; seen.add(t)
        while todo:
            x = todo.pop(); grp.append(x)
            for y in teams:
                if y not in seen and linked(x, y):
                    seen.add(y); todo.append(y)
        out.append(sorted(grp))
    return out


def alignment(fixtures, code, season, club_names):
    """Conferences and divisions worked out from the schedule: division rivals meet most often, conference rivals
    more often than teams in the other conference. Returns [{name, divisions: [{name, teams}]}] or None."""
    import collections
    pair = collections.Counter(frozenset((f["home"], f["away"])) for f in fixtures
                               if f["comp"] == code and f["season"] == season)
    teams = sorted({c for p in pair for c in p})
    if len(teams) < 6 or 2 * sum(pair.values()) < 20 * len(teams):
        return None
    levels = sorted(set(pair.values()))
    if len(levels) < 2:
        return None
    n = lambda a, b: pair.get(frozenset((a, b)), 0)
    top, low = levels[-1], levels[0]
    divs = _components(teams, lambda a, b: n(a, b) >= top)
    confs = _components(teams, lambda a, b: n(a, b) > low) if len(levels) >= 3 else [teams]
    if not (1 < len(divs) < len(teams)):
        divs = [teams]
    short = lambda c: (club_names.get(c) or {}).get("short", "")
    div_name = lambda d: next((_NHL_NAMES[short(c)] for c in d if short(c) in _NHL_NAMES), None)
    # The division clustering is reliable, but the schedule's conference tier often isn't (a save where everyone plays
    # everyone has only one meeting level). When every division carries a known NHL name, group them into the real
    # Eastern / Western conferences by name instead of by the schedule.
    EAST = {"Atlantic", "Metropolitan"}; WEST = {"Central", "Pacific"}
    if divs != [teams]:
        named = [(d, div_name(d)) for d in divs]
        if named and all(nm in (EAST | WEST) for _d, nm in named):
            conf_div = {"Eastern Conference": [], "Western Conference": []}
            for d, nm in sorted(named, key=lambda t: t[1]):
                conf_div["Eastern Conference" if nm in EAST else "Western Conference"].append(
                    dict(name=nm + " Division", teams=d))
            return [dict(name=k, divisions=v) for k, v in conf_div.items() if v]
    out = []
    for i, conf in enumerate(sorted(confs, key=lambda g: min(g))):
        dv = [d for d in divs if set(d) <= set(conf)] or [conf]
        names_ = [div_name(d) for d in dv]
        divisions = [dict(name=(nm_ + " Division") if nm_ else f"Division {j + 1}", teams=d)
                     for j, (d, nm_) in enumerate(zip(dv, names_))]
        east = any(d["name"].startswith(("Atlantic", "Metropolitan")) for d in divisions)
        west = any(d["name"].startswith(("Central", "Pacific")) for d in divisions)
        cname = "Eastern Conference" if east else "Western Conference" if west else f"Conference {i + 1}"
        out.append(dict(name=cname, divisions=divisions))
    return out


# --------------------------------------------------------------------------------------------- league names
_TROPHY = ("Trophy", "Cup", "Award", "Bowl", "Memorial", "Shield", "Medal", "Plate", "Banner")


def competition_names(db):
    """{competition id: (full name, short name)} from the database's competition records (best effort).
    A record's names come before a marker: 01/02, a small byte, u32 id, u32 unique id."""
    pat = re.compile(rb"[\x01\x02][\x00-\x0f]([\x00-\xff]{4})([\x00-\xff]{4})")
    sp = re.compile(rb"([\x01-\x50]\x00\x00\x00)((?:[\x20-\x7e\xa0-\xff]\x00){1,80})")
    out = {}; prev = None
    for m in pat.finditer(db):
        cid, uid = struct.unpack("<II", db[m.start() + 2:m.start() + 10])
        if not (cid < 8000 and 9000 < uid < 40000):
            continue
        lo = prev if prev is not None and m.start() - prev < 3000 else m.start() - 1500
        strs = []
        for x in sp.finditer(db, max(0, lo), m.start()):
            if struct.unpack("<I", x.group(1))[0] == len(x.group(2)) // 2:
                strs.append(x.group(2).decode("utf-16le"))
        prev = m.start() + 10
        pair = None
        for i in range(len(strs) - 1):
            f, s_ = strs[i], strs[i + 1]
            if " " in f and len(s_) < len(f) and not any(t in f or t in s_ for t in _TROPHY):
                pair = (f, s_)
        if pair and cid not in out:
            out[cid] = pair
    return out


# ------------------------------------------------------------------------------------------ league rules (CBA)
# One rules record per league inside database.zdb: u32 nation, u32 league id, u8 count, then count x (u16 key, u32
# value) in rising key order, then u32 salary cap, u32 salary floor and a small fixed block (roster limits, IR days).
# Key names are the game's own (its rule-name table). Dates are packed as month (0 = Jan) + day << 16; -1 = no limit.
# All of it is shown in game on the league's Information > Rules screen - nothing hidden.
TEAM_STATUS = {1: "Key player", 2: "Core player", 3: "Regular player", 4: "Fringe player", 5: "Hot prospect",
               6: "Decent young player", 7: "Not needed"}
BONUS_SLOTS = {"skater": ["Games played", "Goals", "Assists", "Points", "PP goals", "SH goals"],
               "goalie": ["Games played", "Wins", "Shutouts", "Bonus 4", "Bonus 5", "Bonus 6"]}   # goalie order: likely
RULE_NAMES = {
    5: 'Rookie Max Age (likely)',
    6: 'Rookie Max Age Cut Off Day',
    7: 'Rookie Max Games Before Season',
    8: 'Rookie Max Games in Each Previous Two Seasons',
    9: 'Contract Player Min Yearly Wage',
    10: 'Contract Player Min Weekly Wage',
    11: 'Contract Entry Level Player Max Yearly Wage',
    12: 'Contract Entry Level Player Max Weekly Wage',
    13: 'Contract Player Max Yearly Wage',
    15: 'Contract Maximum Length in Years',
    16: 'Contract Entry Level 1st Age Limit',
    17: 'Contract Entry Level 1st Length',
    18: 'Contract Entry Level 2nd Age Limit',
    19: 'Contract Entry Level 2nd Length',
    20: 'Contract Entry Level 3rd Age Limit',
    21: 'Contract Entry Level 3rd Length',
    22: 'Veteran Status Min Games for Skater',
    23: 'Veteran Status Min Games for Goalie',
    24: 'Veteran Limit of Games Last Season for Re-entry Waivers',
    25: 'Veteran Limit of Games Last Two Seasons for Re-entry Waivers',
    29: 'Homegrown Status Max Age',
    30: 'Salary Cap Off-Season Start Day',
    31: 'Salary Cap Off-Season End Day',
    32: 'Salary Cap Max Percentage of Cap for One Player',
    33: 'Roster Limit Start Day',
    34: 'Roster Limit End Day',
    35: 'Roster Off-Season Limit',
    36: 'Restricted FA Signing Deadline Day',
    37: 'Game Rule Minimum Number of Underaged Players',
    38: 'Game Rule Maximum Number of Underaged Players',
    39: 'Game Rule Underaged Player Age Limit',
    40: 'Game Rule Maximum Number of Overaged Players',
    41: 'Game Rule Minimum Number of Homegrown Players',
    44: 'Game Rule Maximum Number of Veteran Players',
    45: 'Training Camp Start Date Offset From League Start',
    46: 'Rookie Max Professional Games Before Season',
    47: 'Rookie Max Games in National League Before Season',
    48: 'Contract Minimum Age',
    49: 'Contract Minimum Age for North American Player',
    50: 'Contract Minimum Age Cut Off Date',
    51: 'Veteran Player on Loan Exemption Under Age',
    53: 'Contract Minimum Weekly Wage for Entry Level',
    55: 'Salary Cap Loan Player Weekly Wage for Cap Hit',
    56: 'Game Rule Maximum Number of Non-EEC Players',
    57: 'Game Rule Maximum Number of Foreign Players',
    58: 'Salary Cap Off-Season Extra Allowance Percentage',
    59: 'Game Rule Minimum Number of Domestic Players',
    62: 'Free Agency Maximum Age for Restricted Free Agency',
    63: 'Free Agency Skater Games Limit for Accruing A Season Towards UFA Status',
    64: 'Free Agency Goalie Games Limit for Accruing A Season Towards UFA Status',
    65: 'Free Agency UFA Group III Absolute Season Limit',
    66: 'Free Agency UFA Group III Absolute Age Limit',
    67: 'Free Agency UFA Group III Lower Season Limit with Age',
    68: 'Free Agency UFA Group III Age Limit for Lower Season Limit',
    69: 'Free Agency UFA Group V Season Limit Below Average Wage',
    70: 'Free Agency UFA Group VI Season Limit',
    71: 'Free Agency UFA Group VI Age Limit',
    72: 'Free Agency UFA Group VI Goalie Games Limit',
    73: 'Free Agency UFA Group VI Skater Games Limit',
    74: 'Contract Games Limit for Sliding Entry Level Contract for U20',
    75: 'Waivers In Use',
    76: 'Waivers Re-entry Waivers Minor League Salary Limit',
    77: 'Waivers Offseason Career Games Limit for Below Average Salary',
    78: 'Waivers Exempt Years for Skater When First Contract Signed at Age 18',
    79: 'Waivers Exempt Games for Skater When First Contract Signed at Age 18',
    80: 'Waivers Exempt Years for Skater When First Contract Signed at Age 19',
    81: 'Waivers Exempt Games for Skater When First Contract Signed at Age 19',
    82: 'Waivers Exempt Years for Skater When First Contract Signed at Age 20',
    83: 'Waivers Exempt Games for Skater When First Contract Signed at Age 20',
    84: 'Waivers Exempt Years for Skater When First Contract Signed at Age 21',
    85: 'Waivers Exempt Games for Skater When First Contract Signed at Age 21',
    86: 'Waivers Exempt Years for Skater When First Contract Signed at Age 22',
    87: 'Waivers Exempt Games for Skater When First Contract Signed at Age 22',
    88: 'Waivers Exempt Years for Skater When First Contract Signed at Age 23',
    89: 'Waivers Exempt Games for Skater When First Contract Signed at Age 23',
    90: 'Waivers Exempt Years for Skater When First Contract Signed at Age 24',
    91: 'Waivers Exempt Games for Skater When First Contract Signed at Age 24',
    92: 'Waivers Exempt Years for Skater When First Contract Signed at Age 25+',
    93: 'Waivers Exempt Games for Skater When First Contract Signed at Age 25+',
    94: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 18',
    95: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 18',
    96: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 19',
    97: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 19',
    98: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 20',
    99: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 20',
    100: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 21',
    101: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 21',
    102: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 22',
    103: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 22',
    104: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 23',
    105: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 23',
    106: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 24',
    107: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 24',
    108: 'Waivers Exempt Years for Goalie When First Contract Signed at Age 25+',
    109: 'Waivers Exempt Games for Goalie When First Contract Signed at Age 25+',
    110: 'Waivers General Exempt Years for Skater',
    111: 'Waivers General Exempt Games for Skater',
    112: 'Waivers General Exempt Years for Goalie',
    113: 'Waivers General Exempt Games for Goalie',
    114: 'Foreign Players From League Participant Nations Do Not Count as Foreign',
    115: 'Offer Sheet Compensation Limit A for a 3rd Round Pick',
    116: 'Offer Sheet Compensation Limit B for a 2nd Round Pick',
    117: 'Offer Sheet Compensation Limit C for a 1st and a 3rd Round Picks',
    118: 'Offer Sheet Compensation Limit D for a 1st, a 2nd and a 3rd Round Picks',
    119: 'Offer Sheet Compensation Limit E for Two 1st, a 2nd and a 3rd Round Pick',
    120: 'Offer Sheet Compensation Limit F for Four 1st Round Picks',
    121: 'Salary Cap Farmed Wage Max Yearly Limit',
    122: 'Foreign Player Rules as Imports',
    124: 'Affiliate Player Movement Only for Domestic Players',
    125: 'Affiliate Player Movement Maximum Age Limit',
    126: 'Affiliate Player Movement Maximum Age Limit for Goalies',
    127: 'Transfers Loans not Allowed within same League',
    128: 'Transfers Loans not Allowed in League',
    129: 'Free Agency RFA 1st Wage Limit',
    130: 'Free Agency RFA 1st Qualifying Percentage',
    131: 'Free Agency RFA 2nd Wage Limit',
    132: 'Free Agency RFA 2nd Qualifying Percentage',
    133: 'Free Agency RFA 3rd Wage Limit',
    134: 'Free Agency RFA 3rd Qualifying Percentage',
    136: 'Free Agency RFA Qualifying Offer Length',
    137: 'Free Agency RFA Compensation System',
    140: 'Contract Wage Change Limit Year to Year Percentage',
    141: 'Contract Wage Change Limit Lowest to Highest Percentage',
    142: 'Try-outs Not Allowed to Attend During Season',
    143: 'Contract Clauses Team Option Clauses Disallowed',
    144: 'Contract Clauses Player Option Clauses Disallowed',
    145: 'Contract Clauses Foreign Clauses Disallowed',
    146: 'Foreign Players for Domestic Teams Based on National Team Eligibility',
    147: 'Club Limited to Use Domestic Players Only (name doubtful)',
    148: 'Contract Entry Level Requires Two Way Clause',
    149: 'Contract Buyout Bracket 1st Age Limit',
    150: 'Contract Buyout Bracket 1st Percentage Cap Hit',
    151: 'Contract Buyout Bracket 2nd Age Limit',
    152: 'Contract Buyout Bracket 2nd Percentage Cap Hit',
    153: 'Contract Buyout Apply Salary Adjustment on Cap Hit',
    154: 'Contract Buyout Cap Hit Years Multiplier',
    155: 'Contract Buyout Do Not Allow Negotiation',
    156: 'Training Camp Closed by Default',
    157: 'Contract Clauses Two Way Clauses Allowed',
    159: 'Foreign Players Goalies Exempt from Foreign Status',
    161: 'Foreign Players Main League Nation Counts as Domestic',
    162: 'Overage Rule Applies to Last Year of Eligibility',
    163: 'Foreign Players Not Counted as Foreign from Nation',
    164: 'Foreign Players Maximum Number of Foreign Goalies'
}
RULE_DATE_KEYS = {6, 30, 31, 33, 34, 36, 50}


def parse_league_rules(db):
    """{league id: {"rules": {key: value}, "cap": int, "floor": int, "cap_type": int, "max_roster": int, ...}}"""
    out = {}
    for m in re.finditer(rb"\x05\x00....\x06\x00", db, re.S):
        s = m.start(); n = db[s - 1]
        if n < 3 or s < 9:
            continue
        o = s; ents = []; last = -1; ok = True
        for _ in range(n):
            if o + 6 > len(db):
                ok = False; break
            k, v = struct.unpack("<HI", db[o:o + 6])
            if k <= last or k > 400:
                ok = False; break
            last = k; ents.append((k, v)); o += 6
        if not ok or len(ents) != n or o + 30 > len(db):
            continue
        nation, lid = struct.unpack("<II", db[s - 9:s - 1])
        cap, floor = struct.unpack("<II", db[o:o + 8])
        t = db[o + 8:o + 30]
        nolim = lambda x: None if x == 0x59 else x
        blk = dict(flags=struct.unpack("<H", t[0:2])[0], cap_type=t[5],
                   max_foreign=nolim(t[6]), max_non_eec=nolim(t[7]), max_overage=nolim(t[8]), max_veterans=nolim(t[9]),
                   max_roster=nolim(t[10]), max_contracts=nolim(t[11]), max_reserve_list=nolim(t[12]), luxury_tax=t[13],
                   stars=t[14], medal_pct=t[15], ir_short_days=t[17], ir_medium_days=t[18], ir_long_days=t[19])
        if lid in out and len(out[lid]["rules"]) >= n:
            continue
        # trading windows: (0xFF, day, month from 0, flag) entries just before the nation id, in open / close pairs
        # (NHL: Jun 16 - Dec 20, Dec 27 - Mar 1 = the game's "Trading Allowed" lines on the Rules screen)
        pre = db[max(0, s - 49):s - 9]
        f0 = next((i for i in range(len(pre) - 3) if pre[i] == 0xFF and 1 <= pre[i + 1] <= 31 and pre[i + 2] <= 11), None)
        dates = []
        if f0 is not None:
            step = 6 if f0 + 6 < len(pre) and pre[f0 + 6] == 0xFF else 7   # 7-byte slots (newer databases) or 6
            for k in range(4):                                         # 4 slots: x, day, month, flag, ...
                e = pre[f0 + step * k:f0 + step * k + 3]
                if len(e) == 3 and 1 <= e[1] <= 31 and e[2] <= 11:
                    dates.append((e[2], e[1]))
        windows = [[dates[i], dates[i + 1]] for i in range(0, len(dates) - 1, 2)]
        out[lid] = dict(nation=nation, rules={k: (None if v == 0xFFFFFFFF else v) for k, v in ents},
                        cap=cap or None, floor=floor or None, trade_windows=windows, **blk)
    return out


def parse_club_money(fin, club_ids):
    """{club id: {"paid_out", "weekly_wages", "weekly_player_wages", "weekly_budget"}} from finance.dat: one record
    per club, starting with the club id. paid_out = salaries paid so far this season (the game's 'Salaries paid out'); balance = the club's bank
    balance (i64 just before the record; matches the Finances screen)."""
    out = {}
    for cid in club_ids:
        for m in re.finditer(re.escape(struct.pack("<I", cid)), fin):
            o = m.start(); w = struct.unpack("<5I", fin[o:o + 20])
            if 100_000 < w[1] < 50_000_000 and 1_000 < w[2] < 50_000_000 and w[1] >= w[2] and w[4] < 2_000_000_000:
                out[cid] = dict(weekly_wages=w[1], weekly_player_wages=w[2], weekly_budget=w[3], paid_out=w[4],
                                balance=struct.unpack("<q", fin[o - 8:o])[0] if o >= 8 else None)
                break
    return out


FIN_ITEMS = ["Players Acquired", None, "?3", None, "Other spending", "Interest paid", None, "Arena Maintenance", "Wages",
             "Dividends", "Bonuses", "Signing On Fees", "Gate Receipts", "Other income", None, "Season Tickets", "Interest income",
             "?18", "TV Revenue", "Merchandising"]
FIN_INCOME = ["Gate Receipts", "Season Tickets", "TV Revenue", "Merchandising", "Interest income", "Other income"]
FIN_SPEND = ["Wages", "Bonuses", "Signing On Fees", "Dividends", "Players Acquired", "Arena Maintenance", "Interest paid",
             "Other spending"]
FIN_PERIODS = ["Last Month", "This Month", "Last Year", "This Year"]


def parse_club_finances(fin, club_ids):
    """{club id: {period: {item: amount}}} - the club's Finances screen (income and spending, this/last month and year).
    Each club record holds 4 blocks of 20 values at +48, +128, +208, +288 from its id. Slots that were always 0 on the
    checked screens are left out (players shipped out, prize money, investments, fines are not placed yet)."""
    out = {}
    for cid in club_ids:
        for m in re.finditer(re.escape(struct.pack("<I", cid)), fin):
            o = m.start()
            if o + 368 > len(fin):
                continue
            w = struct.unpack("<5I", fin[o:o + 20])
            if not (100_000 < w[1] < 50_000_000 and 1_000 < w[2] < 50_000_000 and w[1] >= w[2]):
                continue
            rec = {}
            for bi, base in enumerate((48, 128, 208, 288)):
                v = struct.unpack("<20i", fin[o + base:o + base + 80])
                rec[FIN_PERIODS[bi]] = {nm: v[i] for i, nm in enumerate(FIN_ITEMS) if nm and not nm.startswith("?")}
            out[cid] = rec
            break
    return out


def parse_affiliates(aff, club_ids):
    """{NHL club id: [farm club ids, AHL first then ECHL]} from affilation_manager.dat: a club id followed by
    (club, flags) pairs, ended by 0xFFFFFFFF."""
    out = {}
    for cid in club_ids:
        for m in re.finditer(re.escape(struct.pack("<I", cid)), aff):
            o = m.start()
            if o < 8 or (aff[o - 8:o - 4] != b"\xff" * 4 and o != 8):
                continue
            p = o + 4; lst = []
            while p + 8 <= len(aff) and aff[p:p + 4] != b"\xff" * 4 and len(lst) < 6:
                x = struct.unpack("<I", aff[p:p + 4])[0]
                if x and x != cid:
                    lst.append(x)
                p += 8
            if lst:
                out[cid] = lst
                break
    return out


def parse_club_gm(db, club_ids, staff, save_manager=None):
    """{club id: {"id", "name", "human"}}: who runs each club's hockey decisions - the club record lists its key staff
    (chairman, president, director / GM, manager, assistant GM, head coach, head scout); the manager slot sits two
    before the head coach. A human manager is not in the staff list (his name is his own text)."""
    out = {}
    hc_of = {}
    for sid, S in staff.items():
        if S.get("job") == "Head Coach":
            hc_of.setdefault(S.get("club"), []).append(int(sid))
    known = {int(k) for k in staff}
    for cid in club_ids:
        for hc in hc_of.get(cid, []):
            k = struct.pack("<I", hc); o = db.find(k); found = None
            while o != -1:
                if o >= 28:
                    v = struct.unpack("<9i", db[o - 28:o + 8])
                    if sum(1 for x in v if x in known) >= 4:
                        found = v; break
                o = db.find(k, o + 1)
            if found:
                mgr = found[5] if found[5] != -1 else found[4]
                if mgr == -1:
                    break
                if mgr in known:
                    out[cid] = {"id": mgr, "name": staff[mgr]["name"] if mgr in staff else staff[str(mgr)]["name"], "human": False}
                else:
                    out[cid] = {"id": mgr, "name": _human_name(db, mgr, cid) or save_manager or f"Manager #{mgr}", "human": True}
                break
        if cid not in out:                                 # no head coach on file: the club's Manager, else its GM
            for job in ("Manager", "General Manager"):
                hit = next((int(k) for k, S in staff.items() if S.get("club") == cid and S.get("job") == job), None)
                if hit is not None:
                    out[cid] = {"id": hit, "name": staff[hit]["name"], "human": False}
                    break
    return out


def _gm_history(club_gm, last_game):
    """{draft year: {club: gm}} for this pack: a pack from Jul-Dec counts toward next June's draft."""
    if not club_gm or not last_game:
        return {}
    y, m = int(last_game[:4]), int(last_game[5:7])
    return {str(y + 1 if m >= 7 else y): club_gm}


def _name_entry(db, idx):
    """All name-table entries with this index: [(offset, name)] (custom names sit apart from the main tables)."""
    k = struct.pack("<I", idx); o = db.find(k); res = []
    while o != -1:
        if o + 12 <= len(db):
            code, L = struct.unpack("<II", db[o + 4:o + 12])
            if 0 < L < 40 and 0 < code < 10_000_000:
                try:
                    nm = db[o + 12:o + 12 + 2 * L].decode("utf-16le")
                    if nm.isprintable() and nm[:1].isalpha():
                        res.append((o, nm))
                except UnicodeDecodeError:
                    pass
        o = db.find(k, o + 1)
    return res


def _human_name(db, mgr, cid):
    """A human manager's own name: his staff record holds the club at +12 and first / last name indexes at +32 / +36."""
    k = struct.pack("<I", mgr); o = db.find(k)
    while o != -1:
        if o + 40 <= len(db) and struct.unpack("<I", db[o + 12:o + 16])[0] == cid:
            f, l = struct.unpack("<II", db[o + 32:o + 40])
            fe, le = _name_entry(db, f), _name_entry(db, l)
            if fe and le:
                return f"{fe[0][1]} {le[-1][1]}"         # the first-name table comes before the surname table
        o = db.find(k, o + 1)
    return None


def _save_manager_name(general):
    """The human manager's name as the save shows it (general.dat, after the version string)."""
    m = re.search(rb"\d\.\d\.\d+b\d+\x00+([^\x00]{3,60})\x00", general or b"")
    try:
        return m.group(1).decode("utf-8") if m else None
    except UnicodeDecodeError:
        return None


# --------------------------------------------------------------------------------------------- build a pack
def build_pack(save_path, progress=None, read_clubs=True):
    """Read a save and return the stats pack (a dict ready for JSON)."""
    def say(msg, pct=None):
        if progress:
            progress(f"{int(pct):3d}%   {msg}" if pct is not None else msg)
    t0 = time.time()
    sv = SaveFile(save_path)
    # fixtures
    fixtures = []
    for name in sv.names("fixtures_"):
        mm = re.match(r"fixtures_(\d{4})\.tmp", name)
        if not mm or sv.sections[name][1] < 100:
            continue
        say(f"Reading fixtures {mm.group(1)}", 2)
        fixtures += parse_fixtures(sv.read(name), int(mm.group(1)))
    fixtures = fix_blank_dates(fixtures)
    fixtures = list({(f["mid"], f["home"], f["away"], f["date"]): f for f in fixtures}.values())   # games near
    fixtures.sort(key=lambda f: (f["date"] or "", f["mid"]))                                       # New Year sit in two files
    fx_by_key = {}; fx_by_teams = {}
    for fx in fixtures:
        fx_by_key[(fx["mid"], fx["home"], fx["away"], fx["date"])] = fx
        fx_by_teams.setdefault((fx["mid"], fx["home"], fx["away"]), []).append(fx)
    fx_clubs = set()
    for fx in fixtures:
        fx_clubs.update((fx["home"], fx["away"]))
    first_year = min((fx["season"] for fx in fixtures), default=1900)
    # stored games
    games = {}; players = {}; comp_names = {}; team_names = {}
    chunks = [n for n in sv.names("match_stats_chunk_")]
    for ci, name in enumerate(chunks):
        say(f"Reading box scores {ci + 1}/{len(chunks)}", 4 + 44 * ci / max(1, len(chunks)))
        b = sv.read(name)
        heads = []
        for m in _GAME_HDR_LOOK.finditer(b):
            o = m.start(); h, a = struct.unpack("<II", b[o:o + 8]); d, y = struct.unpack("<HH", b[o + 8:o + 12])
            if not (h in fx_clubs and a in fx_clubs and h != a and d < 366 and y >= first_year):
                continue
            isB = b[o + 12:o + 14] == b"\x03\x06"
            if not isB:
                mid, att = struct.unpack("<II", b[o + 12:o + 20])
                if not (0 < mid < 10_000_000 and att <= 200_000):
                    continue
            heads.append((o, isB, h, a, d, y))
        for i, (o, isB, h, a, d, y) in enumerate(heads):
            if isB:
                continue
            end = heads[i + 1][0] if i + 1 < len(heads) else len(b)
            A = b[o:min(end, o + 12000)]               # a game record runs to the next header (about 6-7 KB)
            g = parse_box_score(A)
            if len(g["rows"]) < 10:
                continue
            Brec = None
            if i + 1 < len(heads) and heads[i + 1][1] and heads[i + 1][2:6] == (h, a, d, y):
                bo = heads[i + 1][0]; be = heads[i + 2][0] if i + 2 < len(heads) else len(b)
                Brec = b[bo:min(be, bo + 60000)]
            info = parse_roster_record(Brec, g["rows"]) if Brec else None
            fx = fx_by_key.get((g["mid"], h, a, g["date"]))
            if fx is None and g["date"] and g["date"].endswith("-01-01"):     # a blank day in the box score
                cand = fx_by_teams.get((g["mid"], h, a), [])
                if len(cand) == 1:
                    fx = cand[0]; g["date"] = fx["date"]
            season = fx["season"] if fx else season_of(g["date"])
            key = f"{season}:{g['mid']}"
            rec = dict(mid=g["mid"], season=season, date=g["date"], home=h, away=a, att=g["att"],
                       comp=fx["comp"] if fx else None,
                       comp_name=(info["comp"] if info else None) or (None if fx else "Exhibition"),
                       trophy=info["trophy"] if info else None,
                       events=g["events"], lines=g["lines"], rows=[_row_out(r) for r in g["rows"]])
            if fx and fx.get("played"):
                for k_ in ("hs", "as", "ot", "so", "periods", "ot_goals"):
                    if k_ in fx:
                        rec[k_] = fx[k_]
            else:
                gl = [e for e in g["events"] if e[4] in (1, 9, 10, 11)]
                rec["hs"] = sum(1 for e in gl if e[0] == 0); rec["as"] = len(gl) - rec["hs"]
            games[key] = rec
            rec["_dob"] = {r["pid"]: r["dob"] for r in g["rows"]}
            if info:
                if rec["comp"] is not None and info["comp"]:
                    comp_names.setdefault(rec["comp"], {}).setdefault((info["comp"], info["trophy"]), 0)
                    comp_names[rec["comp"]][(info["comp"], info["trophy"])] += 1
                for ti, cid in ((0, h), (1, a)):
                    if info["teams"][ti]:
                        team_names[cid] = info["teams"][ti]
                rec["_players"] = info["players"]
    # box scores of the current and previous season only: the save also keeps a frozen batch from the first
    # seasons of the game, whose player ids may since have been given to other players
    if games:
        newest = max(g["season"] for g in games.values())
        for key in [k for k, g in games.items() if g["season"] < newest - 1]:
            del games[key]
    # a stored game with no fixture, on a day the same two teams have a fixture, is left over from a re-simmed day
    fx_days = {(f["date"], f["home"], f["away"]) for f in fixtures}
    for key in [k for k, g in games.items() if g["comp"] is None and (g["date"], g["home"], g["away"]) in fx_days]:
        del games[key]
    dobs = {}
    for g in games.values():
        dobs.update(g.pop("_dob", {}))
    for g in games.values():
        for pid, pi in g.pop("_players", {}).items():
            P = players.setdefault(str(pid), dict(name=pi["name"], goalie=False, snaps=[], _g=0, _n=0))
            if pi["name"]:
                P["name"] = pi["name"]
            P["_n"] += 1; P["_g"] += 1 if pi["goalie"] else 0
            if pi["snap"]:
                P.setdefault("_s", []).append((g["date"], pi["snap"], pi["goalie"]))
    for pid, P in players.items():
        P["dob"] = dobs.get(int(pid))
    # snapshots: keep the first, then only days when something changed
    for P in players.values():
        P["goalie"] = P.pop("_g") * 2 > P.pop("_n")            # goalie if dressed as one in most games
        by_day = {}
        for date, snap, as_g in sorted(P.pop("_s", []), key=lambda x: x[0]):
            if as_g == P["goalie"]:
                by_day[date] = snap                       # one snapshot per day
        last = None
        for date in sorted(by_day):
            if by_day[date] != last:
                P["snaps"].append([date, by_day[date]]); last = by_day[date]
    # clubs
    clubs = {}; injury_types = []; injuries = {}
    db = None
    if read_clubs and "database.zdb" in sv.sections:
        say("Reading club names", 50)
        try:
            db = sv.read("database.zdb")
            clubs = parse_clubs(db)
            injury_types = parse_injury_types(db)
        except Exception:
            clubs = {}
    if "injury_manager.dat" in sv.sections and "injury_history.tmp" in sv.sections:
        say("Reading injuries", 52)
        try:
            last_day = max([g["date"] for g in games.values() if g["date"]] or [None])
            injuries = parse_injuries(sv.read("injury_manager.dat"), sv.read("injury_history.tmp"), last_day)
        except Exception:
            injuries = {}
    people = {}
    if db is not None:
        say("Reading every player (this is the slow part)", 55)
        try:
            contracts = sv.read("contract.dat") if "contract.dat" in sv.sections else None
            numbers = {}
            people = {str(k): v for k, v in parse_people(db, contracts, numbers).items()}
            ref = max([g["date"] for g in games.values() if g["date"]] or ["2000-01-01"])
            young = f"{int(ref[:4]) - 14}{ref[4:]}"
            people = {k: v for k, v in people.items() if v.get("dob") and v["dob"] <= young}   # not real players
        except Exception:
            people = {}
    if people and "player_stats_man.dat" in sv.sections and "player_stats_hist.tmp" in sv.sections:
        say("Reading career stats", 72)
        try:
            car, hist_, man_ = parse_careers(sv.read("player_stats_man.dat"), sv.read("player_stats_hist.tmp"))
            last = max([g["date"] for g in games.values() if g["date"]] or [None])
            now = season_of(last) if last else None
            import collections as _c
            busiest = _c.Counter(f["comp"] for f in fixtures if f["season"] == now).most_common(1)
            main_teams = {x for f in fixtures if busiest and f["comp"] == busiest[0][0] for x in (f["home"], f["away"])}
            for pid_, n_ in numbers.items():
                R_ = people.get(str(pid_))
                if R_ is not None and n_ in car:
                    # this season's line belongs to the team he PLAYS for ('contracted'), not the club that owns
                    # his contract ('club'): a Carolina prospect playing for the Chicago Wolves is an AHL line
                    cur_ = R_.get("contracted") if R_.get("contracted") is not None else R_.get("club")   # club 0 is a real club
                    R_["career"] = career_rows(car[n_], hist_, R_.get("goalie"), man_, now, cur_, main_teams)
            del hist_, man_
            # this season's lines in other leagues: the league their club played in most recently
            club_lg = {}
            for R_ in people.values():
                for r in R_.get("career", []):
                    if r[2] != 0xFFFF and (r[1] not in club_lg or r[0] >= club_lg[r[1]][0]):
                        club_lg[r[1]] = (r[0], r[2])
            for R_ in people.values():
                for r in R_.get("career", []):
                    if r[2] == 0xFFFF and r[1] in club_lg:
                        r[2] = club_lg[r[1]][1]
        except Exception:
            pass
    moves = {}; trade_picks = []
    if people:
        say("Reading signings and trades", 85)
        try:
            first_, sur_ = _name_tables(db)
            moves = parse_moves(sv, first_, sur_, trade_picks)
        except Exception:
            moves = {}
    awards = []
    if "past_year_awards.tmp" in sv.sections:
        say("Reading awards", 87)
        try:
            if not people:
                first_, sur_ = _name_tables(db)
            awards = parse_awards(sv.read("past_year_awards.tmp"), first_, sur_)
        except Exception:
            awards = []
    allstars = []; hof = []; retiring = {}
    try:
        if "past_team_awards.tmp" in sv.sections:
            allstars = parse_allstar_teams(sv.read("past_team_awards.tmp"), first_, sur_)
    except Exception:
        allstars = []
    try:
        if "hof entries.tmp" in sv.sections:
            hof = parse_hall_of_fame(sv.read("hof entries.tmp"), first_, sur_)
    except Exception:
        hof = []
    arenas = {}
    try:
        if db is not None and clubs:
            arenas = {str(k): v for k, v in parse_arenas(db, {k: v for k, v in clubs.items() if k in fx_clubs}).items()}
    except Exception:
        arenas = {}
    iss = []
    try:
        if people and "draft_manager.dat" in sv.sections:
            iss = parse_iss_rankings(sv.read("draft_manager.dat"), {int(k) for k in people})
    except Exception:
        iss = []
    iihf = []
    try:
        if db is not None and "iihf_rankings.dat" in sv.sections:
            iihf = parse_iihf_rankings(sv.read("iihf_rankings.dat"), _nations(db))
    except Exception:
        iihf = []
    try:
        if people and "retire.dat" in sv.sections:
            retiring = parse_retiring(sv.read("retire.dat"), people)
    except Exception:
        retiring = {}
    drafts = {}
    if people and "player_stats_hist.tmp" in sv.sections:
        say("Reading drafts", 88)
        try:
            drafts = parse_drafts(sv.read("player_stats_hist.tmp"))
        except Exception:
            drafts = {}
        try:
            nhl = {str(c) for code, c_ in comps_named(fixtures, comp_names).items() if c_ == "NHL" for c in
                   {x for f in fixtures if f["comp"] == code for x in (f["home"], f["away"])}}
        except Exception:
            nhl = set()
        for pid_, lst in drafts.items():
            for r in lst:
                r[4] = "NHL Entry Draft" if str(r[3]) in nhl else "Junior draft"
        club_kind = {}
        try:
            dbd = parse_db_drafts(db, clubs)
            for lst in dbd.values():
                for r in lst:
                    club_kind.setdefault(r[3], r[4])
            for lst in drafts.values():                       # junior clubs: the draft their earlier picks came from
                for r in lst:
                    if r[4] == "Junior draft" and r[3] in club_kind:
                        r[4] = club_kind[r[3]]
        except Exception:
            dbd = {}
        try:
            for pid_, lst in dbd.items():
                for r in lst:
                    have = drafts.setdefault(pid_, [])
                    if not any(x[0] == r[0] and x[3] == r[3] for x in have):
                        have.append(r)
        except Exception:
            pass
    other_moves = []                                    # moves of players no longer in the database (retired)
    for pid, R_ in people.items():
        dr = drafts.get(int(pid))
        if dr and R_.get("dob"):
            by = int(R_["dob"][:4])
            dr = sorted(x for x in dr if by + 13 <= x[0] <= by + 23)     # ids are reused after a player retires
            if dr:
                R_["drafted"] = dr
        mv = moves.pop(int(pid), None)
        if mv:
            # ids are reused after a player retires: each move carries the name it was made under
            mine = [x for x in mv if x[6] in (None, R_.get("name"))]
            if R_.get("dob"):
                floor = f"{int(R_['dob'][:4]) + 15}{R_['dob'][4:]}"
                mine = [x for x in mine if x[0] >= floor]
            if mine:
                R_["moves"] = [x[:6] for x in mine]
            for x in mv:
                if x[6] not in (None, R_.get("name")):
                    other_moves.append(x)
        inj = injuries.get(int(pid))
        if inj and R_.get("dob"):
            floor = f"{int(R_['dob'][:4]) + 15}{R_['dob'][4:]}"
            R_["injury"] = inj["now"] if inj["now"] and inj["now"][1] >= floor else None
    for lst in moves.values():                          # ids nobody in the database has now
        other_moves.extend(lst)
    other_moves = sorted((x for x in other_moves if x[6] and ((x[2] in fx_clubs) or (x[3] in fx_clubs))),
                         key=lambda x: (x[0], x[6]))
    for pid, P in players.items():
        inj = injuries.get(int(pid))
        if inj:
            # ids are reused after a player retires: drop injuries from before this player was 15
            floor = f"{int(P['dob'][:4]) + 15}{P['dob'][4:]}" if P.get("dob") else "0000"
            P["injury"] = inj["now"] if inj["now"] and inj["now"][1] >= floor else None
            P["injuries"] = [x for x in inj["past"] if x[0] >= floor]
    used = set()
    for fx in fixtures:
        used.update((fx["home"], fx["away"]))
    for g in games.values():
        used.update((g["home"], g["away"]))
    for R_ in people.values():
        used.update(c for c in (R_.get("club"), R_.get("contracted")) if c is not None and c in clubs)
        for mv_ in R_.get("moves", []):
            used.update(c for c in mv_[2:4] if c is not None and c in clubs)
        used.update(x[3] for x in R_.get("drafted", []) if x[3] in clubs)
        used.update(r[1] for r in R_.get("career", []) if r[1] in clubs)
        lk = R_.get("likes") or {}
        used.update(c for c in lk.get("fav_clubs", []) + lk.get("bad_clubs", []) if c in clubs)
    club_out = {}
    for cid in sorted(used):
        c = clubs.get(cid) or team_names.get(cid)            # the save's club table first; names seen in games as a fallback
        club_out[str(cid)] = c if c else dict(name=f"Team {cid}", short=f"Team {cid}", abbr=str(cid))
    # competitions: one per fixture competition code, named from the games stored for it
    comps = {}
    for fx in fixtures:
        c = comps.setdefault(str(fx["comp"]), dict(code=fx["comp"], seasons=set(), teams=set(), games=0))
        c["seasons"].add(fx["season"]); c["teams"].update((fx["home"], fx["away"])); c["games"] += 1
    for code, c in comps.items():
        names = comp_names.get(int(code), {})
        distinct = {n for (n, t) in names}
        trophy = next((t for (n, t) in names if t), None)
        stage_words = ("Final", "Round", "Quarter", "Semi", "Playoff", "Conference")
        if trophy and any(any(w in n for w in stage_words) for n in distinct):
            label = f"{trophy} Playoffs"
        elif distinct:
            label = max(names.items(), key=lambda kv: kv[1])[0][0]
        else:
            label = None
        c["name"] = label; c["trophy"] = trophy; c["full_detail"] = bool(names)
        c["seasons"] = sorted(c["seasons"]); c["teams"] = sorted(c["teams"])
    # conferences and divisions of each league, from the latest season's schedule
    for code, c in comps.items():
        try:
            if c.get("name") and "Playoff" not in c["name"] and c["seasons"]:
                al = alignment(fixtures, c["code"], c["seasons"][-1], clubs)
                if al:
                    c["alignment"] = al
        except Exception:
            pass
    # club -> league: the named competition with the most of its fixtures each season
    club_league = {}
    for fx in fixtures:
        for cid in (fx["home"], fx["away"]):
            club_league.setdefault((fx["season"], cid), {}).setdefault(fx["comp"], 0)
            club_league[(fx["season"], cid)][fx["comp"]] += 1
    league_of = {}
    for (season, cid), cnt in club_league.items():
        league_of.setdefault(str(cid), {})[str(season)] = max(cnt.items(), key=lambda kv: kv[1])[0]
    # junior drafts made during the save: name them from the drafting club's league
    for R_ in people.values():
        for r in R_.get("drafted", []):
            if r[4] != "Junior draft":
                continue
            by = league_of.get(str(r[3]), {})
            lg = (comps.get(str(by[max(by)]), {}).get("name") or "") if by else ""
            r[4] = ("OHL Priority Selection" if "OHL" in lg else "QMJHL Draft" if ("QMJHL" in lg or "LHJMQ" in lg)
                    else "WHL Bantam Draft" if "WHL" in lg else "Junior draft")
    # names for the leagues in career lines: the league their clubs play in now (league 0 is the main league)
    import collections as _c
    votes = _c.defaultdict(_c.Counter)
    for R_ in people.values():
        for r in R_.get("career", []):
            by = league_of.get(str(r[1]), {})
            if by:
                nm_ = (comps.get(str(by[max(by)]), {}) or {}).get("name")
                if nm_ and "Playoff" not in nm_:
                    votes[r[2]][nm_] += r[4]
    league_names = {str(k): v.most_common(1)[0][0] for k, v in votes.items() if v}
    if db is not None:                       # career lines store the database competition id minus one
        try:
            for cid, (_full, short) in competition_names(db).items():
                if not any(w in short or w in _full for w in ("Conference", "Division")):
                    league_names.setdefault(str(cid - 1), short)
        except Exception:
            pass
    league_names.setdefault("0", "NHL")
    staff = {}
    if people:
        say("Reading club staff", 92)
        try:
            staff = parse_staff(db, sv.read("contract.dat") if "contract.dat" in sv.sections else None, fx_clubs)
        except Exception:
            staff = {}
    rights = {}
    if people and "player_rights_manager.dat" in sv.sections:
        say("Reading player rights", 95)
        try:
            rights = parse_rights(sv.read("player_rights_manager.dat"),
                                  set(int(k) for k in people), set(clubs))
        except Exception:
            rights = {}
        for pid_, rr in rights.items():
            if str(pid_) in people:
                people[str(pid_)]["rights"] = rr
    picks = []
    if "draft_manager.dat" in sv.sections:
        say("Reading draft picks", 98)
        try:
            picks = [p for p in parse_picks(sv.read("draft_manager.dat"), clubs) if p[0] in fx_clubs]
        except Exception:
            picks = []
    league_rules, club_money = {}, {}
    if db is not None:
        say("Reading league rules and club cap figures", 99)
        try:
            league_rules = {str(k): v for k, v in parse_league_rules(db).items()}
            for v in league_rules.values():
                v["rules"] = {str(k): x for k, x in v["rules"].items()}
        except Exception:
            league_rules = {}
        try:
            if "finance.dat" in sv.sections:
                club_money = {str(k): v for k, v in parse_club_money(sv.read("finance.dat"), list(fx_clubs)).items()}
        except Exception:
            club_money = {}
    club_fin, affiliates, club_gm = {}, {}, {}
    try:
        if "finance.dat" in sv.sections:
            club_fin = {str(k): v for k, v in parse_club_finances(sv.read("finance.dat"), list(fx_clubs)).items()}
    except Exception:
        club_fin = {}
    try:
        if "affilation_manager.dat" in sv.sections:
            affiliates = {str(k): v for k, v in parse_affiliates(sv.read("affilation_manager.dat"), list(fx_clubs)).items()}
    except Exception:
        affiliates = {}
    try:
        if db is not None and staff:
            mgr = _save_manager_name(sv.read("general.dat")) if "general.dat" in sv.sections else None
            club_gm = {str(k): v for k, v in parse_club_gm(db, list(fx_clubs), {int(k): v for k, v in staff.items()}, mgr).items()}
    except Exception:
        club_gm = {}
    dates = [g["date"] for g in games.values() if g["date"]] + [fx["date"] for fx in fixtures if fx.get("played")]
    pack = dict(format=PACK_FORMAT, version=PACK_VERSION, created=_dt.datetime.now().isoformat(timespec="seconds"),
                save_name=os.path.basename(save_path), last_game=max(dates) if dates else None,
                skater_attrs=SKATER_ATTRS, goalie_attrs=GOALIE_ATTRS, row_fields=ROW_FIELDS,
                event_types=EVENT_TYPES, penalty_names=PENALTY_NAMES, injury_types=injury_types,
                competitions=comps, clubs=club_out, club_league=league_of,
                move_types=MOVE_TYPES, league_names=league_names, skater_career_fields=SKATER_CAREER_FIELDS,
                skater_more_fields=SKATER_MORE_FIELDS, picks=picks, other_moves=other_moves, trade_picks=trade_picks, awards=awards, allstars=allstars, hall_of_fame=hof, retiring=retiring, iihf_rankings=iihf, iss_rankings=iss, arenas=arenas,
                staff={str(k): v for k, v in staff.items()},
                league_rules=league_rules, rule_names={str(k): v for k, v in RULE_NAMES.items()}, club_money=club_money,
                club_finances=club_fin, affiliates=affiliates, club_gm=club_gm,
                gm_history=_gm_history(club_gm, max(dates) if dates else None),
                team_status={str(k): v for k, v in TEAM_STATUS.items()}, bonus_slots=BONUS_SLOTS,
                goalie_career_fields=GOALIE_CAREER_FIELDS, fixtures=fixtures, games=games, players=players, people=people,
                read_seconds=round(time.time() - t0, 1))
    _drop_future_moves(pack)
    stamp_identity(pack)
    say("Done", 100)
    check_pack(pack)
    return pack


def _drop_future_moves(pack):
    """The transfer scan tests every offset, and a few false hits pass its checks with a far-future date
    (2048-01-01 in a 2037 save). A real move is never more than a year past the save's last game, so drop those."""
    lg = pack.get("last_game")
    if not lg:
        return
    cut = f"{int(lg[:4]) + 1}{lg[4:]}"
    for P in (pack.get("people") or {}).values():
        if P.get("moves"):
            P["moves"] = [m for m in P["moves"] if m[0] <= cut]
            if not P["moves"]:
                del P["moves"]
    for k in ("other_moves", "trade_picks"):
        if pack.get(k):
            pack[k] = [m for m in pack[k] if m[0] <= cut]


# ------------------------------------------------------------------------------------------- league identity
# Beside the program: in the one-file exe __file__ is a temp folder deleted after each run, so use the exe's own
# folder there (otherwise every pack got a new league ID and pack number 1).
_HOME = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
IDENTITY_FILE = os.path.join(_HOME, "league_data", "league_identity.json")


def _fingerprint(pack, n=400):
    pl = pack.get("players") or {}
    return {k: pl[k].get("name") for k in sorted(pl, key=lambda x: int(x) if str(x).isdigit() else 0)[:n] if pl[k].get("name")}


def stamp_identity(pack, path=None):
    """Give the pack this league's ID and a pack number (host side, League version).
    * league_id: made once, the first time a pack is built from this game; a save from a DIFFERENT game
      (other players under the same ids) gets a new ID, so packs from two leagues are never mixed up.
    * pack_no: counts up each time a pack is built from a newer point in the season (rebuilding the
      same save keeps the same number), so the player app knows which pack is newer without trusting dates."""
    import uuid
    path = path or IDENTITY_FILE
    try:
        ident = json.load(open(path, encoding="utf-8"))
    except Exception:
        ident = {}
    fp = _fingerprint(pack)
    old = ident.get("fingerprint") or {}
    common = [k for k in fp if k in old]
    same = bool(ident.get("league_id")) and (not common or sum(1 for k in common if fp[k] == old[k]) >= 0.8 * len(common))
    if not same:
        ident = {"league_id": uuid.uuid4().hex[:12], "pack_no": 0, "last_game": None}
    if pack.get("last_game") != ident.get("last_game") or not ident.get("pack_no"):
        ident["pack_no"] = int(ident.get("pack_no") or 0) + 1
    ident["last_game"] = pack.get("last_game")
    ident["fingerprint"] = fp
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ident, f)
    pack["league_id"] = ident["league_id"]
    pack["pack_no"] = ident["pack_no"]
    return pack


def check_pack(pack):
    """Refuse to produce a pack that holds anything outside the allow-list."""
    bad = [k for k in HIDDEN if k in pack.get("skater_attrs", []) or k in pack.get("goalie_attrs", [])]
    if bad:
        raise ValueError("Hidden attributes in the pack: " + ", ".join(bad))
    if pack.get("skater_attrs") != SKATER_ATTRS or pack.get("goalie_attrs") != GOALIE_ATTRS:
        raise ValueError("Unexpected attribute list in the pack")
    n_s, n_g = len(SKATER_ATTRS), len(GOALIE_ATTRS)
    for pid, P in pack.get("players", {}).items():
        for _d, s in P.get("snaps", []):
            if len(s) != (n_g if P.get("goalie") else n_s):
                raise ValueError(f"Snapshot of player {pid} has the wrong number of values")
    allowed = {"name", "dob", "club", "contracted", "contract_end", "nation", "nationality", "height_cm", "weight_kg",
               "shoots", "positions", "goalie", "attrs", "salary", "cap_hit", "contract", "injury", "moves", "drafted", "born_in", "likes",
               "career", "rights"}
    for pid, R_ in pack.get("people", {}).items():
        extra = set(R_) - allowed
        if extra:
            raise ValueError(f"Player {pid} carries fields outside the allow-list: {sorted(extra)}")
        if len(R_.get("attrs", [])) != (n_g if R_.get("goalie") else n_s):
            raise ValueError(f"Player {pid} has the wrong number of attributes")
    for row in pack.get("iss_rankings") or []:          # rank order only: never a score
        if len(row) != 2 or not all(isinstance(v, int) for v in row):
            raise ValueError("ISS rankings carry more than rank and person id")
    staff_ok = {"name", "dob", "club", "job", "nation", "contract_end", "salary"}
    for sid, S in (pack.get("staff") or {}).items():
        extra = set(S) - staff_ok
        if extra:
            raise ValueError(f"Staff {sid} carries fields outside the allow-list: {sorted(extra)}")
    return True


# ------------------------------------------------------------------------------------------- files / archive
def save_pack(pack, path):
    data = json.dumps(pack, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=6) as f:
        f.write(data)
    return os.path.getsize(path)


def load_pack(path, archive=False):
    with gzip.open(path, "rb") as f:
        pack = json.loads(f.read().decode("utf-8"))
    if pack.get("format") != PACK_FORMAT:
        raise ValueError("Not an EHM Companion league stats pack")
    if archive:                                         # this PC's own archive: drop anything an older version mixed up
        n_s, n_g = len(SKATER_ATTRS), len(GOALIE_ATTRS)
        pl = pack.get("players", {})
        for pid in [k for k, A in pl.items() if any(len(s) != (n_g if A.get("goalie") else n_s)
                                                     for _d, s in A.get("snaps", []))]:
            del pl[pid]
    check_pack(pack)
    return pack


def merge_into_archive(archive, pack):
    """Add a pack to the archive kept on this PC, so seasons the game later drops are not lost.
    Newer data wins for the same game / fixture; player snapshots are merged by date."""
    if archive and not same_game(archive, pack):
        archive = None                                  # a pack from another game: start a new archive
    if not archive:
        archive = dict(format=PACK_FORMAT, version=PACK_VERSION, skater_attrs=SKATER_ATTRS, goalie_attrs=GOALIE_ATTRS,
                       row_fields=ROW_FIELDS, event_types=EVENT_TYPES, penalty_names=PENALTY_NAMES,
                       competitions={}, clubs={}, club_league={}, fixtures=[], games={}, players={})
    old_picks = {(p[0], p[2], p[3]): p[1] for p in archive.get("picks") or []}
    old_day = archive.get("last_game")
    for k in ("created", "save_name", "last_game", "injury_types", "league_names", "move_types",
              "skater_career_fields", "goalie_career_fields", "skater_more_fields", "picks", "staff", "trade_picks", "awards", "allstars", "hall_of_fame", "iihf_rankings", "iss_rankings", "arenas"):
        archive[k] = pack.get(k) or archive.get(k)
    archive["retiring"] = pack.get("retiring") or {}       # who is set to retire: the newest save decides
    # pick owner changes between two packs: [original club, year, round, old owner, new owner, after, by]
    if old_picks and pack.get("picks"):
        moves = archive.setdefault("pick_moves", [])
        for o, w, y, r in pack["picks"]:
            was = old_picks.get((o, y, r))
            if was is not None and was != w:
                moves.append([o, y, r, was, w, old_day, pack.get("last_game")])
    archive["clubs"].update(pack.get("clubs", {}))
    for cid, by in pack.get("club_league", {}).items():
        archive["club_league"].setdefault(cid, {}).update(by)
    for code, c in pack.get("competitions", {}).items():
        old = archive["competitions"].get(code)
        if old:
            c = dict(c); c["seasons"] = sorted(set(old.get("seasons", [])) | set(c.get("seasons", [])))
            c["name"] = c.get("name") or old.get("name")
        archive["competitions"][code] = c
    fx = {(f["season"], f["mid"], f["home"]): f for f in archive["fixtures"]}
    for f in pack.get("fixtures", []):
        fx[(f["season"], f["mid"], f["home"])] = f
    archive["fixtures"] = sorted(fx.values(), key=lambda f: (f.get("date") or "", f["mid"]))
    archive["games"].update(pack.get("games", {}))
    if pack.get("people"):
        archive["people"] = pack["people"]          # the newest save always describes everyone
    for pid, P in pack.get("players", {}).items():
        A = archive["players"].get(pid)
        if A is None or (A.get("name") and P.get("name") and A["name"] != P["name"]) \
                or bool(A.get("goalie")) != bool(P.get("goalie")):
            A = archive["players"][pid] = dict(name=P.get("name"), goalie=P.get("goalie"), snaps=[])   # new person
        A["name"] = P.get("name") or A.get("name"); A["goalie"] = P.get("goalie", A.get("goalie"))
        A["dob"] = P.get("dob") or A.get("dob")
        if "injury" in P or "injuries" in P:
            A["injury"] = P.get("injury")
            seen = {tuple(x) for x in A.get("injuries", [])}
            A["injuries"] = sorted(seen | {tuple(x) for x in P.get("injuries", [])})
            A["injuries"] = [list(x) for x in A["injuries"]]
        by = {d: s for d, s in A.get("snaps", [])}
        for d, s in P.get("snaps", []):
            by[d] = s
        merged = []; last = None
        for d in sorted(by):
            if by[d] != last:
                merged.append([d, by[d]]); last = by[d]
        A["snaps"] = merged
    for k in ("other_moves", "pick_moves"):
        if pack.get(k) is not None and k == "other_moves":
            archive[k] = pack[k]
    n_s, n_g = len(SKATER_ATTRS), len(GOALIE_ATTRS)
    for pid in [k for k, A in archive["players"].items()           # anything mixed up by an older version
                if any(len(s) != (n_g if A.get("goalie") else n_s) for _d, s in A.get("snaps", []))]:
        del archive["players"][pid]
    if pack.get("league_id"):                          # keep the league identity of the newest pack
        archive["league_id"] = pack["league_id"]; archive["pack_no"] = pack.get("pack_no")
    if pack.get("calibration"):                        # and the newest pack's level scale
        archive["calibration"] = pack["calibration"]
    for k in ("league_rules", "rule_names", "club_money", "club_finances", "affiliates", "club_gm", "news_lock"):  # rules and cap figures: the newest pack's
        if pack.get(k):
            archive[k] = pack[k]
    gh = archive.setdefault("gm_history", {})          # who ran each club, per draft year: picks follow the person
    for yr, by in (pack.get("gm_history") or {}).items():
        gh.setdefault(yr, {}).update(by)
    return archive


def same_game(archive, pack):
    """True when the pack comes from the same game as the archive: the same players under the same ids."""
    if archive.get("last_game") and pack.get("last_game") and pack["last_game"] < archive["last_game"]:
        return False                                    # an older save: another game, or the league was rolled back
    a, b = archive.get("players", {}), pack.get("players", {})
    common = [k for k in b if k in a and a[k].get("name") and b[k].get("name")]
    if len(common) < 50:
        return True if not b or not a else len(common) > 0.5 * min(len(a), len(b))
    same = sum(1 for k in common if a[k]["name"] == b[k]["name"])
    return same >= 0.8 * len(common)


# ------------------------------------------------------------------------------------------------------- CLI
def _info(pack):
    print(f"Pack from {pack.get('save_name')}  (made {pack.get('created')}, last game {pack.get('last_game')})")
    print(f"  fixtures {len(pack['fixtures'])}, box scores {len(pack['games'])}, players {len(pack['players'])}, "
          f"clubs {len(pack['clubs'])}")
    for code, c in sorted(pack["competitions"].items(), key=lambda kv: -kv[1]["games"]):
        print(f"  {c.get('name') or 'competition ' + code:32s} games {c['games']:5d}  teams {len(c['teams']):3d}  "
              f"seasons {c['seasons'][0]}-{c['seasons'][-1]}  {'full detail' if c.get('full_detail') else 'results only'}")


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "export":
        pk = build_pack(sys.argv[2], progress=lambda m: print(m, flush=True))
        size = save_pack(pk, sys.argv[3])
        _info(pk); print(f"Wrote {sys.argv[3]} ({size / 1e6:.1f} MB) in {pk['read_seconds']} s")
    elif len(sys.argv) >= 3 and sys.argv[1] == "info":
        _info(load_pack(sys.argv[2]))
    else:
        print(__doc__)
