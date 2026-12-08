import os, re, json, html, hashlib, base64, datetime as dt
from urllib.parse import urljoin
import time, requests
from bs4 import BeautifulSoup

MODELS = os.getenv("MODEL", "gemini-3.6-flash,gemini-3.8-flash,gemini-3.5-flash-lite").split(",")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Cache-Control": "no-cache"}
STANDING = ("Standing dishes are served every weekday: include them for each weekday of this week. "
            "Set note to 'Daily husmanskost is posted on their Facebook page.'")

IMPRO = "https://impro.usercontent.one/appid/oneComWsb/domain/freda49.se/media/freda49.se/onewebmedia/"
FREDA_GUESS = [IMPRO + "vecka%20{wk}.jpeg",
               IMPRO + "vecka%20{wk}.jpeg?sourceContentType=image%2Fjpeg&ignoreAspectRatio&quality=85",
               "https://freda49.se/onewebmedia/vecka%20{wk}.jpeg",
               IMPRO + "vecka%20{wk}.jpg",
               IMPRO + "Vecka%20{wk}.jpeg"]

SCHEMA = 4  # bump to force every page to be read again

SOURCES = [
    dict(id="miamarias", name="MiaMarias", url="https://miamarias.nu/lunch",
         hint="Each day has three dishes. Use their type as the label (for example Fisk, Kött, Vegetarisk), as the page shows it."),
    dict(id="ubatshallen", name="Ubåtshallen", url="https://www.ubatshallen.se/", bust=True,
         hint="The menu is under 'Veckans Meny': a week number and date range, then Måndag to Fredag, each with three dishes (Det gröna = vegetarian, Husman, Internationell). Dagens lunch costs 135 kr unless stated, so use 135 as the price. Also add 'Veckans Sallad' as a dish on every weekday at 135 kr. Use the three dish types as labels, and 'Sallad' for the salad."),
    dict(id="spill", name="Spill Dockan", url="https://www.restaurangspill.se/", skip=["Hyllie"],
         hint="Two locations: return one restaurant each, named 'Spill Dockan' and 'Spill Hyllie'. Meat and vegetarian options are separate dishes. Labels: 'Veckans' for the meat dish, 'Vegetarisk' for the vegetarian one."),
    dict(id="lokal12", name="Lokal 12", url="https://lokal12.se/", mode="pdf",
         find=r'https?://[^"\s)]*lunchmeny[^"\s)]*\.pdf'),
    dict(id="freda49", name="FreDa49", url="https://freda49.se/lunch-malmo", mode="image",
         find=r'(?i)[^"\'\s)(<>=]*onewebmedia/(?!logo|linkedin|lunch_prv|dagens)[^"\'<>)]*?\.(?:jpe?g|png|webp)(?:\?[^"\'\s)<>]*)?',
         base="https://impro.usercontent.one/appid/oneComWsb/domain/freda49.se/media/freda49.se/",
         guess=FREDA_GUESS),
    dict(id="smak", name="Smak", url="https://gastrogate.com/rest_lunchinfo.php?id=6005", link="https://smak.info/lunch/",
         hint="Each day has meat, fish and vegetarian dishes: use Kött, Fisk and Vegetarisk as labels. Salad, bread and coffee are included, so mention that in note."),
    dict(id="p2", name="P2", url="https://restaurangp2.se/",
         hint="Under 'Vår lunchmeny' each weekday has GREEN, LOCAL and WORLD WIDE dishes: use Green, Local and World wide as labels. Price is 132 kr (11:30-13:00; 122 kr at other lunch times), so use 132 and put the 122 kr time in note. Ignore the Happy Friday text."),
    dict(id="niagara", name="Niagara", url="https://restaurangniagara.se/lunch/",
         hint="Each weekday lists four categories (Green, Local, World wide, Asia) with a price like 'Green 115:-'. Each dish has a Swedish line followed by an English line: use the English line for en and details_en. Remove allergen codes like (L), (G), (G/L) from the names. Green dishes get the veg tag. Put 'Vegan option available every day' in note. Use the category (Green, Local, World wide, Asia) as the label."),
    dict(id="nordrest", name="Taste by Nordrest", url="https://www.nordrest.se/restaurang/taste-by-nordrest-malmo/"),
    dict(id="maxi", name="Maxi ICA Västra Hamnen",
         url="https://www.ica.se/butiker/maxi/malmo/maxi-ica-stormarknad-vastra-hamnen-1003569/tjanster/dagens-lunch/"),
    dict(id="gustavadolf", name="Gustav Adolf", url="https://gustavadolf.se/", hint=STANDING),
]

ORDER = ["freda49", "miamarias", "ubatshallen", "smak", "p2"]  # shown first, the rest keep their order
SOURCES.sort(key=lambda s: ORDER.index(s["id"]) if s["id"] in ORDER else len(ORDER))

SYSTEM = """Extract lunch menus from the given restaurant page, image or PDF.
Return ONLY JSON: {"restaurants":[{"name":str,"days":{"YYYY-MM-DD":[{"name":str,"en":str,"details":str|null,"details_en":str|null,"label":str,"tags":[str],"price":int|null}]},"note":str|null}]}
Keep dish names in Swedish, one dish per entry, name is only the main dish, as short as possible (for example 'Biff Rydberg på ryggbiff'). Put the rest (ingredients, sides, sauces) in details as a short Swedish phrase, or null if there is nothing more. Give a short natural English translation of name in en and of details in details_en. Give each dish a short label of at most two words: the dish type the restaurant itself uses if it has one (for example Fisk, Kött, Vegetarisk, Det gröna, Husman), otherwise 'Veckans' for the regular dish and 'Vegetarisk' for a vegetarian one. Tags come from:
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
    r = get(s["url"] + (f"?nocache={int(time.time())}" if s.get("bust") else ""), 30)
    mode = s.get("mode", "text")
    if mode == "text":
        soup = BeautifulSoup(r.text, "html.parser")
        for t in soup(["script", "style", "nav", "footer", "svg"]): t.decompose()
        text = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n", strip=True))[:30000]
        print("  page says:", re.findall(r"[Vv]ecka\s*\d+[^\n]{0,30}", text)[:3], flush=True)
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

def skipped(s, r):
    return any(w.lower() in r.get("name", "").lower() for w in s.get("skip", []))

def read(s, prev, today):
    print("checking", s["id"], flush=True)
    h, content = fetch(s)
    if prev and prev[0].get("hash") == h and prev[0].get("v") == SCHEMA:
        print("unchanged", s["id"], flush=True)
        return prev
    ask = (f"Today is {today} (ISO week {today.isocalendar()[1]}). "
           f"Pages often leave out the year: use {today.year}. {s.get('hint', '')}")
    rs = json.loads(gemini(content + [{"text": ask}]))["restaurants"]
    time.sleep(5)
    rs = [r for r in rs if not skipped(s, r)]
    if not rs: raise ValueError("no restaurants returned")
    if len(rs) == 1: rs[0]["name"] = s["name"]
    dates = sorted(k for r in rs for k, v in (r.get("days") or {}).items() if v)
    print("ok", s["id"], len(dates), "days with dishes",
          (dates[0] + " to " + dates[-1]) if dates else "| note: " + str(rs[0].get("note")), flush=True)
    return [dict(r, src=s["id"], url=s.get("link", s["url"]), hash=h, v=SCHEMA) for r in rs]

def main():
    today = dt.date.today()
    try: old = json.load(open("lunch.json"))["restaurants"]
    except Exception: old = []
    results = {s["id"]: [r for r in old if r.get("src") == s["id"] and not skipped(s, r)] for s in SOURCES}

    def save():
        out = [r for s in SOURCES for r in results[s["id"]]]
        json.dump({"updated": dt.datetime.now(dt.timezone.utc).isoformat(), "restaurants": out},
                  open("lunch.json", "w"), ensure_ascii=False, indent=1)

    def attempt(s):
        try:
            results[s["id"]] = read(s, results[s["id"]], today)
            return True
        except Exception as e:
            print("FAILED", s["id"], e, flush=True)
            if not results[s["id"]]:
                results[s["id"]] = [dict(name=s["name"], src=s["id"], url=s.get("link", s["url"]), days={},
                                         note="Couldn't read this site automatically.")]
            return False
        finally:
            save()

    failed = [s for s in SOURCES if not attempt(s)]
    if failed:
        print("retrying", [s["id"] for s in failed], "in 90 seconds", flush=True)
        time.sleep(90)
        for s in failed: attempt(s)

main()
