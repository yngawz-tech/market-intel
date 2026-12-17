"""
US Market Intel - live PC window + pop-up alerts for NQ, ES and YM.
Watches macro news, top-10 companies and every sector (pre-market and live).
No extra installs: standard Python 3.10+ on Windows.

Run:   py intel_bot.py          (live window)
Test:  py intel_bot.py --test   (checks every source and shows a test pop-up)
"""
import base64, configparser, concurrent.futures as cf, json, queue, re, subprocess, sys, threading
import time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import xml.etree.ElementTree as ET

HERE = Path(__file__).parent
CONFIG_FILE = HERE / "config.ini"
STATE_FILE = HERE / "state.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) USMarketIntel/2.0"

# ================= what we watch =================
INDEXES = {"NQ": "NQ=F", "ES": "ES=F", "YM": "YM=F"}
SECTORS = {"Chips": "SMH", "Tech": "XLK", "Communication": "XLC", "Consumer (discretionary)": "XLY",
           "Banks / financials": "XLF", "Energy": "XLE", "Health": "XLV", "Industrials": "XLI",
           "Consumer staples": "XLP", "Utilities": "XLU", "Materials": "XLB", "Real estate": "XLRE",
           "Small caps": "IWM"}
TOP10 = {"Nvidia": "NVDA", "Microsoft": "MSFT", "Apple": "AAPL", "Alphabet": "GOOGL",
         "Amazon": "AMZN", "Meta": "META", "Broadcom": "AVGO", "Tesla": "TSLA"}
OIL_BIG = {"Exxon": "XOM", "Chevron": "CVX", "ConocoPhillips": "COP", "Shell": "SHEL", "BP": "BP",
           "TotalEnergies": "TTE", "Occidental": "OXY", "SLB (oil services)": "SLB"}
METALS_BIG = {"Newmont": "NEM", "Barrick": "B", "Agnico Eagle": "AEM", "Freeport (copper/gold)": "FCX",
              "Wheaton Precious": "WPM", "Franco-Nevada": "FNV", "Pan American Silver": "PAAS", "Kinross": "KGC"}
EARN_GROUPS = {"us": TOP10, "oil": OIL_BIG, "metals": METALS_BIG}
EARN_WEEKS = 4
MACRO_PRICES = {"10-year yield": "^TNX", "US dollar": "DX-Y.NYB", "Oil (WTI)": "CL=F", "VIX": "^VIX"}
INDEX_LEVELS = [1.0, 2.0, 3.0]     # % move vs yesterday's close -> alarm
SECTOR_LEVELS = [1.0, 2.0, 3.0]
STOCK_LEVELS = [2.0, 3.0, 5.0]

COMPANY_WORDS = ["nvidia", "nvda", "microsoft", "msft", "apple", "aapl", "alphabet", "google",
                 "amazon", "amzn", "meta platforms", "meta", "broadcom", "avgo", "tesla", "tsla"]
MACRO_WORDS = ["fed", "federal reserve", "fomc", "warsh", "powell", "rate hike", "rate cut",
               "interest rate", "rates", "cpi", "ppi", "inflation", "payrolls", "jobs report",
               "jobless claims", "unemployment", "gdp", "retail sales", "pmi", "ism", "treasury",
               "yields", "bond", "auction", "tariff", "tariffs", "sanctions", "iran", "china",
               "russia", "war", "ceasefire", "strike", "oil", "opec", "recession", "shutdown",
               "senate", "congress", "white house", "trump", "dollar"]
MARKET_WORDS = ["chip", "chips", "chipmakers", "semiconductor", "semiconductors", "ai stocks",
                "data center", "data centers", "tech stocks", "software stocks", "bank stocks",
                "banks", "regional banks", "energy stocks", "oil stocks", "retail stocks",
                "small caps", "nasdaq", "s&p 500", "dow", "stock futures", "futures", "wall street",
                "stocks", "selloff", "sell-off", "plunge", "plunges", "tumble", "tumbles", "slide",
                "slides", "sinks", "drops", "rally", "rallies", "surge", "surges", "jumps", "soars"]
HEAVY_WORDS = ["guidance", "outlook", "downgrade", "upgrade", "investigation", "probe", "lawsuit",
               "antitrust", "halt", "halted", "misses", "beats", "warns", "warning", "ban",
               "export controls", "layoffs", "default", "bankruptcy", "emergency", "breaking",
               "unexpectedly", "surprise", "record", "miss", "missing", "falls short", "cuts forecast",
               "raises forecast", "slump", "slumps", "crash", "crashes"]

def g_news(q):
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:1h")
            + "&hl=en-US&gl=US&ceid=US:en")

# name, url, check every N seconds, official (always relevant)?
FEEDS = [
    ("Fed", "https://www.federalreserve.gov/feeds/press_all.xml", 5, True),
    ("Fed speeches", "https://www.federalreserve.gov/feeds/speeches.xml", 15, True),
    # BLS removed 18 Nov 2026: bls.gov blocks this app (403). CPI / jobs times come from econ_calendar,
    # the numbers arrive via investingLive / CNBC / MarketWatch within seconds.
    ("BEA", "https://apps.bea.gov/rss/rss.xml", 10, True),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_bulletins", 4, False),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_marketpulse", 4, False),
    ("investingLive", "https://investinglive.com/feed", 3, False),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", 8, False),
    ("CNBC markets", "https://www.cnbc.com/id/20910258/device/rss/rss.html", 8, False),
    ("News", g_news("\"stock futures\" OR premarket OR nasdaq OR \"dow jones\" OR \"s&p 500\""), 20, False),
    ("News", g_news("nvidia OR semiconductor OR chipmakers OR \"AI stocks\" OR \"data center\""), 20, False),
    ("News", g_news("microsoft OR apple OR alphabet OR amazon OR meta OR broadcom OR tesla"), 20, False),
    ("News", g_news("\"federal reserve\" OR \"treasury yields\" OR \"jobs report\" OR inflation"), 20, False),
    ("News", g_news("tariffs OR sanctions OR iran OR china OR \"export controls\""), 20, False),
    ("News", g_news("\"bank stocks\" OR \"oil prices\" OR \"energy stocks\" OR \"software stocks\""), 45, False),
    ("News", g_news("\"retail stocks\" OR \"consumer spending\" OR \"small caps\" OR \"health stocks\""), 45, False),
]
SEC_CIKS = {"Nvidia": "0001045810", "Microsoft": "0000789019", "Apple": "0000320193",
            "Alphabet": "0001652044", "Amazon": "0001018724", "Meta": "0001326801",
            "Broadcom": "0001730168", "Tesla": "0001318605"}

def _rx(words):
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b", re.I)

RX = {"company": _rx(COMPANY_WORDS), "macro": _rx(MACRO_WORDS),
      "market": _rx(MARKET_WORDS), "heavy": _rx(HEAVY_WORDS)}

# ================= junk filter (Villiam's rule, 18 Nov 2026) =================
# Only news that can move NQ / ES / YM, oil or metals. No shopping, lifestyle, celebrity, sport,
# local accidents, listicles, opinion/promo sites or social posts. ONE filter for every panel, PC and iPhone.
JUNK_RX = _rx([
    "which should you buy", "should you buy", "is it time to buy", "worth buying", "stocks to buy", "stock to buy",
    "buy right now", "to buy now", "and to avoid", "best stocks", "top stocks", "cheap stocks", "penny stocks",
    "dividend stocks", "millionaire", "retire", "retirement", "passive income", "price prediction", "could make you",
    "product review", "hands-on", "how to", "tips for", "deal of the day", "black friday deal", "discount code", "coupon",
    "giveaway", "unboxing", "what to know about", "everything we know", "podcast", "webinar", "horoscope", "recipe",
    "quiz", "james bond", "casting", "movie", "film", "box office", "trailer", "actor", "actress", "celebrity",
    "singer", "album", "concert", "tv show", "episode", "oscars", "grammy", "wedding", "divorce", "dating",
    "nfl", "nba", "soccer", "olympics", "world cup", "parental controls", "e-bike", "e-bikes", "video game",
    # shopping / gadgets / consumer service
    "black friday", "cyber monday", "cyber week", "prime day", "clearance", "shoppers", "early deals", "tech deals",
    "making it cheaper", "cheaper than", "bluetooth", "home speaker", "charger", "airtag", "headphones", "earbuds",
    "smartwatch", "tv series", "comedy", "thriller", "streaming", "starring", "scam", "scammers", "fraud warning",
    "microsoft outlook", "where's my mail", "where’s my mail", "why it feels like", "cheapest", "headset",
    "gaming headset", "lowest price", "record low price", "price on amazon", "better buy", "buffett stock",
    "which stock", "stocks to own", "stock to own",
    # opinion / chatter / insider trivia / sport (19 Nov 2026)
    "jim cramer", "cramer says", "memo to", "outlook outage", "director sells", "director buys", "insider sells",
    "insider buys", "insider selling", "insider buying", "espn", "coach", "quarterback", "touchdown", "playoff"])
LABEL_JUNK = re.compile(r"^\s*(video|watch|opinion|commentary|column|podcast|sponsored)\s*:", re.I)
OUTLETS_RX = re.compile(r"\b\d+\s+outlets\b", re.I)          # "how 8 outlets framed it" round-ups
RIVER_CRASH = _rx(["riverboat", "cruise ship", "turnpike", "school bus", "mississippi river"])
WAR_RX = _rx(["attack", "attacked", "missile", "missiles", "strike", "strikes", "struck", "mine", "mines", "naval"])
OPINION_TAIL = re.compile(r"\((?:NASDAQ|NYSE|NYSEARCA|AMEX):[A-Z.]+\)\s*$|\([A-Z.]+:(?:NASDAQ|NYSE)\)\s*$")
ACCIDENT_RX = _rx(["crash", "crashes", "crashed", "collision", "collides", "capsized", "derailed", "injured",
                   "injures", "burnt", "burned", "firefighters", "passengers", "cruise ship", "riverboat",
                   "petrol tanker", "fuel tanker", "gas tanker", "truck", "lorry", "highway", "motorway",
                   "school bus", "steering"])
GEO_RX = _rx(["attack", "attacked", "attacks", "strike", "strikes", "struck", "missile", "missiles", "drone",
              "drones", "mine", "mines", "naval", "navy", "hormuz", "red sea", "houthi", "houthis", "iran",
              "iranian", "israel", "russia", "russian", "ukraine", "sanctions", "seized", "blockade", "refinery",
              "refineries", "pipeline", "terminal", "export", "exports", "outage", "shutdown", "halted",
              # market words: "Oil prices crash", "stocks crash" are market news, not road accidents
              "price", "prices", "stocks", "shares", "market", "markets", "futures", "crude", "brent", "wti",
              "gold", "silver", "index", "nasdaq", "dow", "s&p", "safe haven", "safe-haven", "inflation", "debt",
              "bitcoin", "dollar", "yields"])
JUNK_SOURCES = ("facebook", "tiktok", "instagram", "youtube", "reddit", "seeking alpha", "motley fool",
                "the motley fool", "zacks", "investorplace", "24/7 wall st", "simply wall st", "gurufocus", "ainvest")
SOURCE_TAIL = re.compile(r"\s[-–—|]\s([^-–—|]{2,40})\s*$")
WEAK_MACRO = {"china", "russia", "trump", "white house", "senate", "congress", "strike"}
ECON_RX = _rx(["tariff", "tariffs", "trade", "export", "exports", "imports", "chip", "chips", "semiconductor",
               "semiconductors", "rates", "inflation", "economy", "economic", "gdp", "stocks", "markets", "market",
               "futures", "yields", "bonds", "treasury", "dollar", "oil", "sanctions", "ban", "restrictions",
               "rare earth", "rare earths", "debt", "shutdown", "budget", "tax", "taxes", "spending", "earnings",
               "investment", "data center", "data centers", "fed", "deal"])
BUSINESS_RX = _rx(["earnings", "revenue", "sales", "profit", "guidance", "outlook", "forecast", "results", "quarter",
                   "q1", "q2", "q3", "q4", "deal", "acquisition", "acquire", "acquires", "merger", "buyout", "stake",
                   "investment", "invest", "invests", "capex", "spending", "data center", "data centers", "chip",
                   "chips", "gpu", "gpus", "export", "exports", "export controls", "china", "antitrust", "regulator",
                   "regulators", "probe", "investigation", "lawsuit", "fine", "fined", "ban", "tariff", "tariffs",
                   "stock", "shares", "analyst", "price target", "downgrade", "upgrade", "rating", "ceo", "cfo",
                   "resign", "resigns", "steps down", "layoffs", "job cuts", "buyback", "supply", "orders", "demand",
                   "market cap", "valuation", "sec", "ftc", "doj", "contract", "scandal", "exit", "exits",
                   "return to", "returns to", "ousted", "fired", "succession", "successor", "leadership",
                   "chief executive", "stocks", "focus list", "price target", "crisis"])
SMALLCAP_MOVE = re.compile(r"\bshares? (surge|surges|jump|jumps|soar|soars|plunge|plunges|tumble|tumbles|sink|sinks|"
                           r"slide|slides|drop|drops|rise|rises|fall|falls)\b", re.I)

def junk_source(src):
    """True for opinion / promo / social sites (Motley Fool, Simply Wall St, Facebook...)."""
    return (src or "").strip().lower().startswith(JUNK_SOURCES)

def junk(title):
    """Why this headline is noise ('' = keep). Used by every panel, PC and iPhone."""
    t = title or ""
    if JUNK_RX.search(t):
        return "lifestyle / promo"
    if LABEL_JUNK.search(t) or OUTLETS_RX.search(t):
        return "opinion / video / round-up"
    if RIVER_CRASH.search(t) and not WAR_RX.search(t):
        return "local accident"         # New Orleans riverboat crash follow-ups ("drone footage" is not an attack)
    m = SOURCE_TAIL.search(t)
    if m and m.group(1).strip().lower().startswith(JUNK_SOURCES):
        return "opinion / social source"
    if t.lstrip().startswith("#") or t.count("#") >= 2:
        return "social post"
    if OPINION_TAIL.search(t) and not (BUSINESS_RX.search(t) and RX["heavy"].search(t)) \
            and not (MOVE_RX.search(t) or RX["heavy"].search(t)):     # "Newmont slumps 8% (NEM:NYSE)" = real move
        return "opinion piece"          # "Alphabet: Why It Remains A Strong Buy (NASDAQ:GOOG)" style
    if ACCIDENT_RX.search(t) and not GEO_RX.search(t):
        return "local accident"
    if SMALLCAP_MOVE.search(t) and not (RX["company"].search(t) or sector_of(t) or INDEX_RX.search(t)):
        return "single small stock"     # e.g. "Lucky Strike shares surge 22%" - not an index driver
    return ""

# ================= time (New York) =================
def ny_now():
    utc = datetime.now(timezone.utc)
    def nth_sunday(y, m, n):
        d = datetime(y, m, 1, tzinfo=timezone.utc)
        return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
    start = nth_sunday(utc.year, 3, 2) + timedelta(hours=7)
    end = nth_sunday(utc.year, 11, 1) + timedelta(hours=6)
    return utc.astimezone(timezone(timedelta(hours=-4 if start <= utc < end else -5)))

def in_session(cfg):
    now = ny_now()
    return now.weekday() < 5 and cfg["settings"]["start_ny"] <= now.strftime("%H:%M") <= cfg["settings"]["end_ny"]

# ================= web =================
_COND = {}   # url -> (etag, last-modified, body): ask "anything new?" so fast polling stays light

def http_get(url, headers=None, timeout=10):
    h = {"User-Agent": UA, **(headers or {})}
    c = _COND.get(url)
    if c:
        if c[0]:
            h["If-None-Match"] = c[0]
        if c[1]:
            h["If-Modified-Since"] = c[1]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
            body = r.read()
            et, lm = r.headers.get("ETag"), r.headers.get("Last-Modified")
            if (et or lm) and len(_COND) < 400:
                _COND[url] = (et, lm, body)
            return body
    except urllib.error.HTTPError as e:
        if e.code == 304 and c:                  # nothing new since last time
            return c[2]
        raise

def http_post_json(url, payload, headers=None, timeout=20):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())

# ================= news =================
def parse_time(text):
    if not text:
        return None
    for fn in (lambda t: parsedate_to_datetime(t), lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))):
        try:
            return fn(text).astimezone(timezone.utc)
        except Exception:
            pass
    return None

def parse_feed(raw, source):
    items, atom = [], "{http://www.w3.org/2005/Atom}"
    root = ET.fromstring(raw)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = it.findtext("source") or source
        if source == "News" and " - " in title:
            title, src = title.rsplit(" - ", 1)
        if junk_source(src):
            continue                     # opinion / promo / social site - never shown, never counted in the mood
        items.append({"id": it.findtext("guid") or it.findtext("link") or title, "title": title,
                      "link": (it.findtext("link") or "").strip(), "source": src.strip(),
                      "time": parse_time(it.findtext("pubDate"))})
    for e in root.iter(atom + "entry"):
        link = e.find(atom + "link")
        items.append({"id": e.findtext(atom + "id") or e.findtext(atom + "title"),
                      "title": (e.findtext(atom + "title") or "").strip(),
                      "link": link.get("href") if link is not None else "", "source": source,
                      "time": parse_time(e.findtext(atom + "updated"))})
    return [i for i in items if i["title"]]

def score(title, always):
    if always:
        return 10
    if junk(title):
        return 0
    macro = {m.lower() for m in RX["macro"].findall(title)}
    if macro and macro <= WEAK_MACRO and not ECON_RX.search(title):
        macro = set()                 # politics only (China / Trump / Congress...) with nothing for markets
    big = RX["company"].search(title) or re.search(r"\b(jensen huang|huang|musk|nadella|tim cook|zuckerberg|pichai|jassy)\b",
                                                   title, re.I)
    # top-10 name + real business news (earnings, chips, probe, CEO exit...) = a market story on its own;
    # top-10 name without business news (products, gadgets, PR) = weak
    real = BUSINESS_RX.search(title) or RX["market"].search(title) or MOVE_RX.search(title)   # business or price action
    s = (3 if big and real else 0) + (2 if macro else 0) + (1 if len(macro) >= 2 else 0)
    s += 1 if RX["market"].search(title) else 0
    s += 1 if RX["heavy"].search(title) else 0
    return s

SECTOR_GROUPS = {   # sector words -> one subject name (so the box shows one story per sector)
    "Chips": ["chips", "chip stocks", "chipmakers", "chipmaker", "chip makers", "semiconductor stocks", "semiconductors",
              "semis", "ai chip stocks", "chip shares", "ai stocks"],
    "Tech / software": ["tech stocks", "tech shares", "technology stocks", "software stocks", "software shares",
                        "megacaps", "big tech", "magnificent seven", "cloud stocks"],
    "Banks": ["bank stocks", "bank shares", "banks", "regional banks", "lenders", "financials", "financial stocks"],
    "Energy / oil stocks": ["energy stocks", "energy shares", "oil stocks", "oil and gas stocks", "oil majors",
                            "refiners", "refiner", "refining stocks", "drillers", "shale producers",
                            "oilfield services", "oil producers"],
    "Miners": ["gold miners", "gold stocks", "gold mining stocks", "mining stocks", "miners", "silver miners",
               "copper miners", "junior miners", "junior gold miners", "precious metals stocks"],
    "Consumer / retail": ["retail stocks", "retailers", "consumer stocks", "consumer discretionary"],
    "Health": ["health stocks", "healthcare stocks", "pharma stocks", "drugmakers", "biotech stocks"],
    "Small caps": ["small caps", "small-cap stocks", "russell 2000"],
    "Other sectors": ["utilities", "airlines", "airline stocks", "homebuilders", "defense stocks",
                      "industrials", "transport stocks", "crypto stocks", "real estate stocks"],
}
SECTOR_RX = {g: _rx(w) for g, w in SECTOR_GROUPS.items()}
MOVE_RX = _rx(["rally", "rallies", "rise", "rises", "gain", "gains", "jump", "jumps", "surge", "surges", "soar",
               "soars", "climb", "climbs", "lift", "lifts", "rebound", "rebounds", "fall", "falls", "drop",
               "drops", "slide", "slides", "sink", "sinks", "tumble", "tumbles", "slump", "slumps", "plunge",
               "plunges", "sell-off", "selloff", "extend", "extends", "lead", "leads", "lag", "lags",
               "pressure", "weigh", "weighs", "hit", "hits", "boost", "boosts", "outperform", "underperform",
               "higher", "lower"])

ALARM_RX = re.compile(r"\b(UP|DOWN) [+-]\d")      # our own price alarms, e.g. "Chips UP +6.7% today"

def sector_of(title, groups=None):
    """'Chips', 'Banks', 'Miners'... when a headline says a whole sector is moving, else ''.
    groups: only these sectors count (each dashboard has its own)."""
    if not MOVE_RX.search(title):
        return ""
    return next((g for g, rx in SECTOR_RX.items() if (groups is None or g in groups) and rx.search(title)), "")

PANEL_SECTORS = {"us": [g for g in SECTOR_GROUPS if g not in ("Miners", "Energy / oil stocks")],
                 "oil": ["Energy / oil stocks"], "metals": ["Miners"]}

COMPANY_ALIASES = {"jensen huang": "Nvidia", "huang": "Nvidia", "nvda": "Nvidia", "msft": "Microsoft",
                   "aapl": "Apple", "google": "Alphabet", "googl": "Alphabet", "amzn": "Amazon", "aws": "Amazon",
                   "avgo": "Broadcom", "tsla": "Tesla", "musk": "Tesla", "meta platforms": "Meta",
                   "exxonmobil": "Exxon", "aramco": "Saudi Aramco", "saudi aramco": "Saudi Aramco"}

def subject_of(title):
    """One subject per story: the sector when a whole sector is moving, else the big company, else ''."""
    sec = sector_of(title)
    if sec:
        return "sector:" + sec
    t = title.lower()
    names = {**{n.lower().split(" (")[0]: n for g in (TOP10, OIL_BIG, METALS_BIG) for n in g}, **COMPANY_ALIASES}
    hits = [(m.start(), names[m.group(0)]) for k in names
            for m in [re.search(r"\b" + re.escape(k) + r"\b", t)] if m]
    if hits:
        return "co:" + min(hits)[1]
    sec = sector_of(title)
    return "sector:" + sec if sec else ""

def kind_of(title, source):
    if source.startswith(("Fed", "BLS", "BEA")):
        return "MACRO"
    if source.startswith("SEC"):
        return "COMPANY"
    if sector_of(title):
        return "SECTOR"
    if RX["company"].search(title):
        return "COMPANY"
    return "MACRO" if RX["macro"].search(title) else "SECTOR"

TOPIC_SYMBOLS = [  # headline words -> the price that should confirm it
    (_rx(["chip", "chips", "chipmakers", "semiconductor", "semiconductors", "nvidia", "broadcom",
          "ai stocks", "data center", "data centers"]), "SMH"),
    (_rx(["bank", "banks", "bank stocks", "regional banks", "lenders"]), "XLF"),
    (_rx(["oil", "opec", "crude", "energy stocks"]), "XLE"),
    (_rx(["software", "software stocks", "tech stocks", "cloud"]), "XLK"),
    (_rx(["retail", "retail stocks", "consumer spending", "amazon", "tesla"]), "XLY"),
    (_rx(["small caps", "russell"]), "IWM"),
]
OFFICIAL_BIG = _rx(["employment situation", "payroll", "payrolls", "consumer price index", "cpi",
                    "producer price", "gdp", "gross domestic product", "fomc statement",
                    "federal reserve issues", "monetary policy", "rate", "pce", "personal income"])

def impact(title, source, always, qs):
    """How likely this headline leads the market (higher = bigger)."""
    imp = score(title, False)
    if always and OFFICIAL_BIG.search(title):
        imp += 7
    if RX["heavy"].search(title) and (RX["company"].search(title) or RX["market"].search(title)):
        imp += 2
    if sector_of(title):
        imp += 4                                  # a whole sector moving = market driver
    syms = [sym for rx, sym in TOPIC_SYMBOLS if rx.search(title)]
    syms += [sym for n, sym in TOP10.items() if re.search(r"\b" + re.escape(n.lower()) + r"\b", title.lower())]
    if any(abs(pct(qs.get(s))) >= 2 for s in syms if s in qs):
        imp += 4                                  # price already confirms the story
    if any(abs(pct(qs[s])) >= 1 for s in INDEXES.values() if s in qs):
        imp += 1
    import econ_calendar
    return imp + econ_calendar.boost(sys.modules[__name__], title, "us")

def words(t):
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) > 3}

def is_duplicate(title, recent):
    w = words(title)
    return any(w and r and len(w & set(r)) / len(w | set(r)) > 0.5 for r in recent)

COMMODITY_RX = _rx(["oil", "crude", "brent", "wti", "opec", "gasoline", "natural gas", "gold", "silver",
                    "bullion", "platinum", "copper", "refinery", "tanker", "tankers"])
INDEX_RX = _rx(["stocks", "stock futures", "equities", "equity", "futures", "nasdaq", "s&p", "s&p 500", "dow",
                "wall street", "fed", "inflation", "yields", "treasury", "recession", "tariff", "tariffs"])

FOREIGN_MKT_RX = re.compile(r"\b(china['’]?s|chinese|hong kong|hang seng|shanghai|shenzhen|csi 300|europe['’]?s|"
                            r"european|stoxx|dax|ftse|japan['’]?s|nikkei|topix|india['’]?s|sensex|nifty|asian|"
                            r"asia['’]?s|korea['’]?s|kospi|australia['’]?s|asx|canada['’]?s|tsx)\b", re.I)
US_MKT_RX = re.compile(r"\b(u\.?s\.?|us|american|wall street|s&p|nasdaq|dow|fed|treasur(y|ies)|nvidia|microsoft|apple|"
                       r"alphabet|google|amazon|meta|broadcom|tesla)\b", re.I)

def us_relevant(title):
    """US box = only what can move NQ, ES and YM. No oil / metals sector stories, no pure commodity news,
    no foreign-market-only stories ("China's consumer stocks back in demand")."""
    if sector_of(title, ["Energy / oil stocks", "Miners"]):
        return False
    if FOREIGN_MKT_RX.search(title) and not US_MKT_RX.search(title):
        return False
    return not (COMMODITY_RX.search(title) and not INDEX_RX.search(title))

def pick_top(items, cfg, n=3, panel="us", read=None, tone=None):
    """ONE rule for every top-drivers box (US, Oil, Metals; PC and iPhone):
    only real news (never our own "X UP +2%" price alarms - the tickers and sector table show those),
    one story per subject. Order: 1-2 sector stories first (what exactly is moving a sector),
    then the most important other news. 3 stories; a 4th only when it is extra important.
    When 'My read' is UP or DOWN with HIGH or LOW confidence, news that backs that read comes first
    (then neutral news, news against the read last), so the box explains the read."""
    day = ny_now().strftime("%Y-%m-%d")
    level = int(cfg["settings"].get("top_story_level", "7")) if cfg else 7
    groups = PANEL_SECTORS.get(panel)
    fresh = sorted([t for t in items if t.get("day") == day and not ALARM_RX.search(t["title"])
                    and not junk(t["title"]) and (panel != "us" or us_relevant(t["title"]))],
                   key=lambda t: t["time"], reverse=True)
    fresh.sort(key=lambda t: -t.get("impact", 0))          # stable: newest wins a tie
    if read and tone and read.get("bias") in ("UP", "DOWN"):      # any UP / DOWN read: backing news first
        d = 1 if read["bias"] == "UP" else -1
        def way(title):                                      # the first up/down word in the headline decides
            up, dn = tone[0].search(title), tone[1].search(title)
            if up and dn:
                return 1 if up.start() < dn.start() else -1
            return 1 if up else -1 if dn else 0
        fresh.sort(key=lambda t: -(way(t["title"]) * d))      # backs the read > neutral > against it
        ok = [t for t in fresh if way(t["title"]) * d >= 0]
        if len(ok) >= n and read.get("conf") in ("high", "low"):
            fresh = ok                                       # HIGH / LOW: news against the read stays out of the box
    out, used = [], set()
    def same(t):
        subj = subject_of(t["title"])
        if subj and subj in used:
            return True
        w = words(t["title"])
        return any(len(w & words(o["title"])) >= 4 or is_duplicate(t["title"], [sorted(words(o["title"]))])
                   for o in out)
    def take(t):
        out.append(t)
        used.add(subject_of(t["title"]))
    for t in fresh:                                          # 1) up to 2 sector stories, on top
        if sum(1 for o in out if sector_of(o["title"], groups)) < 2 and sector_of(t["title"], groups) and not same(t):
            take(t)
    for t in fresh:                                          # 2) the rest, most important first
        if len(out) < n and not same(t):
            take(t)
    extra = next((t for t in fresh if t not in out and not same(t) and t.get("impact", 0) >= level + 7), None)
    if extra and len(out) == n:                              # 3) a 4th only if extra important
        take(extra)
    return out

# ================= prices (Yahoo, free, may be delayed) =================
SERIES = {}   # symbol -> today's 5-min closes [(unix time, close)] - for the "Market reacted" pin
def quote(sym):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym)
           + "?interval=5m&range=1d&includePrePost=true")
    d = json.loads(http_get(url))["chart"]["result"][0]
    prev = d["meta"].get("chartPreviousClose") or d["meta"].get("previousClose")
    closes = [c for c in d["indicators"]["quote"][0]["close"] if c is not None]
    SERIES[sym] = [(t, c) for t, c in zip(d.get("timestamp") or [], d["indicators"]["quote"][0]["close"]) if c is not None]
    return (closes[-1] if closes else d["meta"]["regularMarketPrice"]), prev

def pct(q):
    return (q[0] / q[1] - 1) * 100 if q and q[1] else 0.0

class Prices:
    def __init__(self, seconds=30):
        self.seconds, self.t, self.data, self.lock = seconds, 0, {}, threading.Lock()
    def refresh(self, force=False):
        if not force and time.time() - self.t < self.seconds:
            return self.data
        syms = [*INDEXES.values(), *SECTORS.values(), *TOP10.values(), *MACRO_PRICES.values()]
        out = {}
        with cf.ThreadPoolExecutor(12) as ex:
            futs = {ex.submit(quote, s): s for s in syms}
            for f in cf.as_completed(futs):
                try:
                    out[futs[f]] = f.result()
                except Exception:
                    pass
        if out:
            with self.lock:
                self.data, self.t = out, time.time()
        return self.data
    def get(self):
        with self.lock:
            return dict(self.data)

def index_line(qs):
    parts = [f"{n} {pct(qs[s]):+.1f}%" for n, s in INDEXES.items() if s in qs]
    return " | ".join(parts) if parts else "prices unavailable"

def sector_ranking(qs):
    return sorted(((n, pct(qs[s])) for n, s in SECTORS.items() if s in qs), key=lambda x: -x[1])

# ================= earnings (top-10 only, Nasdaq calendar, free) =================
WHEN = {"time-pre-market": "before the open", "time-after-hours": "after the close"}

def nasdaq_earnings(day):
    url = f"https://api.nasdaq.com/api/calendar/earnings?date={day:%Y-%m-%d}"
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/130.0 Safari/537.36", "Accept": "application/json, text/plain, */*",
           "Accept-Language": "en-US,en;q=0.9", "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
    j = json.loads(http_get(url, hdr, timeout=20))
    return ((j.get("data") or {}).get("rows")) or []

class Earnings:
    """Big-name earnings for US, oil and metals in one scan of the Nasdaq calendar.
    If Nasdaq fails: keep the last list, try again in 10 min, and (PC) borrow the cloud's copy."""
    shared = None                       # the oil and metals panels read the same scan
    def __init__(self, hours=4):
        self.seconds, self.t, self.items, self.status = hours * 3600, 0, [], "loading..."
        self.groups = {g: [] for g in EARN_GROUPS}
        Earnings.shared = self
    def refresh(self, force=False):
        if not force and time.time() - self.t < self.seconds:
            return self.items
        today = ny_now().date()
        days = [today + timedelta(days=i) for i in range(EARN_WEEKS * 7) if (today + timedelta(days=i)).weekday() < 5]
        found, ok = {g: [] for g in EARN_GROUPS}, 0
        with cf.ThreadPoolExecutor(3) as ex:
            for day, rows in zip(days, ex.map(lambda d: self._safe(d), days)):
                if rows is None:
                    continue
                ok += 1
                for r in rows:
                    sym = (r.get("symbol") or "").upper()
                    for g, names in EARN_GROUPS.items():
                        name = next((n for n, s in names.items() if s == sym or (s == "GOOGL" and sym == "GOOG")), None)
                        if name and not any(f["name"] == name for f in found[g]):
                            found[g].append({"date": day.isoformat(), "name": name, "symbol": sym,
                                             "when": WHEN.get(r.get("time", ""), "time not set yet"),
                                             "eps": r.get("epsForecast") or "n/a", "last": r.get("lastYearEPS") or "n/a",
                                             "ests": r.get("noOfEsts") or "?"})
        if ok >= len(days) // 2:
            self.groups = {g: sorted(v, key=lambda f: f["date"]) for g, v in found.items()}
            self.items, self.t, self.status = self.groups["us"], time.time(), "ok"
        else:
            self.t = time.time() - self.seconds + 600          # try again in 10 min, not every check
            if not any(self.groups.values()) and not self._from_cloud():
                self.status = "earnings calendar unavailable (Nasdaq not answering) - retrying"
        return self.items
    def _from_cloud(self):
        """PC fallback: the cloud keeps its own copy of the earnings list on GitHub."""
        try:
            st = json.loads(http_get("https://raw.githubusercontent.com/yngawz-tech/market-intel/state/state.json"))
            g = (st.get("earn_cache") or {}).get("groups")
            today = ny_now().date().isoformat()
            if g:
                self.groups = {k: [e for e in g.get(k, []) if e["date"] >= today] for k in EARN_GROUPS}
                self.items, self.status = self.groups["us"], "ok"
                return True
        except Exception:
            pass
        return False
    def lines(self, group, n=5):
        """(lines, message) for one panel."""
        items = self.groups.get(group, [])
        if items:
            return [earnings_line(e) for e in items[:n]], ""
        word = {"us": "", "oil": " oil", "metals": " metals"}[group]
        return [], (f"None of the big{word} names report in the next {EARN_WEEKS} weeks"
                    if self.status == "ok" else self.status)
    @staticmethod
    def _safe(day):
        try:
            return nasdaq_earnings(day)
        except Exception:
            return None

def ai_expect(cfg, e):
    key = cfg["ai"].get("anthropic_api_key", "").strip()
    if not key:
        return ""
    prompt = (f"{e['name']} ({e['symbol']}) reports earnings {e['when']}. Profit estimate {e['eps']} per share "
              f"(a year ago {e['last']}). In max 2 very short lines, simple words, for an NQ/ES/YM futures "
              "trader: what the market will focus on in this report, and when the index reaction is likely. "
              "No advice, no predictions of the result.")
    try:
        r = http_post_json("https://api.anthropic.com/v1/messages",
                           {"model": cfg["ai"].get("model", "claude-haiku-5-5"), "max_tokens": 120,
                            "messages": [{"role": "user", "content": prompt}]},
                           {"x-api-key": key, "anthropic-version": "2023-06-01"})
        return r["content"][0]["text"].strip()
    except Exception:
        return ""

def earnings_line(e):
    d = datetime.fromisoformat(e["date"])
    return f"{d:%a %d %b}  ·  {e['name']}  ·  {e['when']}  ·  profit est. {e['eps']}"

# ================= outputs =================
def toast(title, body):
    """Windows pop-up notification (bottom-right) using built-in PowerShell."""
    if sys.platform != "win32":
        return
    esc = lambda s: (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                     .replace('"', "&quot;").replace("'", "&apos;"))
    xml = (f'<toast><visual><binding template="ToastGeneric"><text>{esc(title)}</text>'
           f'<text>{esc(body)}</text></binding></visual>'
           '<audio src="ms-winsoundevent:Notification.Default"/></toast>')
    ps = ("[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
          "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]|Out-Null;"
          f"$d=New-Object Windows.Data.Xml.Dom.XmlDocument;$d.LoadXml('{xml}');"
          "$t=New-Object Windows.UI.Notifications.ToastNotification $d;"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($t)")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-EncodedCommand", enc], creationflags=0x08000000)
    except Exception as e:
        print("Pop-up failed:", e)

TG_CFG = {}          # set by Engine: lets econ_calendar send "My read turned HIGH / LOW" to the phone

def tg_mode(cfg):
    """[telegram] send = top (default: top stories + HIGH/LOW read changes) / all / off"""
    return cfg["telegram"].get("send", "top").strip().lower() if cfg and "telegram" in cfg else "off"

def tg_notify(text):
    """Phone message without a cfg at hand (used for the HIGH / LOW read change)."""
    cfg = TG_CFG.get("cfg")
    if cfg and tg_mode(cfg) != "off":
        threading.Thread(target=tg_send, args=(cfg, text), daemon=True).start()

def tg_send(cfg, text):
    token, chat = cfg["telegram"].get("bot_token", "").strip(), cfg["telegram"].get("chat_id", "").strip()
    if not token or not chat:
        return False
    try:
        http_post_json(f"https://api.telegram.org/bot{token}/sendMessage",
                       {"chat_id": chat, "text": text, "disable_web_page_preview": True})
        return True
    except Exception as e:
        print("Telegram failed:", e)
        return False

def ai_note(cfg, title, source, moves):
    key = cfg["ai"].get("anthropic_api_key", "").strip()
    if not key:
        return ""
    prompt = (f"Headline: {title}\nSource: {source}\nFutures now: {moves}\n\n"
              "You help an intraday trader of NQ, ES and YM futures. If this headline is unlikely to move "
              "US index futures or a major sector today, reply only SKIP. Otherwise start with 'IMPACT n' "
              "(n = 1 small to 5 can lead the whole market), then max 2 very short lines, simple words: "
              "1) why it matters, 2) which of NQ / ES / YM (or which sector) is most affected and which "
              "direction. No advice, no entries.")
    try:
        r = http_post_json("https://api.anthropic.com/v1/messages",
                           {"model": cfg["ai"].get("model", "claude-haiku-5-5"), "max_tokens": 120,
                            "messages": [{"role": "user", "content": prompt}]},
                           {"x-api-key": key, "anthropic-version": "2023-06-01"})
        return r["content"][0]["text"].strip()
    except Exception as e:
        print("AI note failed:", e)
        return ""

# ================= engine =================
def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {"seen": [], "recent": [], "alarms": [], "followups": [], "seeded": False,
                "hello": "", "snaps": []}

def save_state(st):
    for k, n in (("seen", 5000), ("recent", 200), ("alarms", 800), ("snaps", 50), ("earn", 100), ("top", 40), ("econ", 100)):
        st[k] = st.get(k, [])[-n:]
    tmp = STATE_FILE.with_suffix(".tmp")          # write a copy first, then swap: closing the window
    tmp.write_text(json.dumps(st))                 # mid-save can never leave an empty file again
    tmp.replace(STATE_FILE)

class Engine:
    def __init__(self, cfg, out_queue=None):
        self.cfg, self.q, self.st = cfg, out_queue, load_state()
        TG_CFG["cfg"] = cfg
        self.st.setdefault("snaps", [])
        self.st.setdefault("earn", [])
        self.prices, self.last_poll, self.status = Prices(), {}, "Starting..."
        self._news_lock = threading.RLock()
        self.earnings = Earnings()
        self.core = sys.modules[__name__]
        try:
            import econ_calendar
            econ_calendar.breaking_init(self.st)
        except Exception:
            pass
        self.st.setdefault("tone", [])
        self.st.setdefault("top", [])
        self.web_alerts = []          # same alerts, for the iPhone page

    def top_today(self):
        import us_opinion
        return pick_top(self.st["top"], self.cfg, 3, "us", getattr(self, "_last_read", None),
                        (us_opinion.UP_RX, us_opinion.DOWN_RX))

    def add_top(self, kind, title, line, imp):
        day = ny_now().strftime("%Y-%m-%d")
        self.st["top"] = [t for t in self.st["top"] if t["day"] == day]
        self.st["top"].append({"day": day, "time": ny_now().strftime("%H:%M"), "kind": kind,
                               "title": title, "line": line, "impact": imp})
        self.st["top"] = self.st["top"][-40:]        # keep all of today's; the box picks the newest big ones

    def emit(self, kind, title, lines, link="", imp=0):
        stamp = ny_now().strftime("%H:%M")
        top = imp >= int(self.cfg["settings"].get("top_story_level", "7"))
        if top:
            self.add_top(kind, title, lines[0] if lines else "", imp)
        if self.q is not None:
            self.q.put({"time": stamp, "kind": kind, "title": title, "lines": lines, "link": link, "top": top})
        self.web_alerts.append({"time": stamp, "kind": kind, "title": title, "lines": lines, "link": link, "top": top})
        del self.web_alerts[:-150]
        if self.cfg["settings"].get("popups", "yes").lower().startswith("y"):
            toast(("TOP STORY · " if top else "") + f"{kind} · {stamp} NY",
                  title + ("\n" + lines[0] if lines else ""))
        mode = tg_mode(self.cfg)
        if mode == "all" or (mode == "top" and top and kind != "REACTION"):   # phone: only what matters
            threading.Thread(target=tg_send, daemon=True, args=(self.cfg, ("TOP · " if top else "") + f"{kind} · {stamp} NY\n{title}\n"
                             + "\n".join(lines[:2]) + (f"\n{link}" if link else ""))).start()
        print(f"[{stamp}] {kind}: {title}")

    def feeds(self):
        feeds = list(FEEDS)
        try:
            import econ_calendar
            feeds += econ_calendar.BREAK_FEEDS          # fast squawk + White House, every 60 s: Breaking line only
        except Exception:
            pass
        try:                                     # 1 min before to 3 min after a big US number: official sites every 1 s
            import econ_calendar
            if econ_calendar.get(self.core).near("us", before=1, after=3):
                feeds = [(n, u, 1 if always else iv, always) for n, u, iv, always in feeds]
        except Exception:
            pass
        email = self.cfg["sec"].get("contact_email", "").strip()
        if email:
            for name, cik in SEC_CIKS.items():
                feeds.append((f"SEC filing {name}", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                              f"&CIK={cik}&type=8-K&dateb=&owner=include&count=5&output=atom", 90, True))
        return feeds

    def fetch(self, feed):
        hdr = {"User-Agent": f"USMarketIntel {self.cfg['sec']['contact_email'].strip()}"} if "sec.gov" in feed[1] else None
        return parse_feed(http_get(feed[1], hdr, timeout=6), feed[0])

    def check_news(self, speed=None):
        """speed='fast': sources checked every 5 s or quicker (own thread); 'slow': the rest."""
        now = time.time()
        due = [f for f in self.feeds() if now - self.last_poll.get(f[1], 0) >= f[2]
               and (speed is None or (f[2] <= 5) == (speed == "fast"))]
        if not due:
            return
        results = []
        with cf.ThreadPoolExecutor(10) as ex:
            futs = {ex.submit(self.fetch, f): f for f in due}
            for fut in cf.as_completed(futs):
                f = futs[fut]
                self.last_poll[f[1]] = now
                fails = self.__dict__.setdefault("_fails", {})
                try:
                    results.append((f, fut.result()))
                    fails.pop(f[1], None)
                except Exception:          # source refused or too slow: wait longer so we don't get blocked
                    fails[f[1]] = fails.get(f[1], 0) + 1
                    self.last_poll[f[1]] = now + min(300, max(10, f[2]) * fails[f[1]])
        with self._news_lock:
            self._process_news(results, now)

    def _process_news(self, results, now):
        st, seen = self.st, set(self.st["seen"])
        max_age = timedelta(minutes=int(self.cfg["settings"].get("max_news_age_minutes", "45")))
        utc_now = datetime.now(timezone.utc)
        for (name, _, _, always), items in results:
            for it in items:
                key = it["id"] or it["title"]
                if key in seen:
                    continue
                seen.add(key)
                st["seen"].append(key)
                if not st["seeded"]:
                    continue
                if it["time"] and utc_now - it["time"] > max_age:
                    continue
                try:
                    import econ_calendar
                    econ_calendar.breaking_seen(self.core, st, it)
                except Exception:
                    pass
                if name.startswith("BRK "):                # breaking-only sources never go into the alerts
                    continue
                if score(it["title"], always) < 3 or is_duplicate(it["title"], st["recent"]):
                    continue
                st["recent"].append(sorted(words(it["title"])))
                try:
                    import us_opinion
                    us_opinion.record_tone(st, it["title"])
                except Exception:
                    pass
                qs = self.prices.get()           # last prices (max 30 s old) - don't wait for a new download
                moves = index_line(qs)
                note = ai_note(self.cfg, it["title"], it["source"], moves)
                if note.upper().startswith("SKIP"):
                    continue
                imp = impact(it["title"], name, always, qs)
                m = re.match(r"\s*IMPACT\s*:?\s*(\d)", note, re.I)
                if m:
                    imp += (int(m.group(1)) - 3) * 2
                    note = note[m.end():].strip()
                age = f" · {max(0, int((utc_now - it['time']).total_seconds() // 60))} min old" if it["time"] else ""
                lines = [moves, f"{it['source']}{age}"] + ([note] if note else [])
                self.emit(kind_of(it["title"], name), it["title"], lines, it["link"], imp)
                base = {s: q[0] for s, q in qs.items() if s in INDEXES.values()}
                if base and (always or imp >= int(self.cfg["settings"].get("top_story_level", "7"))):
                    # "5 minutes after" check only for top stories - not for every headline
                    st["followups"].append({"title": it["title"][:90], "due": now + 300, "base": base, "imp": imp})
        st["seeded"] = True

    def check_followups(self):
        now, keep, due = time.time(), [], []
        for fu in self.st["followups"]:
            if now < fu["due"]:
                keep.append(fu)
            elif now - fu["due"] <= 600:       # stale (app was closed) - skip
                due.append(fu)
        self.st["followups"] = keep
        if not due:
            return
        # several headlines due together = ONE market move: show one reaction, for the most important headline
        fu = max(due, key=lambda f: f.get("imp", 0))
        qs = self.prices.get()
        moves = {n: (qs[s][0] / fu["base"][s] - 1) * 100 for n, s in INDEXES.items() if s in qs and s in fu["base"]}
        parts = [f"{n} {m:+.2f}%" for n, m in moves.items()]
        if parts and max(abs(m) for m in moves.values()) >= 0.15:       # no "+0.00%" spam: only a real reaction
            self.emit("REACTION", fu["title"], ["5 minutes after: " + " | ".join(parts)])

    def check_alarms(self):
        qs = self.prices.get()
        try:
            import econ_calendar
            econ_calendar.check_reacted(self.core, self.st, "us", qs, self.top_today())
        except Exception:
            pass
        day = ny_now().strftime("%Y-%m-%d")
        for group, levels, label in ((INDEXES, INDEX_LEVELS, "INDEX"), (SECTORS, SECTOR_LEVELS, "SECTOR MOVE"),
                                     (TOP10, STOCK_LEVELS, "BIG NAME MOVE")):
            for name, sym in group.items():
                if sym not in qs:
                    continue
                p = pct(qs[sym])
                hit = [lv for lv in levels if abs(p) >= lv]
                if not hit:
                    continue
                key = f"{day}:{sym}:{'up' if p > 0 else 'down'}:{max(hit)}"
                if key in self.st["alarms"]:
                    continue
                self.st["alarms"].append(key)
                when = "pre-market" if ny_now().strftime("%H:%M") < "09:30" else "today"
                big = (label == "SECTOR MOVE" and max(hit) >= 2) or (label == "BIG NAME MOVE" and max(hit) >= 3)
                self.emit(label, f"{name} {'UP' if p > 0 else 'DOWN'} {p:+.1f}% {when}", [index_line(qs)],
                          imp=(8 + int(abs(p)) if label == "SECTOR MOVE" else 8) if big else 0)

    def check_snapshots(self):
        now = ny_now()
        hm, day = now.strftime("%H:%M"), now.strftime("%Y-%m-%d")
        for t in [x.strip() for x in self.cfg["settings"].get("sector_snapshots_ny", "").split(",") if x.strip()]:
            key = f"{day}:{t}"
            if hm >= t and key not in self.st["snaps"] and hm <= (datetime.strptime(t, "%H:%M") + timedelta(minutes=10)).strftime("%H:%M"):
                self.st["snaps"].append(key)
                rank = sector_ranking(self.prices.get())
                if rank:
                    lead = ", ".join(f"{n} {p:+.1f}%" for n, p in rank[:3])
                    lag = ", ".join(f"{n} {p:+.1f}%" for n, p in rank[-3:][::-1])
                    self.emit("SECTOR SNAPSHOT", f"Leading: {lead}", [f"Lagging: {lag}", index_line(self.prices.get())])

    def check_earnings(self):
        now = ny_now()
        if now.strftime("%H:%M") < self.cfg["settings"].get("earnings_alert_ny", "07:00"):
            return
        today = now.date()
        nxt = today + timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        for e in self.earnings.items:
            label = {today.isoformat(): "EARNINGS TODAY", nxt.isoformat(): "EARNINGS TOMORROW"}.get(e["date"])
            key = f"{today}:{e['symbol']}:{label}"
            if not label or key in self.st["earn"]:
                continue
            self.st["earn"].append(key)
            watch = ai_expect(self.cfg, e) or (
                "Watch: profit vs estimate, sales and next-quarter guidance. "
                + ("Index reaction after 16:00 NY and at tomorrow's open." if e["when"] == "after the close"
                   else "Index reaction at the 09:30 NY open." if e["when"] == "before the open" else ""))
            self.emit(label, f"{e['name']} reports {e['when']}",
                      [f"Profit estimate {e['eps']} per share (a year ago {e['last']}, {e['ests']} analysts)", watch])

    def check_econ(self):
        """Every morning: today's big US news as an alert; 15 minutes before each one: COMING UP."""
        import econ_calendar
        cal = econ_calendar.get(self.core)
        now = ny_now()
        day, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
        self.st.setdefault("econ", [])
        if hm >= self.cfg["settings"].get("earnings_alert_ny", "07:00") and f"{day}:today" not in self.st["econ"]:
            self.st["econ"].append(f"{day}:today")
            b = cal.banner("us")
            if b["today"]:
                self.emit("TODAY'S NEWS", "  ·  ".join(l["text"] for l in b["today"]),
                          [x for x in (b["why"], "This week: " + b["week"]) if x], imp=8)
            else:
                self.emit("TODAY'S NEWS", "No big US news today", ["This week: " + b["week"]])
        for g in cal.groups("us"):
            mins = (g["t"] - now).total_seconds() / 60
            key = f"{g['t']:%Y-%m-%d %H:%M}:{g['short']}"
            if g["big"] and g["short"] != "US holiday" and 0 < mins <= 15 and key not in self.st["econ"]:
                self.st["econ"].append(key)
                self.emit("COMING UP", f"{g['short']} at {g['t']:%H:%M} NY (in {int(mins)} min)",
                          [x for x in (g["why"], cal.detail(g)) if x])

    def fast_news_forever(self):
        """Own thread: the quickest sources every 1-5 s, never held up by prices or slower sites."""
        while True:
            try:
                if in_session(self.cfg) and self.st.get("seeded"):
                    self.check_news("fast")
            except Exception as e:
                print("[fast news]", e.__class__.__name__)
            time.sleep(1)

    def _earnings_bg(self):
        """The earnings scan can take minutes when Nasdaq is slow: never let it hold up the news."""
        if getattr(self, "_earn_busy", False):
            return
        self._earn_busy = True
        def go():
            try:
                self.earnings.refresh()
            except Exception:
                pass
            finally:
                self._earn_busy = False
        threading.Thread(target=go, daemon=True).start()

    def _fast_start(self):
        """First open: take today's news the cloud collected while the PC was off (all panels see it at once)."""
        try:
            import econ_calendar
            with self._news_lock:
                econ_calendar.merge_cloud_day(self.core, self.st, "state.json")
                for a in self.st.pop("_cloud_web", []):
                    self.web_alerts.append(a)
                    if self.q is not None:
                        self.q.put(a)
                del self.web_alerts[:-150]
            if not self.earnings.items:
                self.earnings._from_cloud()                # earnings list at once; the Nasdaq scan runs behind
        except Exception as e:
            print("[fast start]", e.__class__.__name__)

    def run_forever(self):
        secs = int(self.cfg["settings"].get("check_seconds", "15"))
        self._fast_start()
        threading.Thread(target=self.fast_news_forever, daemon=True).start()
        while True:
            try:
                try:
                    import econ_calendar
                    econ_calendar.get(self.core).refresh()
                except Exception:
                    pass
                self.prices.refresh()
                self._earnings_bg()
                if in_session(self.cfg):
                    today = ny_now().strftime("%Y-%m-%d")
                    if self.st.get("hello") != today:
                        self.st["hello"] = today
                        self.emit("LIVE", "Alerts are ON", [index_line(self.prices.get())])
                    self.status = f"Live · last check {ny_now():%H:%M:%S} NY"
                    self.check_news(None if not self.st.get("seeded") else "slow")
                    with self._news_lock:           # the fast-news thread writes to the same memory
                        self.check_alarms()
                        self.check_snapshots()
                        self.check_earnings()
                        self.check_followups()
                        self.check_econ()
                        if time.time() - getattr(self, "_saved", 0) > 15:     # write the file every 15 s, not every check
                            save_state(self.st)
                            self._saved = time.time()
                else:
                    self.status = f"Waiting · alerts start {self.cfg['settings']['start_ny']} NY (Mon-Fri)"
                time.sleep(secs)
            except Exception as e:
                self.status = f"Error, retrying: {e.__class__.__name__}"
                time.sleep(30)

# ================= window =================
GOLD, BLACK, GREY, LINE, BG = "#D4A72C", "#DADADA", "#8A8A8A", "#2E2E2E", "#161616"
DOWN = "#9A9A9A"   # down moves: soft grey on dark background
RED = "#E88A8A"    # light red: only "My read" DOWN and sectors down
GREEN = "#8FD19E"  # light green: only "My read" UP and sectors up

def us_sync(eng, qs=None, read=None):
    """US price in sync / out of sync: ES (30 min) vs the 13 sectors + news (Forex Factory data + headline mood)."""
    import econ_calendar
    qs = qs or eng.prices.get()
    drv = {n: pct(qs[s]) for n, s in SECTORS.items() if s in qs}
    news, txt = econ_calendar.news_push(sys.modules[__name__], "us", eng.st.get("tone"))
    return econ_calendar.sync_state(sys.modules[__name__], "ES=F", "ES", drv, news, txt, read)

def color(p):
    return GREEN if p > 0 else RED      # top tiles: light green up, light red down (same as My read / sectors)

def dark_titlebar(win):
    """Dark title bar on Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        for attr, val in ((20, 1), (19, 1), (35, 0x161616), (36, 0xDADADA)):
            v = ctypes.c_int(val)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        win.withdraw(); win.deiconify()
    except Exception:
        pass

def run_window(cfg):
    import tkinter as tk, webbrowser
    q = queue.Queue()
    eng = Engine(cfg, q)
    threading.Thread(target=eng.run_forever, daemon=True).start()
    oil_eng = None
    try:
        import oil_intel
        oil_eng = oil_intel.OilEngine(sys.modules[__name__], cfg)
        threading.Thread(target=oil_eng.run_forever, daemon=True).start()
    except Exception as e:
        print("Oil panel not available:", e)
    metals_eng = None
    try:
        import metals_intel
        metals_eng = metals_intel.MetalsEngine(sys.modules[__name__], cfg)
        threading.Thread(target=metals_eng.run_forever, daemon=True).start()
    except Exception as e:
        print("Metals panel not available:", e)
    phone_url = ""
    if cfg["settings"].get("phone", "yes").lower().startswith("y"):
        try:
            import phone_server
            phone_url = phone_server.start(sys.modules[__name__], eng, oil_eng,
                                           int(cfg["settings"].get("phone_port", "8765")), metals_eng)
        except Exception as e:
            print("iPhone page not available:", e)
    try:
        import phone_server
        threading.Thread(target=phone_server.publish_forever,
                         args=(sys.modules[__name__], cfg, eng, oil_eng, metals_eng), daemon=True).start()
    except Exception as e:
        print("[live] not started:", e)

    root = tk.Tk()
    root.title("US Market Intel")
    root.geometry("470x1000")
    root.configure(bg=BG)
    dark_titlebar(root)
    root.attributes("-topmost", cfg["settings"].get("always_on_top", "yes").lower().startswith("y"))
    F = "Segoe UI"

    top = tk.Frame(root, bg=BG)
    top.pack(fill="x", padx=14, pady=(10, 2))
    tiles = {}
    for name in INDEXES:
        f = tk.Frame(top, bg=BG, highlightbackground=LINE, highlightthickness=1)
        f.pack(side="left", expand=True, fill="x", padx=3)
        tk.Label(f, text=name, bg=BG, fg=GREY, font=(F, 8)).pack(pady=(3, 0))
        tiles[name] = tk.Label(f, text="--", bg=BG, fg=BLACK, font=(F, 11, "bold"))
        tiles[name].pack(pady=(0, 3))
    macro_lbl = tk.Label(root, text="", bg=BG, fg=GREY, font=(F, 8), anchor="w")
    macro_lbl.pack(fill="x", padx=17)
    import econ_calendar
    top_lines = econ_calendar.make_top_lines(tk, root, F, top, BG)
    econ_box = tk.Frame(root, bg="#221D10", highlightbackground=GOLD, highlightthickness=1)
    econ_box.pack(fill="x", padx=14, pady=(6, 0))
    econ_head = econ_calendar.make_head(tk, econ_box, F, GOLD)
    econ_head.pack(fill="x", padx=8, pady=(3, 0))
    econ_body = tk.Label(econ_box, text="", bg="#221D10", fg="#AAAAAA", font=(F, 8), anchor="w",
                         justify="left", wraplength=430)
    econ_body.pack(fill="x", padx=8, pady=(0, 4))

    drivers_row = tk.Label(root, text="Top market drivers today", bg=BG, fg=GOLD, font=(F, 10, "bold"), anchor="w")
    drivers_row.pack(fill="x", padx=17, pady=(8, 2))
    panels = {}   # side panels: OIL, METALS (each its own window, side by side)

    GAP = 2   # visible gap between windows (pixels)

    def screen_edges(w_=None):
        """Left and right edge of the monitor the given window is on."""
        try:
            import ctypes
            from ctypes import wintypes
            class MI(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
            hwnd = ctypes.windll.user32.GetParent((w_ or root).winfo_id())
            mon = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)
            mi = MI()
            mi.cbSize = ctypes.sizeof(MI)
            ctypes.windll.user32.GetMonitorInfoW(mon, ctypes.byref(mi))
            return mi.rcWork.left, mi.rcWork.right
        except Exception:
            return 0, root.winfo_screenwidth()

    def open_windows(exclude=None):
        """Windows that are on screen now (US + open side panels), minus 'exclude'."""
        ws = [root] if us_shown["v"] and exclude != "US" else []
        ws += [panels[n]["win"] for n in panels if n != exclude and is_open(n)]
        return ws

    def next_to_others(exclude):
        """Geometry right next to the open windows (tiny gap): right side if room, else left side."""
        root.update_idletasks()
        w, h = root.winfo_width(), root.winfo_height()
        ws = open_windows(exclude)
        if not ws:
            return f"{w}x{h}+{root.winfo_x()}+{root.winfo_y()}"
        bd = max(0, ws[0].winfo_rootx() - ws[0].winfo_x())       # frame width (title bar sides)
        rightmost = max(ws, key=lambda v: v.winfo_rootx() + v.winfo_width())
        leftmost = min(ws, key=lambda v: v.winfo_rootx())
        left, right = screen_edges(rightmost)
        cx = rightmost.winfo_rootx() + rightmost.winfo_width() + 2 + GAP   # client x of new window
        y = rightmost.winfo_y()
        if cx + w > right:
            cx = leftmost.winfo_rootx() - 2 - GAP - w
            y = leftmost.winfo_y()
            if cx < left:
                cx = left + bd
        return f"{w}x{h}+{cx - bd}+{y}"

    def slot_place(k, name=None):
        """Place a side panel once, next to whatever is open."""
        memo = {}
        def place():
            if "g" not in memo:
                memo["g"] = next_to_others(name)
            return memo["g"]
        return place

    def is_open(name):
        p = panels[name]
        return p["win"] is not None and p["win"].winfo_exists()

    us_shown = {"v": True}

    def maybe_quit():
        """Exit only when every window (US, Oil, Metals) is closed."""
        try:
            if not us_shown["v"] and not any(is_open(n) for n in panels):
                root.destroy()
        except Exception:
            pass

    def close_us():                       # closing US keeps Oil / Metals open
        us_shown["v"] = False
        root.withdraw()
        maybe_quit()

    def show_us():                        # "US" button inside Oil / Metals
        if not us_shown["v"]:
            g = next_to_others("US")
            us_shown["v"] = True
            root.geometry(g)
        root.deiconify()
        root.lift()

    root.protocol("WM_DELETE_WINDOW", close_us)

    def open_panel(name):
        p = panels[name]
        if p["eng"] is None:
            return
        if is_open(name):
            p["win"].deiconify()
            p["win"].lift()
            return
        used = {panels[o]["slot"] for o in panels if o != name and is_open(o)}
        p["slot"] = next(k for k in range(1, 5) if k not in used)
        others = [(o, lambda o=o: root.after(10, lambda: open_panel(o)))
                  for o in panels if o != name and panels[o]["eng"] is not None]
        p["win"] = p["open"](tk, root, p["eng"], (GOLD, BLACK, GREY, LINE, BG, DOWN), dark_titlebar, webbrowser,
                             others, slot_place(p["slot"], name), show_us=show_us)
        def reset(e, name=name):
            if e.widget is panels[name]["win"]:
                try:
                    panels[name]["btn"].configure(text=f"{name}  \u25b8")
                    root.after(50, maybe_quit)
                except Exception:
                    pass
        p["win"].bind("<Destroy>", reset)
        p["btn"].configure(text=f"{name}  \u25c2")

    def toggle_panel(name):
        p = panels[name]
        if p["eng"] is None:
            return
        open_panel(name)              # always opens / brings to front; close with the window's X

    def add_panel(name, panel_eng, opener, x):
        btn = tk.Button(root, text=f"{name}  \u25b8", command=lambda: toggle_panel(name), bg="#221D10", fg=GOLD,
                        activebackground=GOLD, activeforeground="#161616", relief="flat", bd=0,
                        font=(F, 9, "bold"), padx=10, pady=2, cursor="hand2",
                        highlightbackground=GOLD, highlightthickness=1)
        btn.place(in_=drivers_row, relx=1.0, x=x, rely=0.5, anchor="e")
        panels[name] = {"eng": panel_eng, "win": None, "btn": btn, "open": opener, "slot": 0}

    add_panel("METALS", metals_eng, metals_intel.open_metals_window if metals_eng else None, 0)
    add_panel("OIL", oil_eng, oil_intel.open_oil_window if oil_eng else None, -96)
    pin = tk.Text(root, bg="#221D10", fg=BLACK, font=(F, 9), wrap="word", relief="flat", height=6,
                  padx=6, pady=4, highlightbackground=GOLD, highlightthickness=1)
    pin.pack(fill="x", padx=14)
    pin.tag_configure("t", font=(F, 9, "bold"))
    pin.tag_configure("s", foreground="#9A9A9A", font=(F, 8))
    pin.configure(state="disabled")
    pin_state = {"sig": None}

    op = tk.Frame(root, bg=BG)
    op.pack(fill="x", padx=14, pady=(6, 0))
    def box(title):
        b = tk.Frame(op, bg=BG, highlightbackground=LINE, highlightthickness=1)
        b.pack(fill="x", pady=(0, 5))
        head = tk.Label(b, text=title, bg=BG, fg=BLACK, font=(F, 9, "bold"), anchor="w")
        head.pack(fill="x", padx=8, pady=(3, 0))
        body = tk.Label(b, text="", bg=BG, fg="#AAAAAA", font=(F, 8), anchor="w", justify="left", wraplength=420)
        body.pack(fill="x", padx=8, pady=(0, 4))
        return head, body
    read_head, read_why = box("My read")
    read_head, read_tm = econ_calendar.read_row(tk, F, read_head, read_why)
    _, ment_lbl = box("Mentor's desk note (if this, then that)")
    sync_w = econ_calendar.sync_box(tk, root, F, BG, LINE)     # price in sync / out of sync (his order 21 Nov)

    tk.Label(root, text="Sectors vs yesterday's close", bg=BG, fg=GREY, font=(F, 9), anchor="w").pack(fill="x", padx=17, pady=(10, 2))
    board = tk.Frame(root, bg=BG)
    board.pack(fill="x", padx=17)
    rows = []
    for _ in SECTORS:
        r = tk.Frame(board, bg=BG)
        r.pack(fill="x")
        a = tk.Label(r, text="", bg=BG, fg=BLACK, font=(F, 9), anchor="w", width=24, pady=0)
        a.pack(side="left")
        c = tk.Canvas(r, width=150, height=8, bg=BG, highlightthickness=0)
        c.pack(side="left", padx=4)
        b = tk.Label(r, text="", bg=BG, fg=BLACK, font=(F, 9, "bold"), anchor="e", width=7, pady=0)
        b.pack(side="right")
        rows.append((a, c, b))

    tk.Label(root, text=f"Big-name earnings (next {EARN_WEEKS} weeks)", bg=BG, fg=GREY, font=(F, 9), anchor="w").pack(fill="x", padx=17, pady=(12, 2))
    earn_lbl = tk.Label(root, text="loading...", bg=BG, fg=BLACK, font=(F, 9), anchor="w", justify="left")
    earn_lbl.pack(fill="x", padx=17)

    tk.Label(root, text="Alerts (newest on top)", bg=BG, fg=GREY, font=(F, 9), anchor="w").pack(fill="x", padx=17, pady=(12, 2))
    feed = tk.Text(root, bg=BG, fg=BLACK, font=(F, 9), wrap="word", relief="flat", padx=4,
                   highlightbackground=LINE, highlightthickness=1)
    feed.pack(fill="both", expand=True, padx=14)
    feed.tag_configure("kind", font=(F, 8, "bold"), foreground=GREY)
    feed.tag_configure("title", font=(F, 10, "bold"))
    feed.tag_configure("line", foreground="#AAAAAA")
    feed.tag_configure("link", foreground=GREY, underline=True)
    feed.configure(state="disabled")

    status = tk.Label(root, text="", bg=BG, fg=GREY, font=(F, 8), anchor="w")
    status.pack(fill="x", padx=17, pady=(4, 8))
    links = {}

    def add_alert(a):
        feed.configure(state="normal")
        feed.insert("1.0", "\n")
        if a["link"]:
            tag = f"l{len(links)}"
            links[tag] = a["link"]
            feed.insert("1.0", "open article\n", ("link", tag))
            feed.tag_bind(tag, "<Button-1>", lambda e, u=a["link"]: webbrowser.open(u))
        for ln in reversed(a["lines"]):
            feed.insert("1.0", ln + "\n", "line")
        feed.insert("1.0", a["title"] + "\n", "title")
        feed.insert("1.0", f"{a['time']} NY  ·  {a['kind']}\n", "kind")
        feed.configure(state="disabled")

    def draw_pins():
        items = econ_calendar.drop_shown(eng.core, eng.top_today(), eng.st, "us")
        sig = json.dumps(items)
        if sig == pin_state["sig"]:
            return
        pin_state["sig"] = sig
        pin.configure(state="normal", height=max(1, sum(1 + len(t["title"]) // 55 for t in items)))
        pin.delete("1.0", "end")
        if not items:
            pin.insert("end", "Nothing big yet today.", "s")
        for t in items:                                      # no ticker line under each story (tiles show it)
            pin.insert("end", f"{t['time']} NY  {t['title']}\n", "t")
        pin.configure(state="disabled")

    def tick():
        while not q.empty():
            add_alert(q.get())
        draw_pins()
        if int(time.time()) % 5 == 0:
            for e in (oil_eng, metals_eng):
                try:
                    e and e.my_read()
                except Exception:
                    pass
        qs = eng.prices.get()
        for name, sym in INDEXES.items():
            if sym in qs:
                p = pct(qs[sym])
                tiles[name].configure(text=f"{'▲' if p > 0 else '▼'} {p:+.2f}%", fg=color(p))
        r = None
        try:
            import us_opinion
            r = us_opinion.my_read(eng)
            head_txt, tm_txt = econ_calendar.hi_title(r)
            read_tm.configure(text=tm_txt)
            read_head.configure(text=head_txt, font=(F, 11 if r.get("conf") in ("high", "low") else 9, "bold"),
                                fg=(GREEN if r["bias"] == "UP" else RED if r["bias"] == "DOWN" else BLACK) if r.get("conf") in ("high", "low") else BLACK)
            read_why.configure(text=(r["lead"] + "\n" if r["lead"] else "") + "\n".join("• " + w for w in r["why"]))
            ment_lbl.configure(text="\n".join("• " + m for m in us_opinion.mentor(eng)))
        except Exception as e:
            read_why.configure(text=f"read unavailable: {e.__class__.__name__}")
        macro_lbl.configure(text="   ".join(f"{n} {pct(qs[s]):+.1f}%" for n, s in MACRO_PRICES.items() if s in qs))
        try:
            econ_calendar.paint(econ_head, econ_body, econ_calendar.get(eng.core).banner("us"))
        except Exception:
            pass
        try:
            top_lines(eng.core, "us", eng.st, qs, True)
        except Exception:
            pass
        try:
            sy = us_sync(eng, qs, r)
            econ_calendar.paint_sync(sync_w, sy)
            if econ_calendar.sync_mentor(sy) and econ_calendar.sync_mentor(sy) not in ment_lbl.cget("text"):          # mentor note and sync box tell one story
                ment_lbl.configure(text=ment_lbl.cget("text") + "\n• " + econ_calendar.sync_mentor(sy))
        except Exception:
            pass
        rank = sector_ranking(qs)
        biggest = max([abs(p) for _, p in rank] + [1.0])
        for (a, c, b), (name, p) in zip(rows, rank):
            a.configure(text=name)
            b.configure(text=f"{p:+.1f}%", fg=GREEN if p > 0 else RED)
            c.delete("all")
            c.create_line(75, 0, 75, 8, fill=LINE)
            w = int(abs(p) / biggest * 74)
            c.create_rectangle(75, 2, 75 + w, 6, fill=GREEN, width=0) if p > 0 else c.create_rectangle(75 - w, 2, 75, 6, fill=RED, width=0)
        ls, msg = eng.earnings.lines("us")
        earn_lbl.configure(text="\n".join(ls) or msg)
        status.configure(text=eng.status
                         + (f"\niPhone: {phone_url}" if phone_url else ""))
        root.after(1000, tick)

    def sync_loop():
        """Every 5 min: pull newer files from GitHub (same as the iPhone) and restart if any changed."""
        def work():
            try:
                import auto_sync
                if auto_sync.check():
                    root.after(0, restart_self)
            except Exception as e:
                print("[sync] check failed:", e.__class__.__name__)
        threading.Thread(target=work, daemon=True).start()
        root.after(300000, sync_loop)

    tick()
    root.after(60000, sync_loop)
    try:
        econ_calendar.add_speakers(tk, root, BG)               # tiny read-aloud icon next to every box
    except Exception:
        pass
    root.mainloop()


def restart_self():
    import os, subprocess
    subprocess.Popen([sys.executable, str(HERE / "intel_bot.py"), "--after-update"], cwd=str(HERE))
    os._exit(0)

# ================= setup / test =================
def load_config():
    cfg = configparser.ConfigParser()
    if not cfg.read(CONFIG_FILE, encoding="utf-8"):
        sys.exit("config.ini not found next to intel_bot.py")
    for sec in ("telegram", "ai", "sec", "settings"):
        if sec not in cfg:
            cfg[sec] = {}
    syms = [x.strip().upper() for x in cfg["settings"].get("big_names", "").split(",") if x.strip()]
    if syms:
        known = {v: k for k, v in TOP10.items()}
        TOP10.clear()
        TOP10.update({known.get(s, s): s for s in syms})
        RX["company"] = _rx(COMPANY_WORDS + [s.lower() for s in syms] + [n.lower() for n in TOP10])
    return cfg

def run_test(cfg):
    eng = Engine(cfg)
    print("Checking sources...\n")
    ok = 0
    for f in eng.feeds():
        try:
            n = len(eng.fetch(f))
            ok += 1
            print(f"  OK    {f[0]:<16} {n} items")
        except Exception as e:
            print(f"  FAIL  {f[0]:<16} {e.__class__.__name__}")
    qs = eng.prices.refresh(force=True)
    print(f"\nSources working: {ok}/{len(eng.feeds())}")
    print(f"Prices: {index_line(qs)}  ({len(qs)} symbols loaded)")
    items = eng.earnings.refresh(force=True)
    print(f"Earnings calendar: {eng.earnings.status}")
    for e in items:
        print("   ", earnings_line(e))
    try:
        import oil_intel
        oe = oil_intel.OilEngine(sys.modules[__name__], cfg)
        print("\nOil sources:")
        for f in oil_intel.OIL_FEEDS:
            try:
                print(f"  OK    {f[0]:<16} {len(parse_feed(http_get(f[1]), f[0]))} items")
            except Exception as e:
                print(f"  FAIL  {f[0]:<16} {e.__class__.__name__}")
        oe.refresh_prices()
        print("Oil prices:", oe.oil_line(), f"({len(oe.prices())} symbols)")
        for k, v in oe.plumbing():
            print(f"   {k}: {v}")
    except Exception as e:
        print("Oil panel check failed:", e)
    try:
        import metals_intel
        me = metals_intel.MetalsEngine(sys.modules[__name__], cfg)
        print("\nMetals sources:")
        for f in metals_intel.METAL_FEEDS:
            try:
                print(f"  OK    {f[0]:<16} {len(parse_feed(http_get(f[1]), f[0]))} items")
            except Exception as e:
                print(f"  FAIL  {f[0]:<16} {e.__class__.__name__}")
        me.refresh_prices()
        print("Metals prices:", me.metal_line(), f"({len(me.prices())} symbols)")
        for k, v in me.plumbing():
            print(f"   {k}: {v}")
    except Exception as e:
        print("Metals panel check failed:", e)
    toast("US Market Intel test", f"Sources {ok}/{len(eng.feeds())} · {index_line(qs)}")
    print("\nA test pop-up should appear bottom-right of your screen.")
    if cfg["telegram"].get("bot_token", "").strip():
        print("Telegram:", "sent" if tg_send(cfg, "US Market Intel test message") else "failed")

def telegram_setup(cfg):
    """TELEGRAM SETUP.bat: finds your chat id by itself, saves it in config.ini, sends a test message.
    The bot token is never printed and stays only in config.ini on this PC (never on GitHub)."""
    token = cfg["telegram"].get("bot_token", "").strip()
    if not token:
        print("No bot token yet. Open config.ini, find [telegram], paste your token after 'bot_token = ', save, run again.")
        return
    try:
        me = json.loads(http_get(f"https://api.telegram.org/bot{token}/getMe"))["result"]
        upd = json.loads(http_get(f"https://api.telegram.org/bot{token}/getUpdates"))["result"]
    except Exception as e:
        print("Telegram did not accept the token:", e.__class__.__name__, "- copy it again from BotFather.")
        return
    chats = [u["message"]["chat"] for u in upd if u.get("message", {}).get("chat", {}).get("type") == "private"]
    if not chats:
        print(f"Token OK (bot @{me.get('username')}). Now open Telegram, find @{me.get('username')}, press START "
              "(or send 'hi'), then run this again.")
        return
    chat = str(chats[-1]["id"])
    lines, sec, done = CONFIG_FILE.read_text(encoding="utf-8").splitlines(), "", False
    for i, l in enumerate(lines):
        s = l.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1].strip().lower()
        elif sec == "telegram" and s.split("=")[0].strip() == "chat_id":
            lines[i], done = f"chat_id = {chat}", True
    if not done:
        print("Could not find 'chat_id =' under [telegram] in config.ini")
        return
    CONFIG_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    cfg["telegram"]["chat_id"] = chat
    ok = tg_send(cfg, "Market Intel is connected.\nYou will get: TOP stories (NQ / ES / YM) and when My read turns "
                      "HIGH or LOW (US, oil, metals). Nothing else.")
    print(f"Chat found ({chats[-1].get('first_name', '')}), saved in config.ini.",
          "Test message SENT - check your phone." if ok else "Test message FAILED.")

if __name__ == "__main__":
    if sys.stdout is None:                     # started without a console window (pythonw)
        sys.stdout = sys.stderr = open(HERE / "log.txt", "a", encoding="utf-8", buffering=1)
    if "--after-update" in sys.argv:
        time.sleep(4)                          # let the old windows close first
    else:
        try:
            import auto_sync
            if auto_sync.check():              # newer files on GitHub - start again with them
                restart_self()
        except Exception as e:
            print("[sync] check failed:", e.__class__.__name__)
    config = load_config()
    if "--telegram-setup" in sys.argv:
        telegram_setup(config)
    elif "--test" in sys.argv:
        run_test(config)
    else:
        run_window(config)
