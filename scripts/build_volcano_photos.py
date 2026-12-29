#!/usr/bin/env python3
"""Build volcano-photos.js: a Wikipedia summary and photo for each volcano in volcano-data.js.

Run from the repo root:  python3 scripts/build_volcano_photos.py

For each volcano it asks Wikipedia for several title forms (see candidate_titles) and follows
redirects. A page is accepted only when all of these hold:
  - it is not a disambiguation page;
  - its extract mentions a volcano (this rejects the fort "Redoubt", the saint "Augustine", etc.);
  - the country named in the database appears in the extract, when the check can be made;
  - its title, or the title we asked for (which may be a redirect such as "Fujisan"), contains
    the distinctive words of the volcano's name.
Volcanoes with no accepted title get one Wikipedia search ("<name> volcano"), checked the same way.
A wrong photo is worse than none: a volcano with no accepted page gets no entry, and the page
then falls back to its own live search.
Photos are Wikipedia's lead images; check each article for the photo's license.
"""
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "volcano-data.js"
INDEX = ROOT / "index.html"
OUT = ROOT / "volcano-photos.js"
API = "https://en.wikipedia.org/w/api.php"
# Wikimedia asks scripts to name a contact in the User-Agent; the project repo serves that purpose.
USER_AGENT = "volcano-map-learning/1.0 (https://github.com/lwkalis/volcano-map)"
BATCH = 50
PAUSE_SECONDS = 2
MAX_RETRIES = 6
DISAMBIGUATION = re.compile(r"may (also )?refer to|is a disambiguation|most often refers", re.I)
VOLCANO = re.compile(r"volcan", re.I)
# Words that do not identify a volcano on their own.
GENERIC = {"mount", "mt", "mountain", "saint", "st", "san", "santa", "del", "de", "la", "el",
           "los", "las", "the", "volcano", "volcanic", "field", "peak", "island", "isla"}
# How Wikipedia writes some country names in an article's opening sentences.
COUNTRY_TERMS = {"USA": ["united states", "u.s."], "DR Congo": ["congo"], "UK": ["united kingdom", "britain"]}


def normalize(s):
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower()


def words(s):
    return re.findall(r"[a-z0-9]+", normalize(s))


def distinctive(name):
    """The name's distinctive words: e.g. 'Ruiz, Nevado del' -> ['ruiz', 'nevado']."""
    ws = [w for w in words(name) if w not in GENERIC and len(w) >= 3]
    if ws:
        return ws
    longest = max(words(name) or [""], key=len)
    return [longest] if longest else []


def country_terms(country):
    base = re.sub(r"\(.*?\)", "", country).strip()
    terms = list(COUNTRY_TERMS.get(base, [base]))
    # A region in brackets, e.g. "USA (Alaska)", also counts.
    terms += re.findall(r"\((.*?)\)", country)
    return [normalize(t) for t in terms if len(normalize(t)) >= 4]


def country_ok(extract, country):
    terms = country_terms(country)
    if not terms:
        return True  # nothing distinctive to check
    text = normalize(extract)
    return any(t in text for t in terms)


def load_volcanoes():
    text = DATA.read_text(encoding="utf-8")
    payload = json.loads(text[text.index("{"): text.rindex("}") + 1])
    return payload["volcanoes"]


def hand_made_names():
    """Names used for the hand-written volcanoes in index.html, keyed by Smithsonian number."""
    text = INDEX.read_text(encoding="utf-8")
    return dict(re.findall(r'\{ n: "(\d+)", name: "([^"]+)"', text))


def candidate_titles(v, hand_made):
    name = v["name"]
    titles = [name]
    if not re.match(r"^(mount|mt\.?)\s", name, re.I):
        titles.append(f"Mount {name}")
    titles.append(f"{name} volcano")
    if "," in name:  # inverted database names, e.g. "Ruiz, Nevado del" -> "Nevado del Ruiz"
        head, tail = name.split(",", 1)
        titles.append(f"{tail.strip()} {head.strip()}")
    if v["n"] in hand_made and hand_made[v["n"]] not in titles:
        titles.append(hand_made[v["n"]])
    titles.append(f"{name} (volcano)")
    out = []
    for t in titles:
        if t not in out:
            out.append(t)
    return out


def accepted(page, asked, v):
    """True when a fetched page is the volcano's own article (see the module docstring)."""
    if "missing" in page:
        return False
    extract = page.get("extract", "")
    if DISAMBIGUATION.search(extract) or not VOLCANO.search(extract):
        return False
    if not country_ok(extract, v["country"]):
        return False
    title_words = set(words(page["title"])) | set(words(asked))
    return all(w in title_words for w in distinctive(v["name"]))


def api(params):
    query = {"action": "query", "format": "json", "redirects": "1", "prop": "extracts|pageimages|info",
             "exintro": "1", "explaintext": "1", "exsentences": "4",
             "piprop": "thumbnail", "pithumbsize": "640", "inprop": "url", **params}
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(query),
                                 headers={"User-Agent": USER_AGENT})
    for attempt in range(MAX_RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as err:
            if err.code not in (429, 500, 502, 503):
                raise
            # Honor Retry-After when given; otherwise back off exponentially.
            wait = float(err.headers.get("Retry-After") or 30 * 2 ** attempt)
            print(f"  HTTP {err.code}; waiting {int(wait)}s before retry {attempt + 1}/{MAX_RETRIES}")
            time.sleep(wait)
    raise RuntimeError("Wikipedia kept refusing requests; try again in an hour.")


def fetch_titles(titles):
    """Map each requested title to its page, after normalization and redirects."""
    pages_by_title = {}
    batches = [titles[i:i + BATCH] for i in range(0, len(titles), BATCH)]
    print(f"{len(titles)} titles, {len(batches)} requests")
    for i, batch in enumerate(batches, 1):
        query = api({"titles": "|".join(batch)}).get("query", {})
        canonical = {r["from"]: r["to"] for r in query.get("redirects", [])}
        normalized = {n["from"]: n["to"] for n in query.get("normalized", [])}
        by_title = {p["title"]: p for p in query.get("pages", {}).values()}
        for t in batch:
            target = canonical.get(normalized.get(t, t), normalized.get(t, t))
            page = by_title.get(target)
            if page and "missing" not in page:
                pages_by_title[t] = page
        print(f"  request {i}/{len(batches)} done")
        time.sleep(PAUSE_SECONDS)
    return pages_by_title


def search_volcano(v):
    """One search for the volcano; returns the first result that passes the checks, or None."""
    data = api({"generator": "search", "gsrsearch": f"{v['name']} volcano", "gsrlimit": "5"})
    pages = sorted((data.get("query", {}).get("pages", {}) or {}).values(), key=lambda p: p.get("index", 0))
    for page in pages:
        if accepted(page, "", v):
            return page
    return None


def entry(page, requested):
    return {
        "title": page["title"],
        "extract": page.get("extract", ""),
        "thumb": (page.get("thumbnail") or {}).get("source"),
        "url": page.get("fullurl") or
               "https://en.wikipedia.org/wiki/" + urllib.parse.quote(page["title"].replace(" ", "_")),
    }


def main():
    volcanoes = load_volcanoes()
    hand_made = hand_made_names()
    candidates = {v["n"]: candidate_titles(v, hand_made) for v in volcanoes}
    all_titles = sorted({t for ts in candidates.values() for t in ts})
    pages_by_title = fetch_titles(all_titles)

    result, unmatched = {}, []
    for v in volcanoes:
        for t in candidates[v["n"]]:
            page = pages_by_title.get(t)
            if page and accepted(page, t, v):
                result[v["n"]] = entry(page, t)
                break
        else:
            unmatched.append(v)
    print(f"{len(result)} matched by title; searching for {len(unmatched)} more")

    for i, v in enumerate(unmatched, 1):
        page = search_volcano(v)
        if page:
            result[v["n"]] = entry(page, v["name"])
        if i % 50 == 0:
            print(f"  search {i}/{len(unmatched)} done")
        time.sleep(PAUSE_SECONDS)

    with_photo = sum(1 for r in result.values() if r["thumb"])
    OUT.write_text(
        "// Generated by scripts/build_volcano_photos.py from Wikipedia. Do not edit by hand.\n"
        "window.VOLCANO_PHOTOS = " + json.dumps(result, ensure_ascii=False, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )
    print(f"matched {len(result)} of {len(volcanoes)} volcanoes ({with_photo} with photos)")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
