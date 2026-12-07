import os, re, json, html, hashlib, base64, datetime as dt
from urllib.parse import urljoin
import time, requests
from bs4 import BeautifulSoup

MODELS = os.getenv("MODEL", "gemini-3.6-flash,gemini-3.8-flash,gemini-3.5-flash-lite").split(",")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
STANDING = ("Standing dishes are served every weekday: include them for each weekday of this week. "
            "Set note to 'Daily husmanskost is posted on their Facebook page.'")

IMPRO = "https://impro.usercontent.one/appid/oneComWsb/domain/freda49.se/media/freda49.se/onewebmedia/"
FREDA_GUESS = [IMPRO + "vecka%20{wk}.jpeg",
               IMPRO + "vecka%20{wk}.jpeg?sourceContentType=image%2Fjpeg&ignoreAspectRatio&quality=85",
               "https://freda49.se/onewebmedia/vecka%20{wk}.jpeg",
               IMPRO + "vecka%20{wk}.jpg",
               IMPRO + "Vecka%20{wk}.jpeg"]

SCHEMA = 2  # bump to force every page to be read again

SOURCES = [
    dict(id="miamarias", name="MiaMarias", url="https://miamarias.nu/lunch"),
    dict(id="ubatshallen", name="Ubåtshallen", url="https://www.ubatshallen.se/",
         hint="The menu is under 'Veckans Meny': a week number and date range, then Måndag to Fredag, each with three dishes (Det gröna = vegetarian, Husman, Internationell). Dagens lunch costs 135 kr unless stated, so use 135 as the price. Also add 'Veckans Sallad' as a dish on every weekday at 135 kr."),
    dict(id="spill", name="Spill", url="https://www.restaurangspill.se/",
         hint="Two locations: return one restaurant each, named 'Spill Dockan' and 'Spill Hyllie'. Meat and vegetarian options are separate dishes."),
    dict(id="lokal12", name="Lokal 12", url="https://lokal12.se/", mode="pdf",
         find=r'https?://[^"\s)]*lunchmeny[^"\s)]*\.pdf'),
    dict(id="freda49", name="FreDa49", url="https://freda49.se/lunch-malmo", mode="image",
         find=r'(?i)[^"\'\s)(<>=]*onewebmedia/(?!logo|linkedin|lunch_prv|dagens)[^"\'<>)]*?\.(?:jpe?g|png|webp)(?:\?[^"\'\s)<>]*)?',
         base="https://impro.usercontent.one/appid/oneComWsb/domain/freda49.se/media/freda49.se/",
         guess=FREDA_GUESS),
    dict(id="nordrest", name="Taste by Nordrest", url="https://www.nordrest.se/restaurang/taste-by-nordrest-malmo/"),
    dict(id="maxi", name="Maxi ICA Västra Hamnen",
         url="https://www.ica.se/butiker/maxi/malmo/maxi-ica-stormarknad-vastra-hamnen-1003569/tjanster/dagens-lunch/"),
    dict(id="gustavadolf", name="Gustav Adolf", url="https://gustavadolf.se/", hint=STANDING),
]

SYSTEM = """Extract lunch menus from the given restaurant page, image or PDF.
Return ONLY JSON: {"restaurants":[{"name":str,"days":{"YYYY-MM-DD":[{"name":str,"en":str,"tags":[str],"price":int|null}]},"note":str|null}]}
Keep dish names in Swedish, one dish per entry, with side dishes inside the name, and give a short natural English translation in en. Tags come from:
veg, vegan, fish, meat, chicken, pork, beef, soup, pasta, salad.
Work out each date from the week number or weekday names on the page, using today's date I give you.
Leave days empty if the page shows no current menu, and explain briefly in note (for example a holiday break)."""

def get(url, timeout):
    for n in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=timeout); r.raise_for_status(); return r
        except requests.ConnectionError:
            if n == 2: raise
            time.sleep(10)

def fetch(s):
    if s.get("guess"):  # the menu image is named after the week, so try that name first
        d = dt.date.today()
        if d.weekday() >= 5: d += dt.timedelta(days=7 - d.weekday())  # weekend: look at next week
        wk = d.isocalendar()[1]
        for u in s["guess"]:
            u = u.format(wk=wk)
            try: f = requests.get(u, headers=UA, timeout=60)
            except requests.RequestException: continue
            ct = f.headers.get("content-type", "").split(";")[0]
            print("  guess", u, f.status_code, ct, flush=True)
            if f.status_code == 200 and ct.startswith("image/"):
                return hashlib.md5(f.content).hexdigest(), [{"inlineData": {"mimeType": ct, "data": base64.b64encode(f.content).decode()}}]
    r = get(s["url"], 30)
    mode = s.get("mode", "text")
    if mode == "text":
        soup = BeautifulSoup(r.text, "html.parser")
        for t in soup(["script", "style", "nav", "footer", "svg"]): t.decompose()
        text = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n", strip=True))[:30000]
        return hashlib.md5(text.encode()).hexdigest(), [{"text": text}]
    page = html.unescape(r.text.replace("\\/", "/"))
    m = re.search(s["find"], page)
    if not m:
        print("  page length", len(page), "| images:", sorted(set(re.findall(r"onewebmedia/([^?\"'<>&]{0,60})", page)))[:25], flush=True)
        raise ValueError("menu file link not found")
    link = m.group(0)
    if s.get("base") and "usercontent.one" not in link:
        link = s["base"] + link[link.index("onewebmedia/"):]
    if mode == "image": link = re.sub(r"&(resize|extract|quality)=[^&]*", "", link)
    f = get(urljoin(s["url"], link), 60)
    data = base64.b64encode(f.content).decode()
    h = hashlib.md5(f.content).hexdigest()
    if mode == "pdf":
        return h, [{"inlineData": {"mimeType": "application/pdf", "data": data}}]
    ct = f.headers.get("content-type", "image/jpeg").split(";")[0]
    return h, [{"inlineData": {"mimeType": ct, "data": data}}]

def gemini(parts):
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"}}
    err, start = None, time.time()
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for wait in (0, 20):
            if time.time() - start > 300:
                raise err or RuntimeError("gave up after 5 minutes")
            time.sleep(wait)
            print("  trying", model, flush=True)
            try:
                r = requests.post(url, json=body, timeout=90,
                                  headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
            except requests.RequestException as e:
                err = e; print("  ", type(e).__name__, flush=True); continue
            if r.status_code == 200:
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            err = RuntimeError(f"{model} {r.status_code} {r.text[:200]}")
            print("  ", model, r.status_code, flush=True)
            if r.status_code not in (429, 500, 503, 504): break
    raise err

def main():
    today = dt.date.today()
    try: old = json.load(open("lunch.json"))["restaurants"]
    except Exception: old = []
    out = []

    def save(i):
        later = {x["id"] for x in SOURCES[i + 1:]}
        rest = [r for r in old if r.get("src") in later]
        json.dump({"updated": dt.datetime.now(dt.timezone.utc).isoformat(), "restaurants": out + rest},
                  open("lunch.json", "w"), ensure_ascii=False, indent=1)

    for i, s in enumerate(SOURCES):
        prev = [r for r in old if r.get("src") == s["id"]]
        try:
            print("checking", s["id"], flush=True)
            h, content = fetch(s)
            if prev and prev[0].get("hash") == h and prev[0].get("v") == SCHEMA:
                out += prev
                print("unchanged", s["id"], flush=True)
            else:
                ask = f"Today is {today} (ISO week {today.isocalendar()[1]}). Pages often leave out the year: use {today.year}. {s.get('hint', '')}"
                rs = json.loads(gemini(content + [{"text": ask}]))["restaurants"]
                time.sleep(5)
                for r in rs:
                    if len(rs) == 1: r["name"] = s["name"]
                    out.append(dict(r, src=s["id"], url=s["url"], hash=h, v=SCHEMA))
                dates = sorted(k for r in rs for k, v in (r.get("days") or {}).items() if v)
                print("ok", s["id"], len(dates), "days with dishes",
                      (dates[0] + " to " + dates[-1]) if dates else "| note: " + str(rs[0].get("note") if rs else None), flush=True)
        except Exception as e:
            print("FAILED", s["id"], e, flush=True)
            out += prev or [dict(name=s["name"], src=s["id"], url=s["url"], days={},
                                 note="Couldn't read this site automatically.")]
        save(i)

main()
