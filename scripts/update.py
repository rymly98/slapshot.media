"""Slapshot Media daily site update. Runs on GitHub Actions.

morning (before noon ET): log yesterday's results, load the next game day, refresh lines
evening:                   refresh lines only

Writes data.json. The site (index.html) reads it. Never changes the formula.
"""
import json, os, re, sys, unicodedata, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data.json")
PICKS = os.path.join(ROOT, "data", "picks.json")
ODDS_KEY = os.environ.get("ODDS_API_KEY", "")
BOOKS = {"betmgm": "V", "fanduel": "E", "draftkings": "B"}

NICK = {"ducks": "ANA", "bruins": "BOS", "sabres": "BUF", "flames": "CGY", "hurricanes": "CAR", "blackhawks": "CHI",
        "avalanche": "COL", "blue jackets": "CBJ", "stars": "DAL", "red wings": "DET", "oilers": "EDM", "panthers": "FLA",
        "kings": "LAK", "wild": "MIN", "canadiens": "MTL", "predators": "NSH", "devils": "NJD", "islanders": "NYI",
        "rangers": "NYR", "senators": "OTT", "flyers": "PHI", "penguins": "PIT", "sharks": "SJS", "kraken": "SEA",
        "blues": "STL", "lightning": "TBL", "maple leafs": "TOR", "mammoth": "UTA", "utah": "UTA", "canucks": "VAN",
        "golden knights": "VGK", "capitals": "WSH", "jets": "WPG"}


def abbr(name):
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    for k in sorted(NICK, key=len, reverse=True):  # "golden knights" before "knights", "maple leafs" etc.
        if k in n:
            return NICK[k]
    return None


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "slapshot-media-site/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fmt_time(utc):
    t = datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(ET)
    return t.strftime("%-I:%M %p")


def label(day, n, opening=False):
    d = datetime.strptime(day, "%Y-%m-%d")
    s = d.strftime("%a %b ") + str(d.day)
    return f"{s}{' · Opening night' if opening else ''} · {n} game{'s' if n != 1 else ''} · times ET"


# ---------- model (only used after the saved October picks run out) ----------
BASE_FILE = os.path.join(ROOT, "data", "scores-2025-26.json")
SPLIT_FROM = "2026-11-01"  # the model since Dec 26, 2026: this season's home/road splits from Nov 1 on (October dropped)
SPLITS = {}                 # {team: [home GF/G, home GA/G, road GF/G, road GA/G]}, built from data["R"] each morning
BASE_FROM = "2026-02-01"   # last season Feb-Apr; used by the Nov 1-25 blend (kept for tests). From Nov 26: this season only


def blend_base():
    """Last season's Feb-Apr home/road totals per team: {team: {"h": [gf, ga, gp], "r": [gf, ga, gp]}}."""
    b = {}
    for g in json.load(open(BASE_FILE))["games"]:
        if g["d"] < BASE_FROM or g.get("as") is None or g.get("state") not in ("OFF", "FINAL"):
            continue
        a, h = g["a"], g["h"]
        b.setdefault(a, {"h": [0, 0, 0], "r": [0, 0, 0]}); b.setdefault(h, {"h": [0, 0, 0], "r": [0, 0, 0]})
        b[a]["r"][0] += g["as"]; b[a]["r"][1] += g["hs"]; b[a]["r"][2] += 1
        b[h]["h"][0] += g["hs"]; b[h]["h"][1] += g["as"]; b[h]["h"][2] += 1
    return b


def splits_since(data, start=SPLIT_FROM):
    """Home/road GF and GA per game from every logged final since `start`: {team: [hGF, hGA, rGF, rGA]}."""
    t = {}
    for r in data.get("R", []):
        if r["d"] < start:
            continue
        m = re.match(r"(\w+) (\d+) - (\w+) (\d+)", r["f"])
        if not m:
            continue
        a, ag, h, hg = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
        t.setdefault(h, [0, 0, 0, 0, 0, 0]); t.setdefault(a, [0, 0, 0, 0, 0, 0])
        t[h][0] += hg; t[h][1] += ag; t[h][2] += 1
        t[a][3] += ag; t[a][4] += hg; t[a][5] += 1
    pg = lambda n, d: round(n / d, 3) if d else 0
    return {k: [pg(v[0], v[2]), pg(v[1], v[2]), pg(v[3], v[5]), pg(v[4], v[5])] for k, v in t.items() if v[2] and v[5]}


def model_games(day, split=True):
    """Formula from the playbook. Default (since Nov 26, 2026): this season's home/road GF/GA only.
    split="blend" = last season's Feb-Apr plus this season (used Nov 1-25); split=False = overall GF/GA."""
    sched = [g for g in get(f"https://api-web.nhle.com/v1/score/{day}").get("games", [])
             if g.get("gameType", 2) == 2]
    if not sched:
        return []
    st = {}
    sday = min(day, datetime.now(ET).date().isoformat())  # never ask for standings from the future
    for t in get(f"https://api-web.nhle.com/v1/standings/{sday}")["standings"]:
        a = t["teamAbbrev"]["default"] if isinstance(t["teamAbbrev"], dict) else t["teamAbbrev"]
        st[a] = t
    base = blend_base() if split == "blend" else {}
    z = {"h": [0, 0, 0], "r": [0, 0, 0]}
    out = []
    for g in sched:
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        A, H = st[a], st[h]
        if split == "blend":
            ba, bh = base.get(a, z)["r"], base.get(h, z)["h"]
            rg, hgp = max(ba[2] + A["roadGamesPlayed"], 1), max(bh[2] + H["homeGamesPlayed"], 1)
            a_gf = (ba[0] + A["roadGoalsFor"]) / rg; a_ga = (ba[1] + A["roadGoalsAgainst"]) / rg
            h_gf = (bh[0] + H["homeGoalsFor"]) / hgp; h_ga = (bh[1] + H["homeGoalsAgainst"]) / hgp
        elif split and a in SPLITS and h in SPLITS:   # since Dec 26: Nov 1 on only
            a_gf, a_ga = SPLITS[a][2], SPLITS[a][3]
            h_gf, h_ga = SPLITS[h][0], SPLITS[h][1]
        elif split:
            a_gf = A["roadGoalsFor"] / max(A["roadGamesPlayed"], 1); a_ga = A["roadGoalsAgainst"] / max(A["roadGamesPlayed"], 1)
            h_gf = H["homeGoalsFor"] / max(H["homeGamesPlayed"], 1); h_ga = H["homeGoalsAgainst"] / max(H["homeGamesPlayed"], 1)
        else:
            a_gf = A["goalFor"] / max(A["gamesPlayed"], 1); a_ga = A["goalAgainst"] / max(A["gamesPlayed"], 1)
            h_gf = H["goalFor"] / max(H["gamesPlayed"], 1); h_ga = H["goalAgainst"] / max(H["gamesPlayed"], 1)
        ag = (a_gf + h_ga) / 2
        hg = (h_gf + a_ga) / 2
        ap = round(ag / (ag + hg) * 100, 1)
        out.append({"t": fmt_time(g["startTimeUTC"]), "a": a, "h": h, "ag": round(ag, 2), "hg": round(hg, 2),
                    "ap": ap, "hp": round(100 - ap, 1)})
    return out


def games_for(day, picks):
    if day in picks:
        return [dict(g) for g in picks[day]]
    if day > max(picks):
        return model_games(day)
    return []


def next_game_day(today, picks):
    for i in range(0, 14):
        d = (today + timedelta(days=i)).isoformat()
        if games_for(d, picks):
            return d
    return None


# ---------- results ----------
def log_results(data, day):
    shown = {(g["a"], g["h"]): g for g in data["games"]} if data.get("gameday") == day else {}
    if not shown:
        return 0
    done = {(r["d"], r["a"], r["h"]) for r in data["R"]}
    added = 0
    for g in get(f"https://api-web.nhle.com/v1/score/{day}").get("games", []):
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        if (a, h) not in shown or (day, a, h) in done or g.get("gameState") not in ("OFF", "FINAL"):
            continue
        s = shown[(a, h)]
        sa, sh = g["awayTeam"]["score"], g["homeTeam"]["score"]
        per = (g.get("gameOutcome") or {}).get("lastPeriodType", "REG")
        fav = lambda k: (s.get("b", {}).get(k) or [None])[0]
        rec = {"d": day, "a": a, "h": h,
               "s": None if s["ap"] == s["hp"] else (s["h"] if s["hp"] > s["ap"] else s["a"]),
               "w": a if sa > sh else h,
               "f": f"{a} {sa} - {h} {sh}" + ("" if per == "REG" else f" {per}")}
        for k in ("V", "E", "B"):
            f = fav(k)
            rec[k] = None if f in (None, "Pick'em") else f
        data["R"].append(rec)
        added += 1
    return added


# ---------- lines ----------
def refresh_lines(data):
    if not ODDS_KEY:
        raise RuntimeError("ODDS_API_KEY secret is missing")
    odds = get("https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/?apiKey=" + ODDS_KEY +
               "&bookmakers=betmgm,fanduel,draftkings&markets=h2h&oddsFormat=american")
    day = data["gameday"]
    idx = {(g["a"], g["h"]): g for g in data["games"]}
    hit = 0
    for ev in odds:
        a, h = abbr(ev["away_team"]), abbr(ev["home_team"])
        if (a, h) not in idx:
            continue
        et_day = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")).astimezone(ET).date().isoformat()
        if et_day != day:
            continue
        g = idx[(a, h)]
        b = dict(g.get("b") or {})
        for bk in ev.get("bookmakers", []):
            k = BOOKS.get(bk["key"])
            if not k:
                continue
            m = next((m for m in bk.get("markets", []) if m["key"] == "h2h"), None)
            if not m:
                continue
            pr = {abbr(o["name"]): o["price"] for o in m["outcomes"]}
            if a not in pr or h not in pr:
                continue
            fmt = lambda p: f"+{p}" if p > 0 else str(p)
            if pr[a] == pr[h]:
                b[k] = ["Pick'em", fmt(pr[a])]
            else:
                t = a if pr[a] < pr[h] else h
                b[k] = [t, fmt(pr[t])]
        g["b"] = b
        hit += 1
    return hit


# ---------- team leaders (goals / assists / points) ----------
def leader_season(day):
    d = datetime.strptime(day, "%Y-%m-%d")
    start = d.year if d.month >= 9 else d.year - 1
    if d.month == 9 or (d.month == 10 and d.day <= 6):   # first week of the season: last season's leaders
        start -= 1
    return f"{start}{start + 1}", f"{start}-{str(start + 1)[2:]}"


def add_leaders(data):
    sid, lbl = leader_season(data["gameday"])
    teams = {t for g in data["games"] for t in (g["a"], g["h"])}
    lead = {}
    for t in teams:
        # per-team feed: every skater who has played for this team (the league-wide summary feed caps at 100 rows)
        sk = get(f"https://api-web.nhle.com/v1/club-stats/{t}/{sid}/2").get("skaters", [])
        ro = get(f"https://api-web.nhle.com/v1/roster/{t}/current")
        ids = {p["id"] for k in ("forwards", "defensemen") for p in ro.get(k, [])}
        pl = [s for s in sk if s["playerId"] in ids] or sk
        if not pl:
            continue
        last = lambda r: r["lastName"]["default"]
        dup = {l for l in map(last, pl) if sum(last(x) == l for x in pl) > 1}
        name = lambda r: (r["firstName"]["default"][0] + ". " + last(r)) if last(r) in dup else last(r)

        def top(k):
            # every player tied for the team lead is listed (up to 3), best points first
            hi = max(r[k] for r in pl)
            tied = sorted([r for r in pl if r[k] == hi], key=lambda r: -r["points"])
            names = " / ".join(name(r) for r in tied[:3]) + (f" +{len(tied) - 3}" if len(tied) > 3 else "")
            return [names, hi]
        lead[t] = {"g": top("goals"), "a": top("assists"), "p": top("points")}
    for g in data["games"]:
        g["lead"] = {"a": lead.get(g["a"]), "h": lead.get(g["h"]), "season": lbl}
    return len(lead)


def add_team_stats(data):
    """This season's team stats for The Numbers dropdown: W, L, OTL, GF/G, GA/G, PP%, PK%."""
    sid, lbl = leader_season(data["gameday"])
    base = "https://api.nhle.com/stats/rest/en/team/summary"
    exp = f"cayenneExp=seasonId={sid}%20and%20gameTypeId=2"
    sort = "sort=%5B%7B%22property%22:%22points%22,%22direction%22:%22DESC%22%7D%5D"
    variants = [  # the stats feed sometimes starts rejecting one form of the query (HTTP 400): try the forms NHL.com uses
        f"{base}?isAggregate=false&isGame=false&limit=-1&{exp}",
        f"{base}?isAggregate=false&isGame=false&{sort}&start=0&limit=50&{exp}",
        f"{base}?isAggregate=false&isGame=false&{sort}&start=0&limit=50&factCayenneExp=gamesPlayed%3E=1&{exp}",
        f"{base}?{exp}",
    ]
    errs = []
    try:
        tri = {t["id"]: t["triCode"] for t in get("https://api.nhle.com/stats/rest/en/team")["data"]}
    except Exception as e:
        tri, errs = {}, [f"team list: {http_err(e)}"]
    for url in variants if tri else []:
        try:
            rows = get(url)["data"]
        except Exception as e:
            errs.append(http_err(e))
            continue
        S = {}
        for r in rows:
            ab = tri.get(r["teamId"])
            if ab:
                S[ab] = [r["wins"], r["losses"], r["otLosses"], round(r["goalsForPerGame"], 2), round(r["goalsAgainstPerGame"], 2),
                         round((r["powerPlayPct"] or 0) * 100, 1), round((r["penaltyKillPct"] or 0) * 100, 1)]
        if len(S) >= 32:
            data["S"], data["Sseason"] = S, lbl
            return len(S)
        errs.append(f"only {len(S)} teams")
    # fallback: record + goals per game from the standings feed (a different NHL host);
    # PP%/PK% added up from every game's box score on that same host; the last good PP%/PK% only if that fails too
    old = data.get("S") if data.get("Sseason") == lbl else {}
    S = {}
    for r in get("https://api-web.nhle.com/v1/standings/now")["standings"]:
        ab, gp = r["teamAbbrev"]["default"], r["gamesPlayed"] or 0
        prev = (old or {}).get(ab) or [0] * 7
        S[ab] = [r["wins"], r["losses"], r["otLosses"], round(r["goalFor"] / gp, 2) if gp else 0,
                 round(r["goalAgainst"] / gp, 2) if gp else 0, prev[5], prev[6]]
    if len(S) < 32:
        raise RuntimeError(f"stats feed: {'; '.join(errs)}; standings fallback had {len(S)} teams")
    try:
        thru, T = add_special_teams(data, lbl)
        for ab, (ppg, ppo, shga, sho) in T.items():
            if ab in S:
                S[ab][5] = round(100 * ppg / ppo, 1) if ppo else 0
                S[ab][6] = round(100 * (1 - shga / sho), 1) if sho else 0
        data["S"], data["Sseason"] = S, lbl
        return f"{len(S)} team(s) (standings + box scores thru {thru}; stats feed down: {errs[0]})"
    except Exception as e:
        data["S"], data["Sseason"] = S, lbl
        raise PartialStats(f"{len(S)} team(s) from standings, PP/PK kept from last good pull "
                           f"(stats feed: {errs[0]}; box scores: {e})")


def special_teams(gid):
    """[(away PP goals, away PP chances), (home PP goals, home PP chances)] from a game's right-rail team stats."""
    rr = get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/right-rail")
    for s in rr.get("teamGameStats", []):
        if s.get("category") in ("powerPlay", "powerPlayConversion") and "/" in str(s.get("awayValue")):
            a, h = (str(s[k]).split("/") for k in ("awayValue", "homeValue"))
            return (int(a[0]), int(a[1])), (int(h[0]), int(h[1]))
    raise RuntimeError(f"no powerPlay in right-rail for game {gid}")


def add_special_teams(data, lbl):
    """Running PP/PK totals per team this season, from every final regular-season game. Fetches only new days.
    PST = {"season", "thru", "t": {team: [PP goals, PP chances, PP goals allowed, times shorthanded]}}"""
    from concurrent.futures import ThreadPoolExecutor
    pst = data.get("PST")
    if not pst or pst.get("season") != lbl:
        start = (data.get("RG") or {}).get("g", [[None]])[0][0] or "2026-09-29"
        pst = {"season": lbl, "thru": (datetime.strptime(start, "%Y-%m-%d").date() - timedelta(days=1)).isoformat(), "t": {}}
    data["PST"] = pst   # keep finished days even if a later day fails
    d = datetime.strptime(pst["thru"], "%Y-%m-%d").date() + timedelta(days=1)
    end = datetime.now(ET).date() - timedelta(days=1)
    with ThreadPoolExecutor(8) as ex:
        while d <= end:
            day = d.isoformat()
            games = [g for g in get(f"https://api-web.nhle.com/v1/score/{day}").get("games", []) if g.get("gameType") == 2]
            if any(g.get("gameState") not in ("OFF", "FINAL") for g in games):
                break
            res = list(ex.map(lambda g: special_teams(g["id"]), games))
            for g, ((apg, apo), (hpg, hpo)) in zip(games, res):
                a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
                for t, pg, po, og, oo in ((a, apg, apo, hpg, hpo), (h, hpg, hpo, apg, apo)):
                    row = pst["t"].setdefault(t, [0, 0, 0, 0])
                    row[0] += pg; row[1] += po; row[2] += og; row[3] += oo
            pst["thru"] = day
            d += timedelta(days=1)
    if len(pst["t"]) < 32:
        raise RuntimeError(f"box-score totals for only {len(pst['t'])} teams")
    return pst["thru"], pst["t"]


class PartialStats(Exception):
    pass


def http_err(e):
    """The error plus the first bit of the response body, so the commit message says what the feed objected to."""
    body = ""
    if hasattr(e, "read"):
        try:
            body = e.read().decode("utf-8", "replace").strip().replace("\n", " ")[:160]
        except Exception:
            pass
    return f"{e}{' — ' + body if body else ''}"


def add_standings(data):
    """Standings tab: every team's conference, division, GP, W, L, OTL, points, in NHL.com order."""
    rows = get("https://api-web.nhle.com/v1/standings/now")["standings"]
    t = [[r["teamAbbrev"]["default"], r["conferenceAbbrev"], r["divisionAbbrev"], r["gamesPlayed"],
          r["wins"], r["losses"], r["otLosses"], r["points"],
          r.get("divisionSequence"), r.get("wildcardSequence"), r.get("conferenceSequence"),
          r.get("regulationWins"), round(r.get("pointPctg") or 0, 3)] for r in rows]
    if len(t) >= 32:
        data["ST"] = {"asof": rows[0].get("date") or datetime.now(ET).date().isoformat(), "t": t}
        # home/road splits per game: [home GF, home GA, road GF, road GA]. Since Dec 26: Nov 1 on (SPLITS); full season as fallback
        pg = lambda n, d: round(n / d, 3) if d else 0
        full = {r["teamAbbrev"]["default"]: [pg(r["homeGoalsFor"], r["homeGamesPlayed"]), pg(r["homeGoalsAgainst"], r["homeGamesPlayed"]),
                                             pg(r["roadGoalsFor"], r["roadGamesPlayed"]), pg(r["roadGoalsAgainst"], r["roadGamesPlayed"])] for r in rows}
        data["SP"] = {k: SPLITS.get(k, v) for k, v in full.items()}
        data["SPfrom"] = SPLIT_FROM
    return len(t)


def add_race(data):
    """Points race: every final regular-season game as [date, away, home, away pts, home pts]. Fetches only new days."""
    rg = data.get("RG") or {"thru": "2026-09-28", "g": []}
    d = datetime.strptime(rg["thru"], "%Y-%m-%d").date() + timedelta(days=1)
    end = datetime.now(ET).date() - timedelta(days=1)
    while d <= end:
        day, new = d.isoformat(), []
        games = [g for g in get(f"https://api-web.nhle.com/v1/score/{day}").get("games", []) if g.get("gameType") == 2]
        if any(g.get("gameState") not in ("OFF", "FINAL") for g in games):
            break
        for g in games:
            a, h = g["awayTeam"], g["homeTeam"]
            ot = (g.get("gameOutcome") or {}).get("lastPeriodType") in ("OT", "SO")
            aw = a["score"] > h["score"]
            new.append([day, a["abbrev"], h["abbrev"], 2 if aw else (1 if ot else 0), 0 if aw and not ot else (1 if aw else 2)])
        rg["g"] += new
        rg["thru"] = day
        d += timedelta(days=1)
    data["RG"] = rg
    return rg["thru"], len(rg["g"])


def add_playoff_odds(data, sims=10000):
    """Playoff odds: play out every remaining game `sims` times with the model's win % (this season's home/road GF/GA),
    OT/SO at this season's league rate (loser gets a point). Top 3 per division + 2 wild cards per conference."""
    import random
    S, ST = data.get("S"), data.get("ST")
    if not S or not ST or len(S) < 32:
        raise RuntimeError("needs team stats + standings")
    rows = {r[0]: r for r in ST["t"]}
    teams = list(rows)
    sched = {}
    for t in teams:
        for g in get(f"https://api-web.nhle.com/v1/club-schedule-season/{t}/now").get("games", []):
            if g.get("gameType") == 2 and g.get("gameState") in ("FUT", "PRE"):
                sched[g["id"]] = (g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"])
    SP = data.get("SP") or {}
    games = []
    for a, h in sched.values():
        if a in SP and h in SP:   # the model since Nov 26: this season's home/road splits
            ag = (SP[a][2] + SP[h][1]) / 2; hg = (SP[h][0] + SP[a][3]) / 2
            games.append((a, h, ag / (ag + hg)))
        elif a in S and h in S:
            ag = (S[a][3] + S[h][4]) / 2; hg = (S[h][3] + S[a][4]) / 2
            games.append((a, h, ag / (ag + hg)))
    gp = sum(r[3] for r in rows.values()) / 2
    ot = (sum(r[6] for r in rows.values()) / gp) if gp else 0.23
    base = {t: rows[t][7] for t in teams}; rwb = {t: (rows[t][11] or 0) for t in teams}
    made = dict.fromkeys(teams, 0); divw = dict.fromkeys(teams, 0); ptsum = dict.fromkeys(teams, 0.0)
    rng = random.Random(2027)
    confs = {}
    for t in teams:
        confs.setdefault(rows[t][1], {}).setdefault(rows[t][2], []).append(t)
    for _ in range(sims):
        pts = dict(base); rw = dict(rwb)
        for a, h, p in games:
            awin = rng.random() < p
            if rng.random() < ot:
                pts[a] += 2 if awin else 1; pts[h] += 1 if awin else 2
            else:
                if awin: pts[a] += 2; rw[a] += 1
                else: pts[h] += 2; rw[h] += 1
        key = {t: (pts[t], rw[t], rng.random()) for t in teams}
        for t in teams: ptsum[t] += pts[t]
        for divs in confs.values():
            inn = []
            for ts in divs.values():
                top = sorted(ts, key=lambda t: key[t], reverse=True)[:3]
                inn += top; divw[top[0]] += 1
            rest = sorted([t for ts in divs.values() for t in ts if t not in inn], key=lambda t: key[t], reverse=True)
            for t in inn + rest[:2]: made[t] += 1
    data["PO"] = {"asof": datetime.now(ET).date().isoformat(), "sims": sims, "games": len(games), "ot": round(ot, 3),
                  "t": {t: [round(made[t] / sims * 100, 1), round(divw[t] / sims * 100, 1), round(ptsum[t] / sims)] for t in teams}}
    return len(games)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ("morning" if datetime.now(ET).hour < 12 else "evening")
    data = json.load(open(DATA))
    picks = json.load(open(PICKS))
    before = json.dumps(data, sort_keys=True)
    today = datetime.now(ET).date()
    notes = []

    if mode == "morning":
        y = (today - timedelta(days=1)).isoformat()
        n = log_results(data, y)
        notes.append(f"logged {n} result(s) for {y}")
    SPLITS.update(splits_since(data))
    if mode == "morning":
        gd = next_game_day(today, picks)
        games = games_for(gd, picks) if gd else []
        # reload when the day changes, or when the picks no longer match the model (e.g. after a model change)
        stale = bool(gd) and [(g["a"], g["ap"]) for g in data.get("games", [])] != [(g["a"], g["ap"]) for g in games]
        if gd and (gd != data.get("gameday") or stale):
            for g in games:
                g["b"] = {}
            data["gameday"] = gd
            data["games"] = games
            data["label"] = label(gd, len(games), opening=(gd == "2026-09-29"))
            notes.append(f"loaded {len(games)} game(s) for {gd}")

    if mode in ("morning", "leaders") or any("lead" not in g for g in data["games"]):
        try:
            notes.append(f"leaders for {add_leaders(data)} team(s)")
        except Exception as e:
            notes.append(f"leaders skipped: {e}")
        try:
            n = add_team_stats(data)
            notes.append(f"team stats for {n}" + (" team(s)" if isinstance(n, int) else ""))
        except PartialStats as e:
            notes.append(f"team stats partial: {e}")
        except Exception as e:
            notes.append(f"team stats skipped: {e}")
    if mode == "morning" or "ST" not in data:
        try:
            notes.append(f"standings for {add_standings(data)} team(s)")
        except Exception as e:
            notes.append(f"standings skipped: {e}")
        try:
            notes.append("race thru %s (%d games)" % add_race(data))
        except Exception as e:
            notes.append(f"race skipped: {e}")
        try:
            notes.append(f"playoff odds over {add_playoff_odds(data)} games")
        except Exception as e:
            notes.append(f"playoff odds skipped: {e}")

    if mode != "leaders":  # a leaders-only rerun never touches the lines logged that morning
        try:
            hit = refresh_lines(data)
            notes.append(f"lines found for {hit}/{len(data['games'])} game(s)")
        except Exception as e:  # keep going; the site still shows the games
            notes.append(f"LINES FAILED: {e}")

    changed = json.dumps(data, sort_keys=True) != before
    if changed:
        data["updated"] = datetime.now(ET).strftime("%Y-%m-%d %H:%M ET")
        with open(DATA, "w") as f:
            json.dump(data, f, indent=1)
    print(("CHANGED: " if changed else "NO CHANGE: ") + "; ".join(notes))
    if any("FAILED" in n for n in notes):
        sys.exit(2)


if __name__ == "__main__":
    main()
