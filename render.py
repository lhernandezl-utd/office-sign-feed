"""Frames for an e-ink desk sign (800x480, black and white), rebuilt every 30 minutes by a scheduled job.

    live0  the weather for the UT Dallas campus (National Weather Service forecast)
    live1  one AI headline in the lab's own words (official lab news feeds), filtered
    live2  one story from UT Dallas News (news.utdallas.edu), in the university's own words
    live3  upcoming AI-related events at UT Dallas (calendar.utdallas.edu); left out when there are none

Writes site/live<N>.bin (1 bit per pixel, black = bit set, rows of 100 bytes), site/live<N>.png and
site/status.json. A frame that cannot be made is left out, and the sign keeps showing its last good copy for
up to six hours. Nothing here is written by AI.

Filters for the headline: sensitive topics, roundups and filler, anything that looks like page code, stories
without the lab's own summary, and a list of names that must never appear, read from the BLOCKED_PATTERN
environment variable (a repository secret). Without that variable no headline is published.

    python render.py <fonts dir> <out dir>
"""
import gzip, html, json, math, os, pathlib, re, ssl, sys, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo
from PIL import Image, ImageDraw, ImageFont

try:   # Mozilla's certificate list, so a site's newer root is trusted wherever this runs
    import certifi
    TLS = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    TLS = None

FONTS, OUT = map(pathlib.Path, sys.argv[1:3])
W, H, M, BAND = 800, 480, 40, 72
TZ = ZoneInfo("America/Chicago")
POINT = (32.9858, -96.7501)                        # UT Dallas campus
UA = "office-eink-sign/0.1"                        # generic on purpose

# ---------- news sources and filters ----------
def has(cats, *names):
    return any(n.lower() == c.lower() for c in cats for n in names)


SOURCES = [   # label, feed, which posts to keep
    ("OpenAI", "https://openai.com/news/rss.xml", lambda c: has(c, "Product", "Research", "Publication")),
    ("Google", "https://blog.google/technology/ai/rss/", lambda c: True),
    ("Google DeepMind", "https://deepmind.google/blog/rss.xml", lambda c: True),
    ("Microsoft", "https://blogs.microsoft.com/feed/", lambda c: has(c, "AI")),
    ("NVIDIA", "https://blogs.nvidia.com/feed/",
     lambda c: has(c, "AI", "Agentic AI", "Artificial Intelligence") and not has(c, "Gaming", "Cloud Gaming", "GeForce NOW")),
    ("Meta", "https://about.fb.com/news/feed/", lambda c: has(c, "AI")),
]
SENSITIVE = re.compile(
    r"\b(child|children|minors?|teens?|teenagers?|exploitation|abuse|sexual|suicide|self-harm|lawsuits?|court|"
    r"died|deaths?|killed|shooting|wars?|militar\w*|weapons?|elections?|politic\w*|leadership update|appoint\w*|"
    r"brand ambassador|layoffs?|earnings|stock)\b", re.I)
FILLER = re.compile(
    r"\b(news we announced|roundup|round-up|week in review|recap|year in review|highlights|gift guide|resolutions?)\b|"
    r"\b(usage policy|privacy policy|terms of (service|use)|our commitment)\b|^\d+\s+(ways|tips|things|of our)\b|"
    r"\btips and prompts\b|^(why|debunking)\b|\bmyths?\b|^(into the omniverse|think smart|in the nvidia studio)\b|"
    r"\bembedding|\binnovations?\b", re.I)
LOOKS_LIKE_CODE = re.compile(r"[<>{}]|class=|href=|&[a-z]+;", re.I)
BOILERPLATE = re.compile(r"^(?:openai|google(?: deepmind)?|deepmind|microsoft|nvidia|meta)\b[^.]{0,40}\bis (?:an?|the)\b", re.I)
META_DESC = re.compile(r'<meta[^>]+(?:name|property)="(?:og:)?description"[^>]+content="([^"]*)"', re.I)
MAX_TITLE, MAX_SUMMARY = 110, 260
UTD_NEWS = "https://news.utdallas.edu/feed/"
UTD_CALENDAR = "https://calendar.utdallas.edu/api/2/events?days=30&pp=100&page={page}"
# campus news: only what a desk sign should not show (the AI-news filter would drop ordinary campus stories)
CAMPUS_SENSITIVE = re.compile(r"\b(in memoriam|died|deaths?|killed|shooting|suicide|abuse|sexual|lawsuits?|arrest\w*)\b", re.I)
AI_EVENT = re.compile(r"(?<![A-Za-z])AI(?![A-Za-z])|(?i:artificial intelligence|machine learning|generative|data science|"
                      r"chatgpt|copilot|large language model|prompt engineering)")
_blocked = os.environ.get("BLOCKED_PATTERN", "").strip()
BLOCKED = re.compile(_blocked, re.I) if _blocked else None


def fetch(url, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=25, context=TLS) as r:
        data = r.read()
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def tidy(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = re.sub(r"\s+[\u2013\u2014]\s+", ", ", s).replace("\u2013", "-").replace("\u2014", ", ")
    return re.sub(r"\s+", " ", s).strip()


def bad(text):
    return bool(SENSITIVE.search(text) or FILLER.search(text) or LOOKS_LIKE_CODE.search(text) or BLOCKED.search(text))


def summary_of(raw, title):
    s = re.sub(r"\s*The post .{0,300}? appeared first on .{0,120}$", "", tidy(raw), flags=re.S)
    s = re.sub(r"\s*\b(Read more|Continue reading|Learn more|Read the full story)\b.*$", "", s, flags=re.I | re.S)
    s = re.sub(r"\[\s*(\u2026|\.\.\.)\s*\]|\u2026", "...", s).strip()
    s = re.sub(r"^(editor'?s note|ed\. note|note)\s*:\s*[^.]*\.\s*", "", s, flags=re.I)   # framing, not the story
    if title and s.lower().startswith(title.lower()):
        s = s[len(title):].lstrip(" .:-")
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", s):
        if len(out) + len(sent) + 1 > MAX_SUMMARY:
            break
        out = (out + " " + sent).strip()
    return out if len(out) >= 30 and not BOILERPLATE.match(out) else ""


def headlines(now):
    found, report = [], []
    for lab, url, keep in SOURCES:
        try:
            root = ET.fromstring(fetch(url))
        except Exception as e:
            report.append(f"{lab}: failed ({type(e).__name__})")
            continue
        n = 0
        for it in root.iter("item"):
            cats = [c.text.strip() for c in it.findall("category") if c.text]
            if not keep(cats):
                continue
            try:
                when = parsedate_to_datetime(it.findtext("pubDate") or "")
            except (TypeError, ValueError):
                continue
            when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
            title = tidy(it.findtext("title")).rstrip(".")
            raw = it.findtext("description") or ""
            if len(title) < 12 or len(title) > MAX_TITLE or now - when > timedelta(days=21) or bad(title) or BLOCKED.search(tidy(raw)):
                continue
            found.append({"lab": lab, "when": when, "title": title, "raw": raw, "url": (it.findtext("link") or "").strip()})
            n += 1
        report.append(f"{lab}: {n}")
    by_lab, seen = {}, set()
    for f in sorted(found, key=lambda f: f["when"], reverse=True):
        if f["title"].lower() not in seen:
            seen.add(f["title"].lower())
            by_lab.setdefault(f["lab"], []).append(f)
    lanes = sorted((v[:2] for v in by_lab.values()), key=lambda v: v[0]["when"], reverse=True)
    pool = [lane[i] for i in range(2) for lane in lanes if i < len(lane)][:8]
    good = []
    for f in pool:
        raw = f["raw"]
        if not tidy(raw) and f["url"]:
            try:
                m = META_DESC.search(fetch(f["url"]).decode("utf-8", "replace"))
                raw = html.unescape(m.group(1)) if m else ""
            except Exception:
                raw = ""
        sm = summary_of(raw, f["title"])
        if sm and not bad(sm):
            good.append(dict(f, summary=sm))
    return good, report


# ---------- drawing ----------
def font(w, s):
    return ImageFont.truetype(str(FONTS / f"Barlow-{w}.ttf"), s)


def wrap(text, f, width):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if f.getlength(t) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return [l for l in lines + [cur] if l]


def fit_lines(text, weight, size, width, max_lines, min_size):
    while True:
        f = font(weight, size)
        lines = wrap(text, f, width)
        if len(lines) <= max_lines or size <= min_size:
            break
        size -= 2
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while f.getlength(lines[-1] + "...") > width and " " in lines[-1]:
            lines[-1] = lines[-1].rsplit(" ", 1)[0]
        lines[-1] = lines[-1].rstrip(",;:") + "..."
    return f, lines


def spaced(d, xy, text, f, fill, track):
    x, y = xy
    for ch in text:
        d.text((x, y), ch, font=f, fill=fill)
        x += f.getlength(ch) + track


def band(d, left, right):
    d.rectangle([0, 0, W, BAND], fill=0)
    spaced(d, (M, 20), left, font("SemiBold", 28), 255, 3)
    f = font("Medium", 22)
    d.text((W - M - f.getlength(right), 26), right, font=f, fill=255)


def sun(d, cx, cy, r, w):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=w)
    for k in range(8):
        a = k * math.pi / 4
        d.line([(cx + math.cos(a) * (r + r * .3), cy + math.sin(a) * (r + r * .3)),
                (cx + math.cos(a) * (r + r * .75), cy + math.sin(a) * (r + r * .75))], fill=0, width=w)


def moon(d, cx, cy, r):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=0)
    d.ellipse([cx - r + r * .55, cy - r - r * .3, cx + r + r * .55, cy + r - r * .3], fill=255)


def cloud(d, cx, cy, s):
    parts = [(-26, 6, 22), (0, -8, 28), (26, 6, 22)]
    o = max(3, 5 * s)
    for dx, dy, r in parts:
        d.ellipse([cx + (dx - r) * s - o, cy + (dy - r) * s - o, cx + (dx + r) * s + o, cy + (dy + r) * s + o], fill=0)
    d.rectangle([cx - 48 * s - o, cy + 6 * s, cx + 48 * s + o, cy + 28 * s + o], fill=0)
    for dx, dy, r in parts:
        d.ellipse([cx + (dx - r) * s, cy + (dy - r) * s, cx + (dx + r) * s, cy + (dy + r) * s], fill=255)
    d.rectangle([cx - 48 * s, cy + 6 * s, cx + 48 * s, cy + 28 * s], fill=255)


def icon(d, cx, cy, sky, day, s):
    k = sky.lower()
    if "thunder" in k or "storm" in k:
        cloud(d, cx, cy - 12 * s, s)
        d.polygon([(cx - 4 * s, cy + 22 * s), (cx + 14 * s, cy + 22 * s), (cx + 2 * s, cy + 40 * s), (cx + 16 * s, cy + 40 * s),
                   (cx - 10 * s, cy + 66 * s), (cx - 2 * s, cy + 46 * s), (cx - 14 * s, cy + 46 * s)], fill=0)
    elif any(w in k for w in ("rain", "shower", "drizzle")):
        cloud(d, cx, cy - 12 * s, s)
        for dx in (-24, 0, 24):
            d.line([(cx + dx * s, cy + 30 * s), (cx + (dx - 8) * s, cy + 52 * s)], fill=0, width=max(3, int(5 * s)))
    elif any(w in k for w in ("snow", "sleet", "ice", "flurr")):
        cloud(d, cx, cy - 12 * s, s)
        for dx in (-24, 0, 24):
            d.ellipse([cx + dx * s - 5 * s, cy + 38 * s - 5 * s, cx + dx * s + 5 * s, cy + 38 * s + 5 * s], fill=0)
    elif "partly" in k or "mostly sunny" in k or "mostly clear" in k:
        (sun(d, cx - 18 * s, cy - 18 * s, 22 * s, max(3, int(6 * s))) if day else moon(d, cx - 18 * s, cy - 18 * s, 26 * s))
        cloud(d, cx + 12 * s, cy + 10 * s, 0.8 * s)
    elif any(w in k for w in ("cloud", "overcast", "fog", "haze")):
        cloud(d, cx, cy, s)
    else:
        sun(d, cx, cy, 32 * s, max(3, int(6 * s))) if day else moon(d, cx, cy, 34 * s)


def get_json(url):
    return json.loads(fetch(url, "application/geo+json"))


def stamp(now):
    return now.strftime("%-I:%M %p").lower().replace("am", "a.m.").replace("pm", "p.m.")


def weather_frame(now):
    pts = get_json(f"https://api.weather.gov/points/{POINT[0]},{POINT[1]}")["properties"]
    periods = get_json(pts["forecast"])["properties"]["periods"]
    temp, sky, label, day = None, None, None, periods[0]["isDaytime"]
    try:
        st = get_json(pts["observationStations"])["features"][0]["properties"]["stationIdentifier"]
        ob = get_json(f"https://api.weather.gov/stations/{st}/observations/latest")["properties"]
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(ob["timestamp"])).total_seconds()
        if ob["temperature"]["value"] is not None and age < 7200 and ob.get("textDescription"):
            temp, sky, label = round(ob["temperature"]["value"] * 9 / 5 + 32), ob["textDescription"], "Right now"
    except Exception:
        pass
    if temp is None:
        p0 = periods[0]
        temp, sky, label = p0["temperature"], p0["shortForecast"], p0["name"]
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    band(d, "WEATHER", "Richardson, UT Dallas")
    icon(d, 150, 200, sky, day, 1.9)
    d.text((300, 92), label, font=font("Medium", 28), fill=0)
    d.text((294, 118), f"{temp}°", font=font("Bold", 132), fill=0)
    fs, sl = fit_lines(sky, "SemiBold", 38, W - M - 300, 1, 26)
    d.text((300, 262), sl[0], font=fs, fill=0)
    d.rectangle([M, 324, W - M, 326], fill=0)
    col = (W - 2 * M) // 3
    for i, p in enumerate(periods[1:4]):
        x = M + i * col
        icon(d, x + 30, 380, p["shortForecast"], p["isDaytime"], 0.55)
        d.text((x + 72, 344), p["name"], font=font("SemiBold", 22), fill=0)
        d.text((x + 72, 372), f"{p['temperature']}°", font=font("Bold", 30), fill=0)
        fn, nl = fit_lines(p["shortForecast"], "Medium", 18, col - 82, 1, 14)
        d.text((x + 72, 408), nl[0], font=fn, fill=0)
    alert = None
    try:   # active warnings and advisories for this point
        feats = get_json(f"https://api.weather.gov/alerts/active?point={POINT[0]},{POINT[1]}")["features"]
        if feats:
            a = feats[0]["properties"]
            end = a.get("ends") or a.get("expires")
            alert = a["event"] + (f" until {stamp(datetime.fromisoformat(end).astimezone(TZ))}" if end else "")
    except Exception:
        pass
    if alert:
        d.rectangle([0, 434, W, H], fill=0)
        fa, al = fit_lines("ALERT: " + alert, "SemiBold", 26, W - 2 * M, 1, 18)
        d.text((M, 442), al[0], font=fa, fill=255)
    else:
        d.text((M, 446), f"National Weather Service  ·  updated {stamp(now)}", font=font("Medium", 18), fill=0)
    return img, f"weather: {label} {temp}° {sky}" + (f"; ALERT {alert}" if alert else "")


def news_frame(now):
    if BLOCKED is None:
        return None, "news: BLOCKED_PATTERN missing, no headline published (fails closed)"
    good, report = headlines(datetime.now(timezone.utc))
    if not good:
        return None, "news: nothing passed the filters (" + "; ".join(report) + ")"
    f = good[now.hour % min(len(good), 5)]          # a different one of the newest five each hour
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    band(d, "AI NEWS", f"{f['lab']}  ·  {f['when'].astimezone(TZ):%b %-d}")
    ft, tl = fit_lines(f["title"], "Bold", 46, W - 2 * M, 3, 34)
    y = 100
    for line in tl:
        d.text((M, y), line, font=ft, fill=0)
        y += int(ft.size * 1.15)
    y += 14
    fs, sl = fit_lines(f["summary"], "Medium", 28, W - 2 * M, max(2, 6 - len(tl)), 22)
    for line in sl:
        d.text((M, y), line, font=fs, fill=0)
        y += int(fs.size * 1.3)
    d.rectangle([M, 434, W - M, 435], fill=0)
    d.text((M, 446), f"From {f['lab']}'s own news page", font=font("Medium", 18), fill=0)
    return img, f"news: {f['lab']} | {f['title']} ({'; '.join(report)})"


def utd_news_frame(now):
    if BLOCKED is None:
        return None, "UT Dallas news: BLOCKED_PATTERN missing, nothing published (fails closed)"
    stories = []
    for it in ET.fromstring(fetch(UTD_NEWS)).iter("item"):
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        title = tidy(it.findtext("title")).rstrip(".")
        raw = re.sub(r"^By [^|]{2,80}\|\s*", "", tidy(it.findtext("description")))      # drop the byline
        sm = summary_of(raw, title)
        cats = [c.text.strip() for c in it.findall("category") if c.text]
        if not sm or CAMPUS_SENSITIVE.search(title + " " + sm) or BLOCKED.search(title + " " + sm) or LOOKS_LIKE_CODE.search(title):
            continue
        stories.append({"when": when, "title": title, "summary": sm, "kicker": cats[0] if cats else ""})
    stories.sort(key=lambda f: f["when"], reverse=True)
    if not stories:
        return None, "UT Dallas news: nothing passed the filters"
    f = stories[now.hour % min(len(stories), 5)]
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    band(d, "UT DALLAS NEWS", f"{f['when'].astimezone(TZ):%b %-d}")
    y = 96
    if f["kicker"]:
        spaced(d, (M, y), f["kicker"].upper(), font("SemiBold", 20), 0, 2)
        y += 34
    ft, tl = fit_lines(f["title"], "Bold", 46, W - 2 * M, 3, 34)
    for line in tl:
        d.text((M, y), line, font=ft, fill=0)
        y += int(ft.size * 1.15)
    y += 12
    fs, sl = fit_lines(f["summary"], "Medium", 28, W - 2 * M, max(2, 5 - len(tl)), 22)
    for line in sl:
        d.text((M, y), line, font=fs, fill=0)
        y += int(fs.size * 1.3)
    d.rectangle([M, 434, W - M, 435], fill=0)
    d.text((M, 446), "UT Dallas News Center  ·  news.utdallas.edu", font=font("Medium", 18), fill=0)
    return img, f"UT Dallas news: {f['title']}"


def utd_events_frame(now):
    events, page = [], 1
    while page and page <= 8:
        d = json.loads(fetch(UTD_CALENDAR.format(page=page), "application/json"))
        for e in d.get("events", []):
            ev = e["event"]
            text = ev["title"] + " " + (ev.get("description_text") or "")
            if not AI_EVENT.search(text) or CAMPUS_SENSITIVE.search(text) or (BLOCKED and BLOCKED.search(text)):
                continue
            for inst in ev.get("event_instances", []):
                start = datetime.fromisoformat(inst["event_instance"]["start"]).astimezone(TZ)
                if start >= now:
                    events.append({"start": start, "all_day": inst["event_instance"].get("all_day"),
                                   "title": tidy(ev["title"]), "where": tidy(ev.get("location_name") or "")})
                    break
        page = d.get("page", {}).get("next_page")
    if BLOCKED is None:
        return None, "UT Dallas events: BLOCKED_PATTERN missing, nothing published (fails closed)"
    events.sort(key=lambda e: e["start"])
    seen, rows = set(), []
    for e in events:
        if e["title"].lower() not in seen:
            seen.add(e["title"].lower())
            rows.append(e)
    rows = rows[:3]
    if not rows:
        return None, "UT Dallas events: no AI-related events in the next 30 days"
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    band(d, "AI EVENTS AT UT DALLAS", "next 30 days")
    y = 96
    for e in rows:
        d.text((M, y), f"{e['start']:%a %b %-d}".upper(), font=font("Bold", 24), fill=0)
        d.text((M, y + 30), "All day" if e["all_day"] else stamp(e["start"]), font=font("Medium", 20), fill=0)
        ft, tl = fit_lines(e["title"], "SemiBold", 28, W - M - 230, 2, 22)
        yy = y
        for line in tl:
            d.text((230, yy), line, font=ft, fill=0)
            yy += int(ft.size * 1.2)
        if e["where"]:
            fw, wl = fit_lines(e["where"], "Medium", 20, W - M - 230, 1, 16)
            d.text((230, yy + 2), wl[0], font=fw, fill=0)
        y += 112
    d.rectangle([M, 434, W - M, 435], fill=0)
    d.text((M, 446), "UT Dallas events calendar  ·  calendar.utdallas.edu", font=font("Medium", 18), fill=0)
    return img, f"UT Dallas events: {len(rows)} shown"


def to_bits(img):
    img = img.point(lambda v: 255 if v >= 128 else 0).convert("1")
    px, out = img.load(), bytearray()
    for y in range(H):
        for xb in range(0, W, 8):
            b = 0
            for i in range(8):
                if px[xb + i, y] == 0:
                    b |= 0x80 >> i
            out.append(b)
    return img, bytes(out)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(TZ)
    status = {"made": now.isoformat(timespec="seconds"), "frames": {}}
    for slot, make in ((0, weather_frame), (1, news_frame), (2, utd_news_frame), (3, utd_events_frame)):
        try:
            img, note = make(now)
        except Exception as e:
            img, note = None, f"failed ({type(e).__name__})"
        if img is not None:
            im1, bits = to_bits(img)
            im1.save(OUT / f"live{slot}.png")
            (OUT / f"live{slot}.bin").write_bytes(bits)
        status["frames"][f"live{slot}"] = note
        print(f"live{slot}: {note}")
    (OUT / "status.json").write_text(json.dumps(status, indent=2))
    (OUT / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>Desk sign frames</title>"
        "<body style='font-family:sans-serif;background:#ddd'><p>Frames for an e-ink desk sign, rebuilt every 30 minutes.</p>"
        + "".join(f"<img src='live{n}.png' width=800><br><br>" for n in range(4) if (OUT / f"live{n}.png").exists())
        + "</body>")


if __name__ == "__main__":
    main()
