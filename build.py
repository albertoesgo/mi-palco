#!/usr/bin/env python3
"""Mi Grada — data builder.

Fetches fixtures/results/standings/players for:
  Real Madrid (LaLiga + Champions), Real Madrid Baloncesto (Liga Endesa + Euroliga),
  Unicaja (Liga Endesa) and Philadelphia 76ers (NBA),
computes Elo ratings + win probabilities, head-to-head and form,
downloads team logos, and writes data.json + logos/ next to this file.

Sources: ESPN public site API, EuroLeague public API, acb.com.
Needs network access to: site.api.espn.com, a.espncdn.com, api-live.euroleague.net,
media-cdn.incrowdsports.com, acb.com
Usage: python3 build.py [--out DIR]
"""
import json, math, os, re, sys, time, io, hashlib, unicodedata
import urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor

OUT = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(OUT, ".cache")
os.makedirs(CACHE, exist_ok=True)
os.makedirs(os.path.join(OUT, "logos"), exist_ok=True)
NOW = datetime.now(timezone.utc)
UA = {"User-Agent": "Mozilla/5.0 (personal sports dashboard)"}

def fetch(url, ttl=3 * 3600, binary=False):
    """GET with a disk cache. Old seasons can use a long ttl."""
    key = hashlib.md5(url.encode()).hexdigest()
    p = os.path.join(CACHE, key)
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < ttl:
        b = open(p, "rb").read()
    else:
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers=UA)
                b = urllib.request.urlopen(req, timeout=40).read()
                break
            except Exception as e:
                if attempt == 2:
                    print("  ! fetch failed", url, e, file=sys.stderr)
                    if os.path.exists(p):
                        b = open(p, "rb").read(); break
                    return None
                time.sleep(2 * (attempt + 1))
        open(p, "wb").write(b)
    return b if binary else json.loads(b) if url.find("acb.com") < 0 else b.decode("utf-8", "replace")

def pmap(fn, items, n=8):
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(fn, items))

def months(start, end):
    y, m = start
    while (y, m) <= end:
        yield f"{y}{m:02d}"
        m += 1
        if m == 13: y, m = y + 1, 1

def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def parse_dt(s):
    s = s.replace("Z", "+00:00")
    if re.match(r".*T\d\d:\d\d\+", s): s = s.replace("+", ":00+", 1)
    return datetime.fromisoformat(s)

# ---------------------------------------------------------------- teams
TEAMS = {}      # key -> {name, short, abbr, logo_src, color}
def team(key, name, abbr=None, short=None, logo=None, color=None, force_logo=False):
    t = TEAMS.setdefault(key, {"name": name})
    if force_logo and logo and "incrowdsports" in logo: t["logo_src"] = logo
    t["name"] = name or t.get("name")
    if abbr: t["abbr"] = abbr
    if short: t["short"] = short
    if logo and not t.get("logo_src"): t["logo_src"] = logo
    if color and not t.get("color"): t["color"] = color
    return key

# ---------------------------------------------------------------- TV (Spain)
TV = {
    "dazn": {"name": "DAZN", "url": "https://www.dazn.com/es-ES"},
    "movistar": {"name": "Movistar Plus+", "url": "https://ver.movistarplus.es/"},
    "prime": {"name": "Prime Video", "url": "https://www.primevideo.com/"},
    "leaguepass": {"name": "NBA League Pass", "url": "https://www.nba.com/games"},
    "rtve": {"name": "RTVE Play", "url": "https://www.rtve.es/play/"},
}
COMP = {
    "laliga": {"name": "LaLiga", "sport": "futbol"},
    "ucl": {"name": "Champions League", "sport": "futbol"},
    "acb": {"name": "Liga Endesa", "sport": "basket"},
    "el": {"name": "Euroliga", "sport": "basket"},
    "nba": {"name": "NBA", "sport": "basket"},
}
DEFAULT_TV = {
    "ucl": {"tv": ["movistar"], "note": "Movistar Plus+ · Liga de Campeones (dial 50)", "confirmed": True},
    "uel": {"tv": ["movistar"], "note": "Movistar Plus+ tiene las competiciones europeas de la UEFA", "confirmed": True},
    "el": {"tv": ["movistar"], "note": "Movistar Plus+ tiene la Euroliga en exclusiva", "confirmed": True},
    "laliga": {"tv": ["movistar", "dazn"], "note": "Movistar Plus+ o DAZN: se asigna cada jornada, unos 7-10 días antes", "confirmed": False},
    "nba": {"tv": ["leaguepass", "prime"], "note": "Todos los partidos en NBA League Pass (también como canal de Prime Video). Prime Video y DAZN emiten una selección", "confirmed": False},
}
OVERRIDES_PATH = os.path.join(OUT, "tv_overrides.json")
TV_OVERRIDES = json.load(open(OVERRIDES_PATH)) if os.path.exists(OVERRIDES_PATH) else {}

MY = {
    "rmf": {"name": "Real Madrid", "sport": "futbol", "comps": ["laliga", "ucl"], "keys": {"laliga": "fut:86", "ucl": "fut:86"}},
    "rmb": {"name": "Real Madrid Baloncesto", "sport": "basket", "comps": ["acb", "el"], "keys": {}},
    "uni": {"name": "Unicaja", "sport": "basket", "comps": ["acb"], "keys": {}},
    "phi": {"name": "Philadelphia 76ers", "sport": "basket", "comps": ["nba"], "keys": {"nba": "nba:20"}},
}

# ---------------------------------------------------------------- Elo
class Elo:
    def __init__(self, k, ha, init=1500, mov="basket"):
        self.k, self.ha, self.init, self.mov = k, ha, init, mov
        self.r, self.hist, self.n = {}, {}, {}
    def get(self, t): return self.r.get(t, self.init_for(t))
    def init_for(self, t): return self.init(t) if callable(self.init) else self.init
    def exp(self, h, a, neutral=False):
        d = self.get(h) + (0 if neutral else self.ha) - self.get(a)
        return 1 / (1 + 10 ** (-d / 400))
    def update(self, h, a, hs, as_, date, neutral=False):
        rh, ra = self.get(h), self.get(a)
        e = self.exp(h, a, neutral)
        s = 1.0 if hs > as_ else 0.0 if hs < as_ else 0.5
        diff = abs(hs - as_)
        elo_diff = (rh + (0 if neutral else self.ha) - ra) * (1 if s == 1 else -1)
        if self.mov == "basket":
            mult = ((diff + 3) ** 0.8) / (7.5 + 0.006 * elo_diff)
        else:
            mult = 1 if diff <= 1 else 1.5 if diff == 2 else (11 + diff) / 8
        # faster learning for the first games of a team
        kk = self.k * (1.6 if min(self.n.get(h, 0), self.n.get(a, 0)) < 6 else 1)
        dlt = kk * mult * (s - e)
        self.r[h], self.r[a] = rh + dlt, ra - dlt
        for t in (h, a):
            self.n[t] = self.n.get(t, 0) + 1
            self.hist.setdefault(t, []).append((date, round(self.r[t], 1)))
    def regress(self, frac=0.25):
        for t in self.r:
            self.r[t] = self.r[t] * (1 - frac) + self.init_for(t) * frac
            self.n[t] = 6

def soccer_probs(ph_exp):
    """1X2 from Elo expectation (home win prob incl. half of draw)."""
    pd = 0.28 * (1 - (2 * ph_exp - 1) ** 2)
    ph = max(0.01, ph_exp - pd / 2); pa = max(0.01, 1 - ph_exp - pd / 2)
    s = ph + pd + pa
    return {"h": round(ph / s, 3), "d": round(pd / s, 3), "a": round(pa / s, 3)}

# ---------------------------------------------------------------- matches
MATCHES = []   # all matches involving my teams (past + future)
STANDINGS = {}
PLAYERS = {}
HISTORY = {}   # comp -> list of all results (for h2h/form)
ACB_SLUGS = {}  # club id -> acb.com slug
EL_PS = {}      # EuroLeague per-game player stats feed
DETAILS = {}    # comp -> {match id -> detail}
ALL = {}        # comp -> {match id -> compact match} (every team, current season)
SY = NOW.year if NOW.month >= 7 else NOW.year - 1          # current season start year
SEASON_START = f"{SY}-07-01"
SEASON_END_M = (SY + 1, 6)

def add_all(comp, m, prob=None, tv=None, rnd=None):
    if m["date"] < SEASON_START or not m.get("home") or not m.get("away"): return
    r = {"id": str(m["id"]), "date": m["date"], "home": m["home"], "away": m["away"], "status": m["status"]}
    if m["status"] != "pre" and m.get("hs") is not None: r["hs"], r["as"] = m["hs"], m["as"]
    if prob and m["status"] == "pre": r["prob"] = prob
    if tv: r["tv"] = tv
    if rnd or m.get("round"): r["round"] = rnd or m.get("round")
    if m.get("link") and comp not in ESPN_OF: r["link"] = m["link"]
    if m.get("venue") and comp != "nba": r["venue"] = m["venue"]
    ALL.setdefault(comp, {})[r["id"]] = r

def result_char(my_score, opp_score):
    return "V" if my_score > opp_score else "D" if my_score < opp_score else "E"

def espn_status(c):
    st = c["status"]["type"]
    return "post" if st.get("completed") else "live" if st.get("state") == "in" else "pre" if st.get("state") == "pre" else "post"

def espn_events(sport, league, mrange, ttl_old=30 * 86400):
    urls = []
    for ym in months(*mrange):
        y, m = int(ym[:4]), int(ym[4:])
        diff = (NOW.year * 12 + NOW.month) - (y * 12 + m)
        ttl = 3 * 3600 if -1 <= diff <= 1 else 86400 if diff < -1 else ttl_old
        urls.append((f"https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/scoreboard?dates={ym}&limit=1000", ttl))
    res = pmap(lambda u: fetch(u[0], u[1]), urls)
    evs, seen = [], set()
    for d in res:
        for e in (d or {}).get("events", []):
            if e["id"] in seen: continue
            seen.add(e["id"]); evs.append(e)
    evs.sort(key=lambda e: e["date"])
    return evs

def espn_simple(e, prefix):
    c = e["competitions"][0]
    hc = next(x for x in c["competitors"] if x["homeAway"] == "home")
    ac = next(x for x in c["competitors"] if x["homeAway"] == "away")
    def tk(x):
        t = x["team"]
        return team(f"{prefix}:{t['id']}", t.get("displayName") or t.get("name"), t.get("abbreviation"),
                    t.get("shortDisplayName"), t.get("logo") or (t.get("logos") or [{}])[0].get("href"), t.get("color"))
    def sc(x):
        s = x.get("score")
        if isinstance(s, dict): s = s.get("value")
        try: return int(float(s))
        except: return None
    # ficha en español (ESPN Deportes)
    link = f"https://espndeportes.espn.com/basquetbol/nba/juego/_/juegoId/{e['id']}" if prefix == "nba" else f"https://espndeportes.espn.com/futbol/partido/_/juegoId/{e['id']}"
    return {"id": e["id"], "date": e["date"], "home": tk(hc), "away": tk(ac), "hs": sc(hc), "as": sc(ac),
            "status": espn_status(c), "neutral": c.get("neutralSite", False),
            "venue": (c.get("venue") or {}).get("fullName"), "link": link,
            "detail": c["status"]["type"].get("shortDetail")}

def soccer_standings(lg, comp):
    st = fetch(f"https://site.api.espn.com/apis/v2/sports/soccer/{lg}/standings")
    if not st: return
    groups = []
    kids = st.get("children") or [st]
    for ch in kids:
        rows = []
        for en in ch["standings"]["entries"]:
            t = en["team"]
            k = team(f"fut:{t['id']}", t["displayName"], t.get("abbreviation"), t.get("shortDisplayName"), (t.get("logos") or [{}])[0].get("href"))
            s = {x["name"]: x for x in en["stats"]}
            v = lambda n: int(s[n]["value"]) if n in s and s[n].get("value") is not None else 0
            rows.append({"team": k, "pos": v("rank"), "pj": v("gamesPlayed"), "g": v("wins"), "e": v("ties"), "p": v("losses"),
                         "gf": v("pointsFor"), "gc": v("pointsAgainst"), "dg": v("pointDifferential"), "pts": v("points"), "note": (en.get("note") or {}).get("description")})
        rows.sort(key=lambda r: r["pos"] or 99)
        groups.append({"name": "" if len(kids) == 1 else ch.get("name"), "rows": rows})
    STANDINGS[comp] = {"kind": "futbol", "groups": groups}

EXTRA_SOCCER = {"premier": ("eng.1", "Premier League"), "seriea": ("ita.1", "Serie A"), "bundesliga": ("ger.1", "Bundesliga"),
                "ligue1": ("fra.1", "Ligue 1"), "uel": ("uefa.europa", "Europa League"), "portugal": ("por.1", "Liga Portugal")}

def build_extra():
    """Standings only, for competitions the user can choose to follow."""
    print("Otras competiciones…")
    for comp, (lg, name) in EXTRA_SOCCER.items():
        COMP[comp] = {"name": name, "sport": "futbol", "extra": True}
        try: soccer_standings(lg, comp)
        except Exception as e: print("  !", comp, e)
    # EuroCup: compute group tables from games
    y = NOW.year if NOW.month >= 8 else NOW.year - 1
    d = fetch(f"https://api-live.euroleague.net/v2/competitions/U/seasons/U{y}/games")
    prev = fetch(f"https://api-live.euroleague.net/v2/competitions/U/seasons/U{y - 1}/games", 120 * 86400)
    ec_elo = Elo(k=24, ha=80)
    for season_d in (prev, d):
        if not season_d: continue
        ec_elo.regress(0.3)
        for g in sorted(season_d["data"], key=lambda g: g["utcDate"]):
            if g["played"]:
                ec_elo.update(f"ec:{g['local']['club']['code']}", f"ec:{g['road']['club']['code']}", g["local"]["score"], g["road"]["score"], g["utcDate"])
    if d:
        for g in d["data"]:
            hk, ak = f"ec:{g['local']['club']['code']}", f"ec:{g['road']['club']['code']}"
            for side in ("local", "road"):
                c = g[side]["club"]
                team(f"ec:{c['code']}", c["name"], c.get("tvCode"), c.get("abbreviatedName") or c.get("editorialName"), (c.get("images") or {}).get("crest"), force_logo=True)
            m = {"id": g["identifier"], "date": g["utcDate"], "home": hk, "away": ak, "status": "post" if g["played"] else "pre",
                 "hs": g["local"]["score"] if g["played"] else None, "as": g["road"]["score"] if g["played"] else None,
                 "venue": ((g.get("venue") or {}).get("name") or "").title()}
            prob = None
            if not g["played"]:
                p = ec_elo.exp(hk, ak); prob = [round(p, 2), round(1 - p, 2)]
            add_all("eurocup", m, prob, None, (g.get("roundName") or "").replace("Round ", "Jornada "))
        COMP["eurocup"] = {"name": "EuroCup", "sport": "basket", "extra": True}
        tabs = {}
        for g in d["data"]:
            grp = (g.get("group") or {}).get("name", "")
            if (g.get("phaseType") or {}).get("code") != "RS": continue
            for side in ("local", "road"):
                c = g[side]["club"]
                k = team(f"ec:{c['code']}", c["name"], c.get("tvCode"), c.get("abbreviatedName") or c.get("editorialName"), (c.get("images") or {}).get("crest"), force_logo=True)
                tabs.setdefault(grp, {}).setdefault(k, {"team": k, "w": 0, "l": 0, "dif": 0, "pf": 0, "pc": 0})
            if not g["played"]: continue
            hk, ak = f"ec:{g['local']['club']['code']}", f"ec:{g['road']['club']['code']}"
            hs, as_ = g["local"]["score"], g["road"]["score"]
            H, A = tabs[grp][hk], tabs[grp][ak]
            H["dif"] += hs - as_; A["dif"] += as_ - hs
            H["pf"] += hs; H["pc"] += as_; A["pf"] += as_; A["pc"] += hs
            if hs > as_: H["w"] += 1; A["l"] += 1
            else: A["w"] += 1; H["l"] += 1
        groups = []
        for grp in sorted(tabs):
            rows = sorted(tabs[grp].values(), key=lambda r: (-r["w"], r["l"], -r["dif"]))
            for i, r in enumerate(rows): r["pos"] = i + 1
            groups.append({"name": grp.replace("Group", "Grupo"), "rows": rows})
        STANDINGS["eurocup"] = {"kind": "basket", "groups": groups}

# ================================================================ NBA
def build_nba():
    print("NBA…")
    evs = espn_events("basketball", "nba", ((SY - 1, 10), SEASON_END_M))
    elo = Elo(k=20, ha=70)
    seasons_seen = None
    res = []
    for e in evs:
        if e.get("season", {}).get("type") not in (2, 3, None) and e["season"].get("type") != 6: pass
        m = espn_simple(e, "nba")
        if m["status"] != "post" or m["hs"] is None: continue
        season = e.get("season", {}).get("year")
        if seasons_seen and season != seasons_seen: elo.regress(0.25)
        seasons_seen = season
        elo.update(m["home"], m["away"], m["hs"], m["as"], m["date"], m["neutral"])
        res.append({**m, "comp": "nba", "season": season})
    HISTORY["nba"] = res
    last_game = {}
    for e in evs:
        m = espn_simple(e, "nba")
        if m["date"] < SEASON_START: continue
        prob = None
        if m["status"] == "pre":
            gd = parse_dt(m["date"]); adj = {}
            for side in ("home", "away"):
                lg = last_game.get(m[side]); adj[side] = -46 if lg and gd - lg < timedelta(hours=30) else 0
            p = 1 / (1 + 10 ** (-(elo.get(m["home"]) + adj["home"] + elo.ha - elo.get(m["away"]) - adj["away"]) / 400))
            prob = [round(p, 2), round(1 - p, 2)]
        for side in ("home", "away"): last_game[m[side]] = parse_dt(m["date"])
        add_all("nba", m, prob, tv_compact("nba", m))
    # Sixers schedule (this season) + older seasons for h2h
    sched = fetch("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/phi/schedule")
    old = []
    for yr in (2023, 2024, 2025, 2026):
        d = fetch(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/phi/schedule?season={yr}", 60 * 86400 if yr < 2026 else 86400)
        for e in (d or {}).get("events", []):
            m = espn_simple(e, "nba")
            if m["status"] == "post" and m["hs"] is not None: old.append({**m, "comp": "nba"})
    all_games = [espn_simple(e, "nba") for e in sched["events"]]
    played = [g for g in all_games if g["status"] == "post"]
    for g in all_games:
        mm = {**g, "comp": "nba", "my": "phi"}
        if g["status"] == "pre":
            # back-to-back adjustment
            adj = {}
            for side in ("home", "away"):
                t = g[side]
                prev = [x for x in res + played if (x["home"] == t or x["away"] == t) and x["date"] < g["date"]]
                gd = parse_dt(g["date"])
                last_dates = [parse_dt(x["date"]) for x in res if x["home"] == t or x["away"] == t]
                if t == "nba:20": last_dates = [parse_dt(x["date"]) for x in all_games if x["date"] < g["date"]]
                last = max([d for d in last_dates if d < gd], default=None)
                adj[side] = -46 if last and (gd - last) < timedelta(hours=30) else 0
            rh = elo.get(g["home"]) + adj["home"]; ra = elo.get(g["away"]) + adj["away"]
            p = 1 / (1 + 10 ** (-(rh + elo.ha - ra) / 400))
            mm["prob"] = {"h": round(p, 3), "a": round(1 - p, 3)}
            mm["model"] = {"eloH": round(elo.get(g["home"])), "eloA": round(elo.get(g["away"])), "ha": elo.ha,
                           "b2bH": adj["home"] < 0, "b2bA": adj["away"] < 0}
        mm["tv"] = tv_for("nba", g)
        MATCHES.append(mm)
    HISTORY["nba_h2h"] = old + res
    # standings
    st = fetch("https://site.api.espn.com/apis/v2/sports/basketball/nba/standings")
    groups = []
    for conf in st.get("children", []):
        rows = []
        for en in conf["standings"]["entries"]:
            t = en["team"]
            k = team(f"nba:{t['id']}", t["displayName"], t.get("abbreviation"), t.get("shortDisplayName"), (t.get("logos") or [{}])[0].get("href"))
            s = {x["name"]: x for x in en["stats"]}
            rows.append({"team": k, "w": int(s["wins"]["value"]), "l": int(s["losses"]["value"]),
                         "pct": s["winPercent"]["displayValue"], "gb": s.get("gamesBehind", {}).get("displayValue"),
                         "streak": s.get("streak", {}).get("displayValue"), "seed": int(s.get("playoffSeed", {}).get("value", 0) or 0),
                         "pf": s.get("avgPointsFor", {}).get("value"), "pc": s.get("avgPointsAgainst", {}).get("value"),
                         "home": s.get("Home", {}).get("displayValue"), "away": s.get("Road", {}).get("displayValue"),
                         "conf": s.get("vs. Conf.", {}).get("displayValue"), "l10": s.get("Last Ten Games", {}).get("displayValue")})
        rows.sort(key=lambda r: (r["seed"] or 99, -r["w"]))
        groups.append({"name": conf["name"].replace("Eastern Conference", "Conferencia Este").replace("Western Conference", "Conferencia Oeste"), "rows": rows})
    groups.sort(key=lambda g: 0 if "Este" in g["name"] else 1)
    STANDINGS["nba"] = {"kind": "basket", "groups": groups}
    # players: roster + leaders from next game summary
    ro = fetch("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/phi/roster")
    nxt = next((g for g in all_games if g["status"] == "pre"), None)
    leaders = {}
    if nxt:
        sm = fetch(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={nxt['id']}")
        for t in (sm or {}).get("leaders", []):
            if t["team"]["id"] == "20":
                for l in t["leaders"]:
                    for ld in l["leaders"][:1]:
                        leaders.setdefault(ld["athlete"]["displayName"], []).append(f'{ld["displayValue"]} {({"pointsPerGame":"PPG","assistsPerGame":"APG","reboundsPerGame":"RPG"}).get(l["name"], l["name"])}')
        inj = {}
        for t in (sm or {}).get("injuries", []):
            if t["team"]["id"] == "20":
                for i in t.get("injuries", []):
                    inj[i["athlete"]["displayName"]] = i.get("status")
    else:
        inj = {}
    pl = []
    for a in ro.get("athletes", []):
        pl.append({"id": f'nba:{a["id"]}', "name": a["displayName"], "num": a.get("jersey"), "pos": (a.get("position") or {}).get("abbreviation"),
                   "info": f'{a.get("age","")} años · {a.get("displayHeight","")}', "lead": leaders.get(a["displayName"]),
                   "status": inj.get(a["displayName"])})
    pl.sort(key=lambda p: (0 if p["lead"] else 1, int(p["num"] or 99)))
    PLAYERS["phi"] = {"cols": ["Destacado"], "rows": pl, "source": "ESPN"}
    return elo

def slugify(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")

def el_link(m, season):
    """Ficha del partido en la web de la Euroliga (id E2026_145 -> .../E2026/145/)."""
    code = str(m["id"]).split("_")[-1]
    if not code.isdigit(): return "https://www.euroleaguebasketball.net/en/euroleague/game-center/"
    return (f"https://www.euroleaguebasketball.net/en/euroleague/game-center/{season}-{(season + 1) % 100:02d}/"
            f"{slugify(TEAMS[m['home']]['name'])}-{slugify(TEAMS[m['away']]['name'])}/E{season}/{code}/")

def tv_item(t, comp, g):
    # League Pass: la jornada de ese día (fecha de EE. UU.), no la página de compra
    if t == "leaguepass" and g.get("date"):
        return {**TV[t], "url": f"https://www.nba.com/games?date={(parse_dt(g['date']) - timedelta(hours=5)).date().isoformat()}"}
    return TV[t]

def tv_for(comp, g, acb_channels=None):
    key = f'{comp}:{g.get("id")}'
    if key in TV_OVERRIDES:
        o = TV_OVERRIDES[key]
        return {"list": [tv_item(t, comp, g) for t in o["tv"]], "note": o.get("note", ""), "confirmed": True}
    if comp == "acb" and acb_channels:
        lst, seen = [], set()
        for ch in acb_channels:
            n = ch["name"]
            if n in ("Orange", "Vodafone TV"): continue
            name = n.replace("Movistar Plus +", "Movistar Plus+").replace(" (7)", " (dial 7)")
            if name in seen: continue
            seen.add(name)
            lst.append({"name": name, "url": ch.get("link") or ""})
        return {"list": lst, "note": "Canales publicados por la ACB" + (" · DAZN también en Orange y Vodafone" if any(c["name"] in ("Orange", "Vodafone TV") for c in acb_channels) else ""), "confirmed": True}
    d = DEFAULT_TV.get(comp)
    if not d: return {"list": [], "note": "", "confirmed": False}
    return {"list": [tv_item(t, comp, g) for t in d["tv"]], "note": d["note"], "confirmed": d["confirmed"]}

def tv_compact(comp, g, acb_channels=None):
    """Only what differs from the competition default: overrides and ACB per-match channels."""
    key = f'{comp}:{g.get("id")}'
    if key in TV_OVERRIDES or (comp == "acb" and acb_channels): return tv_for(comp, g, acb_channels)
    return None

# ================================================================ Football
LEAGUE_COMP = {"esp.1": "laliga", "uefa.champions": "ucl", "eng.1": "premier", "ita.1": "seriea", "ger.1": "bundesliga",
               "fra.1": "ligue1", "uefa.europa": "uel", "por.1": "portugal"}
ESPN_OF = {v: ("soccer", k) for k, v in LEAGUE_COMP.items()}
ESPN_OF["nba"] = ("basketball", "nba")
FOOT_LEAGUES = {"esp.1": 1585, "eng.1": 1610, "ita.1": 1560, "ger.1": 1560, "fra.1": 1520, "por.1": 1480, "ned.1": 1470,
                "bel.1": 1440, "tur.1": 1430, "sco.1": 1400, "aut.1": 1400, "gre.1": 1400, "uefa.champions": None, "uefa.europa": None}
def build_football():
    print("Fútbol…")
    start = (2025, 8)
    league_of = {}
    all_ev = []
    for lg in FOOT_LEAGUES:
        evs = espn_events("soccer", lg, (start, SEASON_END_M))
        for e in evs:
            m = espn_simple(e, "fut")
            m["league"] = lg
            if FOOT_LEAGUES[lg]:
                for t in (m["home"], m["away"]): league_of.setdefault(t, lg)
            all_ev.append((m, e.get("season", {}).get("year")))
    all_ev.sort(key=lambda x: x[0]["date"])
    elo = Elo(k=20, ha=60, init=lambda t: FOOT_LEAGUES.get(league_of.get(t), 1420) or 1420, mov="soccer")
    res = []
    season_prev = None
    for m, season in all_ev:
        if m["status"] != "post" or m["hs"] is None: continue
        # season boundary at July
        sy = parse_dt(m["date"]).year if parse_dt(m["date"]).month >= 7 else parse_dt(m["date"]).year - 1
        if season_prev is not None and sy != season_prev: elo.regress(0.2)
        season_prev = sy
        elo.update(m["home"], m["away"], m["hs"], m["as"], m["date"], m["neutral"])
        res.append(m)
    HISTORY["fut"] = res
    for m, season in all_ev:
        comp = LEAGUE_COMP.get(m["league"])
        if not comp: continue
        prob = None
        if m["status"] == "pre":
            sp = soccer_probs(elo.exp(m["home"], m["away"], m["neutral"])); prob = [round(sp["h"], 2), round(sp["d"], 2), round(sp["a"], 2)]
        add_all(comp, m, prob, tv_compact(comp, m))
    # h2h: Real Madrid results from older seasons (LaLiga + UCL)
    old = []
    for lg in ("esp.1", "uefa.champions"):
        for yr in (2021, 2022, 2023, 2024):
            d = fetch(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/teams/86/schedule?season={yr}", 90 * 86400)
            for e in (d or {}).get("events", []):
                m = espn_simple(e, "fut"); m["league"] = lg
                if m["status"] == "post" and m["hs"] is not None: old.append(m)
    HISTORY["fut_h2h"] = old + res
    for lg, comp in (("esp.1", "laliga"), ("uefa.champions", "ucl")):
        seen = set()
        for q in ("", "?fixture=true"):
            d = fetch(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/teams/86/schedule{q}")
            for e in (d or {}).get("events", []):
                if e["id"] in seen: continue
                seen.add(e["id"])
                g = espn_simple(e, "fut")
                mm = {**g, "comp": comp, "my": "rmf"}
                if g["status"] == "pre":
                    pe = elo.exp(g["home"], g["away"], g["neutral"])
                    mm["prob"] = soccer_probs(pe)
                    mm["model"] = {"eloH": round(elo.get(g["home"])), "eloA": round(elo.get(g["away"])), "ha": 0 if g["neutral"] else elo.ha}
                mm["tv"] = tv_for(comp, g)
                MATCHES.append(mm)
    # standings
    for lg, comp in (("esp.1", "laliga"), ("uefa.champions", "ucl")):
        soccer_standings(lg, comp)
    # players (LaLiga roster stats)
    ro = fetch("https://site.api.espn.com/apis/site/v2/sports/soccer/esp.1/teams/86/roster")
    pl = []
    for a in ro.get("athletes", []):
        stats = {}
        for cat in ((a.get("statistics") or {}).get("splits") or {}).get("categories", []):
            for s in cat["stats"]: stats[s["name"]] = s.get("value") or 0
        pl.append({"id": f'fut:esp.1:{a["id"]}', "name": a["displayName"], "num": a.get("jersey"), "pos": (a.get("position") or {}).get("abbreviation"),
                   "s": [int(stats.get("appearances", 0)), int(stats.get("totalGoals", 0)), int(stats.get("goalAssists", 0))],
                   "status": (a.get("injuries") or [{}])[0].get("status") if a.get("injuries") else None})
    posord = {"G": 0, "D": 1, "M": 2, "F": 3}
    pl.sort(key=lambda p: (-(p["s"][1] * 2 + p["s"][2]), -p["s"][0]))
    PLAYERS["rmf"] = {"cols": ["PJ", "Goles", "Asist."], "rows": pl, "source": "ESPN · LaLiga"}
    return elo

# ================================================================ EuroLeague
def build_el():
    print("Euroliga…")
    seasons = list(range(2016, NOW.year + (1 if NOW.month >= 8 else 0)))
    cur = seasons[-1]
    data = pmap(lambda y: (y, fetch(f"https://api-live.euroleague.net/v2/competitions/E/seasons/E{y}/games", 3 * 3600 if y == cur else 120 * 86400)), seasons, 4)
    elo = Elo(k=22, ha=85)
    allg, prev = [], None
    for y, d in data:
        if not d: continue
        if prev is not None: elo.regress(0.3)
        prev = y
        gs = sorted(d["data"], key=lambda g: g["utcDate"])
        for g in gs:
            h, a = g["local"]["club"], g["road"]["club"]
            hk = team(f"el:{h['code']}", h["name"], h.get("tvCode") or h["code"], h.get("abbreviatedName") or h.get("editorialName"), (h.get("images") or {}).get("crest"), force_logo=True)
            ak = team(f"el:{a['code']}", a["name"], a.get("tvCode") or a["code"], a.get("abbreviatedName") or a.get("editorialName"), (a.get("images") or {}).get("crest"), force_logo=True)
            m = {"id": g["identifier"], "date": g["utcDate"], "home": hk, "away": ak,
                 "hs": g["local"]["score"] if g["played"] else None, "as": g["road"]["score"] if g["played"] else None,
                 "status": "post" if g["played"] else "pre", "neutral": g.get("isNeutralVenue", False),
                 "venue": (g.get("venue") or {}).get("name", "").title(), "round": g.get("roundName"), "season": y,
                 "phase": (g.get("phaseType") or {}).get("name"), "confirmed": g.get("confirmedHour", True)}
            if g["played"]:
                elo.update(hk, ak, m["hs"], m["as"], m["date"], m["neutral"])
            allg.append(m)
    HISTORY["el"] = [m for m in allg if m["status"] == "post"]
    for m in allg:
        if m["season"] != cur: continue
        prob = None
        if m["status"] == "pre":
            p = elo.exp(m["home"], m["away"], m["neutral"]); prob = [round(p, 2), round(1 - p, 2)]
        add_all("el", m, prob, None, (m.get("round") or "").replace("Round ", "Jornada "))
    MY["rmb"]["keys"]["el"] = "el:MAD"
    for m in allg:
        if m["season"] != cur or "el:MAD" not in (m["home"], m["away"]): continue
        mm = {**m, "comp": "el", "my": "rmb",
              "link": el_link(m, cur)}
        if m["status"] == "pre":
            p = elo.exp(m["home"], m["away"], m["neutral"])
            mm["prob"] = {"h": round(p, 3), "a": round(1 - p, 3)}
            mm["model"] = {"eloH": round(elo.get(m["home"])), "eloA": round(elo.get(m["away"])), "ha": elo.ha}
        mm["tv"] = tv_for("el", m)
        MATCHES.append(mm)
    # standings (latest played round)
    rnd = max([int(re.sub(r"\D", "", m["round"] or "0") or 0) for m in allg if m["season"] == cur and m["status"] == "post"] or [1])
    st = fetch(f"https://api-live.euroleague.net/v3/competitions/E/seasons/E{cur}/rounds/{rnd}/basicstandings")
    rows = []
    for t in (st or {}).get("teams", []):
        c = t["club"]
        k = team(f"el:{c['code']}", c["name"], c.get("tvCode"), c.get("abbreviatedName") or c.get("editorialName"))
        rows.append({"team": k, "pos": t["position"], "w": t["gamesWon"], "l": t["gamesLost"], "dif": t["pointsDifference"],
                     "pj": t.get("gamesPlayed"), "pf": t.get("pointsFor"), "pc": t.get("pointsAgainst"), "home": t.get("homeRecord"), "away": t.get("awayRecord"),
                     "l10": t.get("lastTenRecord"), "f5": ["V" if x == "W" else "D" for x in t.get("last5Form") or []]})
    STANDINGS["el"] = {"kind": "basket", "groups": [{"name": f"Jornada {rnd}", "rows": rows}], "zones": [(1, 6, "playoff"), (7, 10, "playin")]}
    # players
    ps = fetch(f"https://feeds.incrowdsports.com/provider/euroleague-feeds/v3/competitions/E/statistics/players/traditional?seasonMode=Single&seasonCode=E{cur}&statisticMode=perGame&limit=500")
    EL_PS["players"] = (ps or {}).get("players", [])
    pl = []
    for p in (ps or {}).get("players", []):
        if p["player"]["team"]["code"] != "MAD": continue
        nm = p["player"]["name"]
        if "," in nm:
            last, first = [x.strip() for x in nm.split(",", 1)]
            nm = f"{first.title()} {last.title()}"
        pl.append({"id": f'el:E:{p["player"]["code"]}', "name": nm, "num": None, "pos": None, "s": [round(p["pointsScored"], 1), round(p["totalRebounds"], 1), round(p["assists"], 1), round(p.get("pir", 0), 1)],
                   "gp": int(p["gamesPlayed"]), "min": round(p["minutesPlayed"], 1)})
    pl.sort(key=lambda p: -p["s"][3])
    PLAYERS["rmb_el"] = {"cols": ["PTS", "REB", "AST", "VAL"], "rows": pl, "source": "Euroliga · por partido"}
    return elo

# ================================================================ ACB
def rsc(html):
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S)
    return "".join(json.loads('"' + c + '"') for c in chunks)

def decode_objs(raw, marker):
    dec = json.JSONDecoder(); out = []
    for mt in re.finditer(re.escape(marker), raw):
        try:
            o, _ = dec.raw_decode(raw, mt.start()); out.append(o)
        except Exception: pass
    return out

def build_acb():
    print("ACB…")
    html = fetch("https://acb.com/calendario", 3 * 3600)
    raw = rsc(html)
    i = raw.find('"teams":[')
    teams, _ = json.JSONDecoder().raw_decode(raw, i + len('"teams":'))
    def logo_proxy(u): return "https://acb.com/_next/image?url=" + urllib.parse.quote(u, safe="") + "&w=128&q=75" if u else None
    tk = []
    for t in teams:
        k = team(f"acb:{t['clubId']}", t["fullName"], t.get("abbreviatedName"), t.get("shortName"), logo_proxy(t.get("logo")), t.get("displayColor"))
        tk.append(k)
    # matches
    ms = decode_objs(raw, '{"id":')
    games, seen = [], set()
    for o in ms:
        if not isinstance(o, dict) or "startDateTime" not in o or "homeTeam" not in o or o["id"] in seen: continue
        seen.add(o["id"])
        def ref(r):
            mt = re.search(r"teams:(\d+)$", str(r)); return tk[int(mt.group(1))] if mt else None
        st = o.get("matchStatus")
        g = {"id": str(o["id"]), "date": o["startDateTime"], "home": ref(o["homeTeam"]), "away": ref(o["awayTeam"]),
             "hs": o.get("homeTeamScore"), "as": o.get("awayTeamScore"),
             "status": "post" if st in ("FINISHED", "FINALIZED", "ENDED") else "live" if st in ("IN_PROGRESS", "LIVE", "STARTED") else "pre",
             "acb_status": st, "channels": (o.get("broadcastChannels") or {}).get("primary", [])}
        games.append(g)
    # round names + live links from the HTML
    from bs4 import BeautifulSoup
    s = BeautifulSoup(html, "html.parser")
    for rnd in s.select(".oJf34a_round"):
        rt = rnd.select_one("[class*=roundTitle]")
        for a in rnd.select('a[href*="live.acb.com/partidos/"]'):
            mt = re.search(r"-(\d+)/(resumen|estadisticas|previa)", a["href"])
            if not mt: continue
            for g in games:
                if g["id"] == mt.group(1):
                    g["round"] = rt.get_text(strip=True) if rt else None
                    g.setdefault("links", {})[mt.group(2)] = a["href"]
    statuses = {g["acb_status"] for g in games}
    print("  acb statuses", statuses, len(games))
    games.sort(key=lambda g: g["date"])
    elo = Elo(k=24, ha=80)
    # prior from EuroLeague/EuroCup is not available here; use previous ACB standings if present -> start flat
    for g in games:
        if g["status"] == "post" and g["hs"] is not None:
            elo.update(g["home"], g["away"], g["hs"], g["as"], g["date"])
    HISTORY["acb"] = [g for g in games if g["status"] == "post"]
    for g in games:
        prob = None
        if g["status"] == "pre":
            p = elo.exp(g["home"], g["away"]); prob = [round(p, 2), round(1 - p, 2)]
        link = (g.get("links") or {}).get("estadisticas") or (g.get("links") or {}).get("previa") or (g.get("links") or {}).get("resumen")
        add_all("acb", {**g, "link": link}, prob, tv_compact("acb", g, g["channels"]))
    rm = next(k for k in tk if TEAMS[k]["name"] == "Real Madrid")
    un = next(k for k in tk if TEAMS[k]["name"].startswith("Unicaja"))
    MY["rmb"]["keys"]["acb"] = rm; MY["uni"]["keys"]["acb"] = un
    for g in games:
        for my, k in (("rmb", rm), ("uni", un)):
            if k not in (g["home"], g["away"]): continue
            mm = {kk: v for kk, v in g.items() if kk not in ("channels", "acb_status")}
            mm.update({"comp": "acb", "my": my, "link": (g.get("links") or {}).get("estadisticas") or (g.get("links") or {}).get("previa") or (g.get("links") or {}).get("resumen")})
            if g["status"] == "pre":
                p = elo.exp(g["home"], g["away"])
                mm["prob"] = {"h": round(p, 3), "a": round(1 - p, 3)}
                mm["model"] = {"eloH": round(elo.get(g["home"])), "eloA": round(elo.get(g["away"])), "ha": elo.ha}
            mm["tv"] = tv_for("acb", g, g["channels"])
            MATCHES.append(mm)
    # standings computed from results
    tab = {k: {"team": k, "w": 0, "l": 0, "pf": 0, "pc": 0} for k in tk}
    for g in HISTORY["acb"]:
        h, a = tab[g["home"]], tab[g["away"]]
        h["pf"] += g["hs"]; h["pc"] += g["as"]; a["pf"] += g["as"]; a["pc"] += g["hs"]
        if g["hs"] > g["as"]: h["w"] += 1; a["l"] += 1
        else: a["w"] += 1; h["l"] += 1
    rows = sorted(tab.values(), key=lambda r: (-r["w"], r["l"], -(r["pf"] - r["pc"])))
    for i, r in enumerate(rows): r["pos"] = i + 1; r["dif"] = r["pf"] - r["pc"]
    STANDINGS["acb"] = {"kind": "basket", "groups": [{"name": "", "rows": [{k: r[k] for k in ("team", "pos", "w", "l", "dif", "pf", "pc")} for r in rows]}], "zones": [(1, 8, "playoff"), (17, 18, "descenso")]}
    # players: team stats pages
    slugs = {}
    for a in s.select('a[href*="/es/liga/equipos/"]'):
        mt = re.match(r"/es/liga/equipos/([a-z0-9-]+-(\d+))", a["href"])
        if mt: slugs[mt.group(2)] = mt.group(1)
    ACB_SLUGS.update(slugs)
    for my, k in (("rmb_acb", rm), ("uni", un)):
        pl = acb_team_players(k)
        if pl: PLAYERS[my] = {"cols": ["PTS", "REB", "AST", "VAL"], "rows": pl, "source": "acb.com · por partido"}
    return elo

def acb_team_players(k, positions=True):
    slug = ACB_SLUGS.get(k.split(":")[1])
    if not slug: return []
    raw2 = rsc(fetch(f"https://acb.com/es/liga/equipos/{slug}/estadisticas", 6 * 3600) or "")
    best = {}
    for o in decode_objs(raw2, '{"player":{"id":'):
        if "totals" not in o: continue
        pid = o["player"]["id"]; t = o["totals"]
        if pid in best and best[pid]["numGames"] >= t.get("numGames", 0): continue
        best[pid] = {**t, "_p": o["player"]}
    pl = []
    for pid, t in best.items():
        n = max(1, t.get("numGames", 0)); p = t["_p"]
        pl.append({"id": f"acb:{pid}", "name": p.get("nickname") or f'{p.get("firstName","")} {p.get("lastName","")}', "num": p.get("shirtNumber"), "pos": p.get("gameRole"),
                   "s": [round(t.get("points", 0) / n, 1), round(t.get("rebounds", 0) / n, 1), round(t.get("assists", 0) / n, 1), round(t.get("rating", 0) / n, 1)],
                   "gp": t.get("numGames", 0)})
    if positions:
        try:
            raw3 = rsc(fetch(f"https://acb.com/es/liga/equipos/{slug}/plantilla", 24 * 3600) or "")
            for o in decode_objs(raw3, '{"player":{"id":'):
                for p in pl:
                    if p["name"] == o["player"].get("nickname") and o["player"].get("gameRole"):
                        p["pos"] = o["player"]["gameRole"]
        except Exception as e:
            print("  plantilla", e)
    pl.sort(key=lambda p: -p["s"][3])
    return pl

# ================================================================ player stat tables (all teams)
def acb_players_full():
    out = {}
    for club, slug in sorted(ACB_SLUGS.items()):
        tk = f"acb:{club}"
        if tk not in TEAMS: continue
        raw2 = rsc(fetch(f"https://acb.com/es/liga/equipos/{slug}/estadisticas", 6 * 3600) or "")
        best = {}
        for o in decode_objs(raw2, '{"player":{"id":'):
            if "totals" not in o: continue
            pid = o["player"]["id"]; t = o["totals"]
            if pid in best and best[pid]["t"].get("numGames", 0) >= t.get("numGames", 0): continue
            best[pid] = {"t": t, "p": o["player"]}
        for pid, x in best.items():
            t, p = x["t"], x["p"]
            g = lambda k: t.get(k) or 0
            out[str(pid)] = {"id": f"acb:{pid}", "name": p.get("nickname") or f'{p.get("firstName","")} {p.get("lastName","")}'.strip(),
                             "num": p.get("shirtNumber"), "pos": p.get("gameRole"), "team": tk, "photo": p.get("headshotImageUrl"),
                             "gp": g("numGames"), "gs": g("starter"), "sec": g("timePlayed"), "pts": g("points"),
                             "fg2": [g("twoPointersMade"), g("twoPointersAttempted")], "fg3": [g("threePointersMade"), g("threePointersAttempted")],
                             "ft": [g("freeThrowsMade"), g("freeThrowsAttempted")], "reb": g("rebounds"), "oreb": g("offensiveRebounds"),
                             "dreb": g("defensiveRebounds"), "ast": g("assists"), "stl": g("steals"), "tov": g("turnovers"), "blk": g("blocks"),
                             "pf": g("personalFouls"), "fd": g("foulsReceived"), "val": g("rating"), "pm": g("plusMinus")}
    return out

def el_players_full(code):
    y = NOW.year if NOW.month >= 8 else NOW.year - 1
    base = f"https://feeds.incrowdsports.com/provider/euroleague-feeds/v3/competitions/{code}/statistics/players"
    trad = fetch(f"{base}/traditional?seasonMode=Single&seasonCode={code}{y}&statisticMode=accumulated&limit=600") or {}
    adv = fetch(f"{base}/advanced?seasonMode=Single&seasonCode={code}{y}&statisticMode=perGame&limit=600") or {}
    advm = {p["player"]["code"]: p for p in adv.get("players", [])}
    pref = "el" if code == "E" else "ec"
    out = {}
    for p in trad.get("players", []):
        pl = p["player"]; a = advm.get(pl["code"], {})
        out[pl["code"]] = {"id": f"el:{code}:{pl['code']}", "name": el_name(pl["name"]), "team": f'{pref}:{pl["team"]["code"]}', "age": pl.get("age"),
                           "gp": p.get("gamesPlayed"), "gs": p.get("gamesStarted"), "min": p.get("minutesPlayed"), "pts": p.get("pointsScored"),
                           "fg2": [p.get("twoPointersMade"), p.get("twoPointersAttempted")], "fg3": [p.get("threePointersMade"), p.get("threePointersAttempted")],
                           "ft": [p.get("freeThrowsMade"), p.get("freeThrowsAttempted")], "reb": p.get("totalRebounds"), "oreb": p.get("offensiveRebounds"),
                           "dreb": p.get("defensiveRebounds"), "ast": p.get("assists"), "stl": p.get("steals"), "tov": p.get("turnovers"), "blk": p.get("blocks"),
                           "pf": p.get("foulsCommited"), "fd": p.get("foulsDrawn"), "pir": p.get("pir"),
                           "adv": {k: a.get(k) for k in ("trueShootingPercentage", "effectiveFieldGoalPercentage", "offensiveReboundsPercentage", "defensiveReboundsPercentage",
                                                         "reboundsPercentage", "assistsToTurnoversRatio", "assistsRatio", "turnoversRatio", "threePointAttemptsRatio",
                                                         "freeThrowsRate", "possesions") if a.get(k) is not None}}
    return out

def build_players():
    print("Jugadores…")
    os.makedirs(os.path.join(OUT, "players"), exist_ok=True)
    for name, fn in (("acb", acb_players_full), ("el", lambda: el_players_full("E")), ("eurocup", lambda: el_players_full("U"))):
        try:
            data = fn()
            json.dump(data, open(os.path.join(OUT, "players", f"{name}.json"), "w"), ensure_ascii=False, separators=(",", ":"))
            print("  ", name, len(data))
        except Exception as e:
            print("  ! jugadores", name, e)

# ================================================================ h2h + form
def norm_name(k):
    n = TEAMS.get(k, {}).get("name", k).lower()
    return re.sub(r"[^a-z]", "", n.replace("fc ", "").replace("real madrid baloncesto", "real madrid"))

def enrich():
    for m in MATCHES:
        comp = m["comp"]
        pool = {"nba": HISTORY.get("nba_h2h", []), "laliga": HISTORY.get("fut_h2h", []), "ucl": HISTORY.get("fut_h2h", []),
                "el": HISTORY.get("el", []), "acb": HISTORY.get("acb", []) + HISTORY.get("el", [])}[comp]
        pair = {m["home"], m["away"]}
        if comp == "acb":
            # cross-competition: match by club name between ACB and EuroLeague keys
            names = {norm_name(m["home"]), norm_name(m["away"])}
            h2h = [g for g in pool if {norm_name(g["home"]), norm_name(g["away"])} == names]
        else:
            h2h = [g for g in pool if {g["home"], g["away"]} == pair]
        uniq = {}
        for g in h2h:
            if g["date"] < m["date"] and g["hs"] is not None: uniq[(g["date"][:10], g["hs"], g["as"])] = g
        h2h = sorted(uniq.values(), key=lambda g: g["date"], reverse=True)[:8]
        m["h2h"] = [{"date": g["date"], "home": g["home"], "away": g["away"], "hs": g["hs"], "as": g["as"],
                     "comp": g.get("comp") or ({"esp.1": "laliga", "uefa.champions": "ucl"}.get(g.get("league"), "el" if g["home"].startswith("el:") else "acb" if g["home"].startswith("acb:") else ""))} for g in h2h]
        # form: last 5 for each side in same competition pool
        fpool = {"nba": HISTORY.get("nba", []), "laliga": HISTORY.get("fut", []), "ucl": HISTORY.get("fut", []),
                 "el": HISTORY.get("el", []), "acb": HISTORY.get("acb", [])}[comp]
        for side in ("home", "away"):
            t = m[side]
            last = [g for g in fpool if (g["home"] == t or g["away"] == t) and g["date"] < m["date"] and g["hs"] is not None]
            last = sorted(last, key=lambda g: g["date"])[-5:]
            m["form_" + side[0]] = [result_char(g["hs"], g["as"]) if g["home"] == t else result_char(g["as"], g["hs"]) for g in last]

# ================================================================ match details (ficha)
ESPN_LG = {"laliga": "esp.1", "ucl": "uefa.champions"}

def short_person(n):
    if not n: return ""
    parts = n.split()
    return n if len(parts) == 1 else parts[-1] if len(n) > 16 else n

def pos_depth(ab):
    ab = (ab or "").upper()
    if ab in ("G", "GK"): return 0
    if ab.startswith("CD") or ab in ("CB", "D", "LB", "RB", "LWB", "RWB", "SW") or ab.startswith("CB"): return 1 if "WB" not in ab else 1.6
    if ab.startswith("DM") or ab in ("CDM",): return 2
    if ab.startswith("AM") or ab in ("CAM",): return 3
    if ab in ("F", "CF", "ST", "LW", "RW", "LF", "RF") or ab.startswith("CF") or ab.startswith("F"): return 4
    if ab.startswith("M") or ab in ("CM", "LM", "RM"): return 2.5
    return 2.5

def pos_lat(ab):
    ab = (ab or "").upper()
    if ab in ("LB", "LM", "LW", "LWB", "LF"): return -2
    if ab in ("RB", "RM", "RW", "RWB", "RF"): return 2
    if ab.endswith("-L"): return -1
    if ab.endswith("-R"): return 1
    return 0

def layout_lineup(starters, formation):
    """Assign (line, x) to 11 starters. x in 0..1 from the team's own left to right, line 0 = GK."""
    try: lines = [int(c) for c in (formation or "").split("-") if c.strip()]
    except ValueError: lines = []
    gk = [p for p in starters if pos_depth(p["pos"]) == 0][:1] or starters[:1]
    out = [p for p in starters if p not in gk]
    if sum(lines) != len(out): lines = [4, 3, 3] if len(out) == 10 else [len(out)]
    out.sort(key=lambda p: (pos_depth(p["pos"]), p.get("fp", 0)))
    res = [{**gk[0], "line": 0, "x": 0.5}] if gk else []
    i = 0
    for li, cnt in enumerate(lines):
        grp = out[i:i + cnt]; i += cnt
        # left→right: lateral hint first, then formation place as tiebreak
        grp.sort(key=lambda p: (pos_lat(p["pos"]), -(p.get("fp") or 0) if pos_lat(p["pos"]) == 0 else 0))
        for j, p in enumerate(grp):
            res.append({**p, "line": li + 1, "x": round((j + 1) / (cnt + 1), 3)})
    return res, len(lines) + 1

def soccer_roster(r, events):
    """Lineup for one team from an ESPN summary roster block."""
    starters, subs = [], []
    for p in r.get("roster", []):
        a = p["athlete"]; pid = a.get("id")
        ev = [e for e in events if pid in e.get("pids", [])]
        item = {"id": pid, "name": a.get("displayName"), "short": a.get("shortName") or short_person(a.get("displayName")), "n": p.get("jersey"),
                "pos": (p.get("position") or {}).get("abbreviation"), "fp": int(p.get("formationPlace") or 0),
                "ev": [{"t": e["t"], "m": e["m"], **({"r": e["roles"][pid]} if e.get("roles", {}).get(pid) else {})} for e in ev]}
        (starters if p.get("starter") else subs).append(item)
    lay, nlines = layout_lineup(starters, r.get("formation"))
    for p in lay: p.pop("fp", None)
    for p in subs: p.pop("fp", None)
    return {"formation": r.get("formation"), "xi": lay, "lines": nlines,
            "subs": [p for p in subs if p["ev"]] + [p for p in subs if not p["ev"]]}

def soccer_events(s):
    out = []
    for e in s.get("keyEvents", []):
        t = (e.get("type") or {}).get("type", "")
        kind = "goal" if e.get("scoringPlay") or t.startswith("goal") or t == "own-goal" else "yellow" if t == "yellow-card" else "red" if t == "red-card" else "sub" if t == "substitution" else None
        if not kind: continue
        parts = e.get("participants") or []
        names = [(x.get("athlete") or {}).get("displayName") for x in parts]
        pids = [(x.get("athlete") or {}).get("id") for x in parts]
        roles = {}
        if kind == "sub" and len(pids) >= 2: roles = {pids[0]: "in", pids[1]: "out"}
        if kind == "goal" and len(pids) >= 2: roles = {pids[1]: "assist"}
        out.append({"t": kind, "m": (e.get("clock") or {}).get("displayValue", ""), "team": (e.get("team") or {}).get("id"),
                    "who": names[0] if names else "", "with": names[1] if len(names) > 1 else None, "pids": pids, "roles": roles,
                    "og": t == "own-goal" or "own goal" in (e.get("text") or "").lower(), "pen": "penalty" in (e.get("text") or "").lower()})
    return out

SOCCER_STATS = [("possessionPct", "Posesión", "%"), ("totalShots", "Tiros", ""), ("shotsOnTarget", "Tiros a puerta", ""),
                ("wonCorners", "Córners", ""), ("saves", "Paradas", ""), ("passPct", "Precisión de pase", "pct"),
                ("foulsCommitted", "Faltas", ""), ("offsides", "Fueras de juego", ""), ("yellowCards", "Amarillas", ""), ("redCards", "Rojas", "")]

def soccer_team_stats(s, hid):
    teams = (s.get("boxscore") or {}).get("teams", [])
    by = {t["team"]["id"]: {x["name"]: x.get("displayValue") for x in t.get("statistics", [])} for t in teams}
    if len(by) < 2: return []
    aid = next(k for k in by if k != hid)
    out = []
    for key, label, kind in SOCCER_STATS:
        h, a = by.get(hid, {}).get(key), by.get(aid, {}).get(key)
        if h is None or a is None: continue
        try:
            hv, av = float(h), float(a)
            if kind == "pct": hv, av = round(hv * 100 if hv <= 1 else hv), round(av * 100 if av <= 1 else av); h, a = f"{hv}%", f"{av}%"
            elif kind == "%": h, a = f"{round(hv)}%", f"{round(av)}%"; hv, av = round(hv), round(av)
            else: h, a = str(int(hv)), str(int(av))
        except ValueError: continue
        out.append({"l": label, "h": h, "a": a, "hv": hv, "av": av})
    return out

def espn_summary(sport, lg, eid, final):
    # a finished match gets its own cache entry, so a copy saved before kick-off is never reused
    return fetch(f"https://site.api.espn.com/apis/site/v2/sports/{sport}/{lg}/summary?event={eid}" + ("&final=1" if final else ""), 365 * 86400 if final else 3 * 3600)

def soccer_detail(m):
    lg = ESPN_LG[m["comp"]]
    final = m["status"] == "post"
    s = espn_summary("soccer", lg, m["id"], final) or {}
    hid, aid = m["home"].split(":")[1], m["away"].split(":")[1]
    ev = soccer_events(s)
    d = {"kind": "futbol", "events": [{k: v for k, v in e.items() if k not in ("pids", "roles")} | {"side": "h" if e["team"] == hid else "a"} for e in ev]}
    for e in d["events"]: e.pop("team", None)
    rosters = {r["team"]["id"]: r for r in s.get("rosters", []) if r.get("roster")}
    lu = {}
    for side, tid in (("h", hid), ("a", aid)):
        r = rosters.get(tid)
        if r and any(p.get("starter") for p in r["roster"]):
            lu[side] = soccer_roster(r, ev); lu[side]["label"] = "Alineación"
        elif not final:
            # last known lineup of this team
            tk = m["home"] if side == "h" else m["away"]
            last = sorted([g for g in HISTORY.get("fut", []) if tk in (g["home"], g["away"]) and g["date"] < m["date"]], key=lambda g: g["date"])
            for g in reversed(last[-3:]):
                s2 = espn_summary("soccer", g.get("league", "esp.1"), g["id"], True) or {}
                r2 = {r["team"]["id"]: r for r in s2.get("rosters", []) if r.get("roster")}.get(tid)
                if r2 and any(p.get("starter") for p in r2["roster"]):
                    lu[side] = soccer_roster(r2, [])
                    opp = g["away"] if g["home"] == tk else g["home"]
                    lu[side]["label"] = f"Última alineación · vs {TEAMS.get(opp, {}).get('short') or TEAMS.get(opp, {}).get('name', '')}"
                    break
    d["lineups"] = lu
    d["stats"] = soccer_team_stats(s, hid) if final else []
    gi = s.get("gameInfo") or {}
    d["info"] = {k: v for k, v in {"venue": (gi.get("venue") or {}).get("fullName"), "attendance": gi.get("attendance"),
                 "referee": next((o.get("displayName") for o in gi.get("officials", []) if "referee" in ((o.get("position") or {}).get("name", "") or "").lower() or True), None)}.items() if v}
    return d

NBA_TEAM_STATS = [("fieldGoalPct", "% tiros de campo", "%"), ("threePointFieldGoalPct", "% triples", "%"), ("freeThrowPct", "% tiros libres", "%"),
                  ("totalRebounds", "Rebotes", ""), ("assists", "Asistencias", ""), ("turnovers", "Pérdidas", ""), ("steals", "Robos", ""),
                  ("blocks", "Tapones", ""), ("pointsInPaint", "Puntos en la zona", ""), ("fastBreakPoints", "Contraataque", ""), ("largestLead", "Mayor ventaja", "")]

def nba_detail(m):
    final = m["status"] == "post"
    s = espn_summary("basketball", "nba", m["id"], final) or {}
    hid = m["home"].split(":")[1]
    d = {"kind": "basket", "players": {}, "stats": []}
    if final:
        for bp in (s.get("boxscore") or {}).get("players", []):
            side = "h" if bp["team"]["id"] == hid else "a"
            st = bp["statistics"][0]; keys = st.get("keys", [])
            ix = {k: keys.index(k) for k in ("minutes", "points", "rebounds", "assists", "plusMinus") if k in keys}
            rows = []
            for a in st.get("athletes", []):
                v = a.get("stats") or []
                if not v or a.get("didNotPlay"): continue
                g = lambda k: v[ix[k]] if k in ix and ix[k] < len(v) else ""
                rows.append({"id": f'nba:{a["athlete"]["id"]}', "name": a["athlete"]["displayName"], "n": a["athlete"].get("jersey"), "st": bool(a.get("starter")),
                             "s": [g("minutes"), g("points"), g("rebounds"), g("assists"), g("plusMinus")]})
            rows.sort(key=lambda r: (not r["st"], -int(r["s"][1] or 0)))
            d["players"][side] = rows
        d["cols"] = ["MIN", "PTS", "REB", "AST", "+/-"]; d["plabel"] = "Estadísticas del partido"
        teams = (s.get("boxscore") or {}).get("teams", [])
        by = {t["team"]["id"]: {x["name"]: x.get("displayValue") for x in t.get("statistics", [])} for t in teams}
        if len(by) == 2:
            aid = next(k for k in by if k != hid)
            for key, label, kind in NBA_TEAM_STATS:
                h, a = by[hid].get(key), by[aid].get(key)
                if h is None or a is None: continue
                try: hv, av = float(h), float(a)
                except ValueError: continue
                d["stats"].append({"l": label, "h": h + ("%" if kind else ""), "a": a + ("%" if kind else ""), "hv": hv, "av": av})
        # quarter scores
        hdr = ((s.get("header") or {}).get("competitions") or [{}])[0]
        q = {}
        for c in hdr.get("competitors", []):
            q["h" if c["id"] == hid else "a"] = [x.get("displayValue") for x in c.get("linescores", [])]
        if q: d["periods"] = q
    else:
        for t in s.get("leaders", []):
            side = "h" if t["team"]["id"] == hid else "a"
            rows = []
            for l in t.get("leaders", []):
                for ld in l.get("leaders", [])[:1]:
                    rows.append({"id": f'nba:{ld["athlete"]["id"]}', "name": ld["athlete"]["displayName"], "n": ld["athlete"].get("jersey"),
                                 "lead": f'{ld["displayValue"]} {({"pointsPerGame": "puntos", "assistsPerGame": "asistencias", "reboundsPerGame": "rebotes"}).get(l["name"], l["name"])}'})
            d["players"][side] = rows
        inj = {}
        for t in s.get("injuries", []):
            side = "h" if t["team"]["id"] == hid else "a"
            inj[side] = [{"name": i["athlete"]["displayName"], "status": {"Out": "Baja", "Day-To-Day": "Duda", "Questionable": "Duda", "Doubtful": "Duda"}.get(i.get("status"), i.get("status"))} for i in t.get("injuries", [])]
        d["injuries"] = inj; d["plabel"] = "Líderes de la temporada"
    return d

def pm(v):
    try: v = int(round(float(v)))
    except (TypeError, ValueError): return ""
    return f"+{v}" if v > 0 else str(v)

def el_name(n):
    if n and "," in n:
        last, first = [x.strip() for x in n.split(",", 1)]
        return f"{first.title()} {last.title()}"
    return (n or "").title()

def el_detail(m):
    final = m["status"] == "post"
    d = {"kind": "basket", "players": {}, "stats": []}
    if final:
        code = m["id"].split("_")[-1]; season = m["id"].split("_")[0]
        s = fetch(f"https://api-live.euroleague.net/v3/competitions/E/seasons/{season}/games/{code}/stats", 365 * 86400) or {}
        tot = {}
        for side, key in (("h", "local"), ("a", "road")):
            rows = []
            for p in (s.get(key) or {}).get("players", []):
                st = p.get("stats") or {}
                if not st.get("timePlayed"): continue
                mins = int(st["timePlayed"] // 60)
                rows.append({"id": f'el:E:{p["player"]["person"]["code"]}', "name": el_name(p["player"]["person"]["name"]), "n": st.get("dorsal"), "st": bool(st.get("startFive")),
                             "s": [f"{mins}", int(st.get("points", 0)), int(st.get("totalRebounds", 0)), int(st.get("assistances", 0)), int(st.get("valuation", 0)), pm(st.get("plusMinus"))]})
            rows.sort(key=lambda r: (not r["st"], -r["s"][1]))
            d["players"][side] = rows
            t = (s.get(key) or {}).get("total") or {}
            tot[side] = t
        d["cols"] = ["MIN", "PTS", "REB", "AST", "VAL", "+/-"]; d["plabel"] = "Estadísticas del partido"
        def pct(t, mk, ak): return round(100 * t.get(mk, 0) / t[ak]) if t.get(ak) else None
        if tot.get("h") and tot.get("a"):
            for label, f in (("% tiros de 2", lambda t: pct(t, "fieldGoalsMade2", "fieldGoalsAttempted2")), ("% triples", lambda t: pct(t, "fieldGoalsMade3", "fieldGoalsAttempted3")),
                             ("% tiros libres", lambda t: pct(t, "freeThrowsMade", "freeThrowsAttempted")), ("Rebotes", lambda t: int(t.get("totalRebounds", 0))),
                             ("Asistencias", lambda t: int(t.get("assistances", 0))), ("Robos", lambda t: int(t.get("steals", 0))),
                             ("Pérdidas", lambda t: int(t.get("turnovers", 0))), ("Tapones", lambda t: int(t.get("blocksFavour", 0))), ("Valoración", lambda t: int(t.get("valuation", 0)))):
                hv, av = f(tot["h"]), f(tot["a"])
                if hv is None or av is None: continue
                sfx = "%" if label.startswith("%") else ""
                d["stats"].append({"l": label, "h": f"{hv}{sfx}", "a": f"{av}{sfx}", "hv": hv, "av": av})
    else:
        for side, tk in (("h", m["home"]), ("a", m["away"])):
            code = tk.split(":")[1]
            rows = [p for p in EL_PS.get("players", []) if p["player"]["team"]["code"] == code]
            rows.sort(key=lambda p: -p.get("pir", 0))
            d["players"][side] = [{"id": f'el:E:{p["player"]["code"]}', "name": el_name(p["player"]["name"]), "s": [round(p["pointsScored"], 1), round(p["totalRebounds"], 1), round(p["assists"], 1), round(p.get("pir", 0), 1)]} for p in rows[:8]]
        d["cols"] = ["PTS", "REB", "AST", "VAL"]; d["plabel"] = "Promedios en la Euroliga"
    return d

_ACB_CACHE = {}
def acb_detail(m):
    d = {"kind": "basket", "players": {}, "stats": [], "cols": ["PTS", "REB", "AST", "VAL"], "plabel": "Promedios en la Liga Endesa"}
    for side, tk in (("h", m["home"]), ("a", m["away"])):
        if tk not in _ACB_CACHE: _ACB_CACHE[tk] = acb_team_players(tk, positions=False)
        d["players"][side] = [{"id": p.get("id"), "name": p["name"], "n": p["num"], "s": p["s"]} for p in _ACB_CACHE[tk][:8]]
    if m["status"] == "post": d["note"] = "Las estadísticas de este partido están en acb.com."
    return d

def build_details():
    print("Fichas…")
    horizon = iso(NOW + timedelta(days=21))
    season_start = f"{NOW.year if NOW.month >= 7 else NOW.year - 1}-07-01"
    todo = {}
    for m in MATCHES:
        if not (season_start <= m["date"] <= horizon): continue
        todo[(m["comp"], m["id"])] = m
    fn = {"laliga": soccer_detail, "ucl": soccer_detail, "nba": nba_detail, "el": el_detail, "acb": acb_detail}
    def one(item):
        (comp, mid), m = item
        try: return comp, mid, fn[comp](m)
        except Exception as e:
            print("  ! ficha", comp, mid, e); return comp, mid, None
    for comp, mid, d in pmap(one, list(todo.items()), 6):
        if d: DETAILS.setdefault(comp, {})[mid] = d
    os.makedirs(os.path.join(OUT, "details"), exist_ok=True)
    for comp, dd in DETAILS.items():
        json.dump(dd, open(os.path.join(OUT, "details", f"{comp}.json"), "w"), ensure_ascii=False, separators=(",", ":"))
    print("  fichas", {k: len(v) for k, v in DETAILS.items()})

# ================================================================ logos
EXTRA_USED = set()
def logos():
    from PIL import Image
    print("Logos…")
    def get(item):
        k, t = item
        fn = re.sub(r"[^a-zA-Z0-9]", "_", k) + ".webp"
        path = os.path.join(OUT, "logos", fn)
        if not os.path.exists(path) and t.get("logo_src"):
            b = fetch(t["logo_src"], 60 * 86400, binary=True)
            if b:
                try:
                    im = Image.open(io.BytesIO(b)).convert("RGBA")
                    bbox = im.getbbox()
                    if bbox: im = im.crop(bbox)
                    im.thumbnail((112, 112), Image.LANCZOS)
                    canvas = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
                    canvas.paste(im, ((120 - im.width) // 2, (120 - im.height) // 2), im)
                    canvas.save(path, "WEBP", quality=88, method=6)
                except Exception as e:
                    print("  logo", k, e)
        if os.path.exists(path): t["logo"] = "logos/" + fn
    used = set()
    for m in MATCHES:
        used |= {m["home"], m["away"]} | {x for h in m.get("h2h", []) for x in (h["home"], h["away"])}
    for s in STANDINGS.values():
        for g in s["groups"]:
            used |= {r["team"] for r in g["rows"]}
    used |= EXTRA_USED
    pmap(get, [(k, TEAMS[k]) for k in used if k in TEAMS], 8)
    return used

# ================================================================ team colours (for gradients)
MY_TINTS = {"fut:86": ("#1d2f6f", "#c9a227"), "nba:20": ("#006bb6", "#ed174c")}

def crest_colors(path):
    """Two dominant vivid colours of a crest image (hex), or (None, None)."""
    import colorsys
    from PIL import Image
    try: im = Image.open(path).convert("RGBA").resize((48, 48))
    except Exception: return None, None
    buckets = {}
    px = im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()
    for r, g, b, a in px:
        if a < 200: continue
        h, sat, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if sat < 0.3 or v < 0.18 or v > 0.98: continue
        key = int(h * 18) % 18
        w = sat * (0.5 + v)
        bk = buckets.setdefault(key, [0, 0, 0, 0])
        bk[0] += r * w; bk[1] += g * w; bk[2] += b * w; bk[3] += w
    ranked = sorted(buckets.items(), key=lambda kv: -kv[1][3])
    total = sum(b[3] for _, b in ranked) or 1
    out = []
    for key, (r, g, b, w) in ranked:
        if w / total < 0.06 and out: break
        if any(min(abs(key - k), 18 - abs(key - k)) < 2 for k, _ in out): continue
        out.append((key, "#%02x%02x%02x" % (int(r / w), int(g / w), int(b / w))))
        if len(out) == 2: break
    cols = [c for _, c in out]
    return (cols[0] if cols else None), (cols[1] if len(cols) > 1 else None)

def _hsv(hexc):
    import colorsys
    h = hexc.lstrip("#"); r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hsv(r, g, b)

def vivid(c):
    if not c: return None
    c = c if c.startswith("#") else "#" + c
    if not re.match(r"^#[0-9a-fA-F]{6}$", c): return None
    h, sat, v = _hsv(c)
    return c.lower() if sat > 0.3 and v > 0.2 else None

def hue_gap(a, b):
    ha, hb = _hsv(a)[0], _hsv(b)[0]
    d = abs(ha - hb); return min(d, 1 - d)

# ================================================================ clubs (followable teams)
_GENERIC = {"basket", "basketball", "club", "fc", "cb", "bc", "bk", "kk", "de", "the", "sad", "baloncesto", "pallacanestro"}
def _tokens(name):
    import unicodedata
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().replace("barca", "barcelona")
    return {t for t in re.findall(r"[a-z]+", n) if t not in _GENERIC and len(t) >= 4}

def build_clubs(teams_out):
    comps_of = {}
    for comp, mm in ALL.items():
        for r in mm.values():
            for k in (r["home"], r["away"]): comps_of.setdefault(k, set()).add(comp)
    for comp, st in STANDINGS.items():
        for g in st["groups"]:
            for r in g["rows"]: comps_of.setdefault(r["team"], set()).add(comp)
    clubs = {}
    acb_keys = [k for k in comps_of if k.startswith("acb:")]
    for k in comps_of:
        if k not in teams_out: continue
        cid = k
        if k.startswith(("el:", "ec:")):
            tk = _tokens(TEAMS[k]["name"])
            match = next((a for a in acb_keys if tk & _tokens(TEAMS[a]["name"])), None)
            if match: cid = match
        c = clubs.setdefault(cid, {"name": TEAMS[cid]["name"] if cid in TEAMS else TEAMS[k]["name"],
                                   "sport": "futbol" if k.startswith("fut:") else "basket", "keys": {}})
        for comp in sorted(comps_of[k]): c["keys"][comp] = k
    for cid, c in clubs.items():
        if cid.startswith("acb:") and ACB_SLUGS.get(cid.split(":")[1]): c["acb"] = ACB_SLUGS[cid.split(":")[1]]
    print("clubs", len(clubs))
    return clubs

# ================================================================ main
def main():
    for fn in (build_nba, build_football, build_el, build_acb, build_extra):
        try: fn()
        except Exception as e:
            import traceback; traceback.print_exc()
            print("!! failed", fn.__name__, e, file=sys.stderr)
    enrich()
    try: build_players()
    except Exception as e:
        import traceback; traceback.print_exc()
    try: build_details()
    except Exception as e:
        import traceback; traceback.print_exc()
    for comp, mm in ALL.items():
        for r in mm.values():
            for k in (r["home"], r["away"]): EXTRA_USED.add(k)
    used = logos()
    # Keep: all past results of this season + upcoming within 75 days
    horizon = iso(NOW + timedelta(days=75))
    season_start = "2026-07-01" if NOW.month < 7 else f"{NOW.year}-07-01"
    keep = [m for m in MATCHES if season_start <= m["date"] <= horizon]
    keep.sort(key=lambda m: m["date"])
    for m in keep:
        for k in ("neutral",):
            if not m.get(k): m.pop(k, None)
    # crest fallback: reuse a same-club crest from another competition (e.g. ACB for EuroLeague)
    for k in used:
        t = TEAMS.get(k)
        if not t or t.get("logo"): continue
        for k2, t2 in TEAMS.items():
            if k2 != k and t2.get("logo") and (t["name"].startswith(t2["name"]) or t2["name"].startswith(t["name"])):
                t["logo"] = t2["logo"]; break
    for k in used:
        t = TEAMS.get(k)
        if not t: continue
        if k in MY_TINTS: t["tint"], t["tint2"] = MY_TINTS[k]; continue
        c1, c2 = crest_colors(os.path.join(OUT, t["logo"])) if t.get("logo") else (None, None)
        off = vivid(t.get("color"))
        if off:
            t["tint"] = off
            alt = next((c for c in (c1, c2) if c and hue_gap(c, off) > 0.08), None)
            if alt: t["tint2"] = alt
        else:
            if c1: t["tint"] = c1
            if c2: t["tint2"] = c2
    # Real Madrid basketball shares the club colours; Unicaja keeps its crest green
    for k in used:
        if TEAMS.get(k, {}).get("name") in ("Real Madrid",) and k != "fut:86": TEAMS[k]["tint"], TEAMS[k]["tint2"] = MY_TINTS["fut:86"]
    teams_out = {k: {kk: v for kk, v in TEAMS[k].items() if kk in ("name", "abbr", "short", "logo", "color", "tint", "tint2")} for k in used if k in TEAMS}
    # one calendar file per competition, every team
    os.makedirs(os.path.join(OUT, "matches"), exist_ok=True)
    counts = {}
    for comp, mm in ALL.items():
        lst = sorted(mm.values(), key=lambda r: r["date"])
        counts[comp] = len(lst)
        json.dump(lst, open(os.path.join(OUT, "matches", f"{comp}.json"), "w"), ensure_ascii=False, separators=(",", ":"))
    print("calendarios", counts)
    clubs = build_clubs(teams_out)
    tv_defaults = {c: {"list": [TV[t] for t in d["tv"]], "note": d["note"], "confirmed": d["confirmed"]} for c, d in DEFAULT_TV.items()}
    for c, meta in COMP.items():
        if c in ESPN_OF: meta["espn"] = "/".join(ESPN_OF[c])
    COMP.setdefault("el", {})["elcode"] = "E"
    if "eurocup" in COMP: COMP["eurocup"]["elcode"] = "U"
    for c in COMP: COMP[c]["n"] = counts.get(c, 0)
    out = {"generated": iso(NOW), "season": SY, "my": MY, "comps": COMP, "teams": teams_out, "matches": keep,
           "standings": STANDINGS, "players": PLAYERS, "clubs": clubs, "tvDefaults": tv_defaults}
    json.dump(out, open(os.path.join(OUT, "data.json"), "w"), ensure_ascii=False, separators=(",", ":"))
    # pack every referenced crest into one file (path -> base64 webp, 96px)
    import base64
    from PIL import Image
    pack = {}
    for t in teams_out.values():
        lp = t.get("logo")
        if not lp or lp in pack or not os.path.exists(os.path.join(OUT, lp)): continue
        im = Image.open(os.path.join(OUT, lp)); im = im.resize((96, 96), Image.LANCZOS)
        buf = io.BytesIO(); im.save(buf, "WEBP", quality=82, method=6)
        pack[lp] = base64.b64encode(buf.getvalue()).decode()
    json.dump(pack, open(os.path.join(OUT, "logos.json"), "w"), separators=(",", ":"))
    print("logos.json", len(pack), os.path.getsize(os.path.join(OUT, "logos.json")))
    print("matches", len(keep), "teams", len(teams_out), "size", os.path.getsize(os.path.join(OUT, "data.json")))

if __name__ == "__main__":
    main()
