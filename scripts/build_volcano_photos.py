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
import http.client
import json
import os
import re
import sys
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
# Wikipedia answers are saved here as the run goes, so a rate limit does not lose the work.
# The file is deleted after a complete run.
CACHE = ROOT / ".volcano-photo-cache.json"
API = "https://en.wikipedia.org/w/api.php"
# Wikimedia asks scripts to name a contact in the User-Agent; the project repo serves that purpose.
USER_AGENT = "volcano-map-learning/1.0 (https://github.com/lwkalis/volcano-map)"
BATCH = 50
PAUSE_SECONDS = 12  # Wikipedia's limit is per minute; a short pause just gets refused
MIN_RETRY_WAIT = 60
MAX_RETRIES = 6  # tries for one request before it counts as a failed round
MAX_ROUNDS = 5   # failed rounds (10 minutes apart) before the run stops for good
DISAMBIGUATION = re.compile(r"may (also )?(refer to|mean)|can refer to|is a disambiguation|most often refers", re.I)
VOLCANO = re.compile(r"volcan", re.I)
# Words that do not identify a volcano on their own.
GENERIC = {"mount", "mt", "mountain", "saint", "st", "san", "santa", "del", "de", "la", "el",
           "los", "las", "the", "volcano", "volcanic", "field", "peak", "island", "isla"}
# Places that Wikipedia's opening sentences name instead of a country, keyed by the database's
# country name (after splitting multi-country entries). A match on any of them passes the check.
COUNTRY_ALIASES = {
    "united states": ["united states", "u.s.", "usa", "american", "alaska", "hawaii", "aleutian",
                      "northern mariana", "guam", "samoa"],
    "united kingdom": ["united kingdom", "britain", "british", "south georgia", "sandwich", "tristan",
                       "falkland", "bristol", "atlantic", "southern ocean"],
    "france": ["france", "french", "polynesia", "caledonia", "wallis", "reunion", "réunion", "indian ocean",
               "amsterdam", "vanuatu", "saint-paul", "saint paul"],
    "saint vincent and the grenadines": ["saint vincent", "grenadines"],
    "saint kitts and nevis": ["saint kitts", "nevis"],
    "burma (myanmar)": ["myanmar", "burma"],
    "dr congo": ["congo"],
    "turkiye": ["turkey", "türkiye", "turkiye"],
}
# Entries reviewed by hand as wrong. They are never kept from an earlier file.
WRONG_MATCHES = {
    "353120": "Mount San Cristobal is Nicaragua's volcano (344020); the Ecuador entry points to the same article",
    "261180": "Sumbing in Sumatra (-2.4, 101.7); Mount Sumbing is the Central Java volcano (263220)",
    "243061": "Kao the Kangaroo is a video game, not the Tongan volcano Kao",
    "383060": "Ye, Lanzarote is a village; the Lanzarote entry is the island's volcanic field",
    "351100": "Cumbal is a town; the volcano's own article is not in the data",
    "343030": "Izalco is a town and municipality article",
    "341062": "Jocotitlan is a municipality article",
    "222021": "Marsabit is a town article",
    "212020": "Methana is a town and municipality article",
    "344040": "Telica is a municipality article",
    "275110": "Tengchong is a city article",
    "285040": "Shikotsu is a national park article",
    "212040": "Santorini redirects to the Minoan eruption article; Santorini's own article has no volcano in its intro, so the live lookup handles it",
}
# Database values that are not countries: no country check is made.
NOT_A_COUNTRY = {"undersea features"}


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
    """Names that count as this database country in an article's opening sentences."""
    if normalize(country) in NOT_A_COUNTRY:
        return []
    parts = [p for p in re.split(r"\s+-\s+|\s*-\s*|\s*/\s*", re.sub(r"\(.*?\)", " ", country)) if p.strip()]
    terms = []
    for part in parts:
        name = part.strip()
        # "France - claimed by Vanuatu" leaves a phrase rather than a country; keep the first word group.
        name = re.sub(r"\s+(claimed|administered)\b.*$", "", name)
        terms += COUNTRY_ALIASES.get(normalize(name), [name])
    # A region in brackets, e.g. "USA (Alaska)" or "Burma (Myanmar)", also counts.
    terms += re.findall(r"\((.*?)\)", country)
    return [normalize(t) for t in terms if len(normalize(t)) >= 4]


def mentions(text, term):
    """True when the term starts a word in the text, so 'south korea' also matches 'South Korean'."""
    return re.search(r"\b" + re.escape(term), text) is not None


def country_ok(extract, country, known):
    """Pass when the article names this volcano's country. When it names none, pass too, unless
    it names a different country from the database; then it is probably another place's article."""
    terms = country_terms(country)
    if not terms:
        return True
    text = normalize(extract)
    if any(mentions(text, t) for t in terms):
        return True
    return not any(mentions(text, k) for k in known if k not in terms)


def known_countries(volcanoes):
    names = set()
    for v in volcanoes:
        if normalize(v["country"]) in NOT_A_COUNTRY:
            continue
        for part in re.split(r"\s+-\s+|\s*-\s*|\s*/\s*", re.sub(r"\(.*?\)", " ", v["country"])):
            part = re.sub(r"\s+(claimed|administered)\b.*$", "", part.strip())
            if len(normalize(part)) >= 4 and not re.search(r"\bby\b", part, re.I):
                names.add(normalize(part))
    return names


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


KNOWN = set()  # every country name in the database, set in main()


def accepted(page, asked, v):
    """True when a fetched page is the volcano's own article (see the module docstring)."""
    if "missing" in page:
        return False
    extract = page.get("extract", "")
    if DISAMBIGUATION.search(extract) or not VOLCANO.search(extract):
        return False
    if not country_ok(extract, v["country"], KNOWN):
        return False
    # Substring match, so 'Halla' is found in 'Hallasan'.
    title = normalize(page["title"] + " " + asked)
    return all(w in title for w in distinctive(v["name"]))


class Stop(Exception):
    """The run cannot go on. Saved progress is kept, so running the script again resumes."""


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
                raise Stop(f"Wikipedia answered HTTP {err.code}, which is not a rate limit")
            # Honor Retry-After when given; otherwise back off, at least a minute.
            wait = max(float(err.headers.get("Retry-After") or 0), MIN_RETRY_WAIT * 2 ** attempt)
            print(f"  HTTP {err.code}; waiting {int(wait)}s before retry {attempt + 1}/{MAX_RETRIES}")
            time.sleep(wait)
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as err:
            # Timeouts, dropped connections and cut-off replies are retried like a rate limit.
            wait = MIN_RETRY_WAIT * 2 ** attempt
            print(f"  network error ({err}); waiting {wait}s before retry {attempt + 1}/{MAX_RETRIES}")
            time.sleep(wait)
    raise RuntimeError("Wikipedia kept failing this request")


def load_cache():
    return json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {"titles": {}, "search": {}}


def save_cache(cache):
    # Write a temporary file, then swap it in, so a Ctrl+C in the middle cannot leave a cut-off cache.
    tmp = CACHE.with_name(CACHE.name + ".tmp")
    tmp.write_text(json.dumps(cache), encoding="utf-8")
    os.replace(tmp, CACHE)


def request(call, what):
    """Run a request. If it keeps failing, wait ten minutes and try again, up to MAX_ROUNDS times."""
    for round_no in range(1, MAX_ROUNDS + 1):
        try:
            return call()
        except RuntimeError as err:
            if round_no == MAX_ROUNDS:
                break
            print(f"  {what}: round {round_no}/{MAX_ROUNDS} failed ({err}); waiting 10 minutes", flush=True)
            time.sleep(600)
    raise Stop(f"{what} failed in {MAX_ROUNDS} rounds in a row")


def fetch_titles(titles, cache):
    """Map each requested title to its page, after normalization and redirects."""
    pages_by_title = {}
    batches = [titles[i:i + BATCH] for i in range(0, len(titles), BATCH)]
    print(f"{len(titles)} titles, {len(batches)} requests")
    for i, batch in enumerate(batches, 1):
        if not all(t in cache["titles"] for t in batch):
            query = request(lambda: api({"titles": "|".join(batch)}), "title request").get("query", {})
            canonical = {r["from"]: r["to"] for r in query.get("redirects", [])}
            normalized = {n["from"]: n["to"] for n in query.get("normalized", [])}
            by_title = {p["title"]: p for p in query.get("pages", {}).values()}
            for t in batch:
                target = canonical.get(normalized.get(t, t), normalized.get(t, t))
                page = by_title.get(target)
                cache["titles"][t] = page if page and "missing" not in page else None
            save_cache(cache)
            print(f"  request {i}/{len(batches)} done")
            time.sleep(PAUSE_SECONDS)
        for t in batch:
            if cache["titles"][t] is not None:
                pages_by_title[t] = cache["titles"][t]
    return pages_by_title


def search_volcano(v, cache):
    """One search for the volcano; returns the first result that passes the checks, or None."""
    if v["n"] not in cache["search"]:
        data = request(lambda: api({"generator": "search", "gsrsearch": f"{v['name']} volcano",
                                          "gsrlimit": "5"}), "search")
        pages = sorted((data.get("query", {}).get("pages", {}) or {}).values(), key=lambda p: p.get("index", 0))
        cache["search"][v["n"]] = next((p for p in pages if accepted(p, "", v)), None)
        save_cache(cache)
        time.sleep(PAUSE_SECONDS)
    return cache["search"][v["n"]]


def usable(entry):
    """The page's test: a saved article that mentions volcanoes and is not a disambiguation page."""
    extract = entry.get("extract", "")
    return bool(extract) and not DISAMBIGUATION.search(extract) and VOLCANO.search(extract) is not None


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
    KNOWN.update(known_countries(volcanoes))
    hand_made = hand_made_names()
    candidates = {v["n"]: candidate_titles(v, hand_made) for v in volcanoes}
    all_titles = sorted({t for ts in candidates.values() for t in ts})
    cache = load_cache()
    pages_by_title = fetch_titles(all_titles, cache)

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
        page = search_volcano(v, cache)
        if page:
            result[v["n"]] = entry(page, v["name"])
        if i % 10 == 0 or i == len(unmatched):
            print(f"  search {i}/{len(unmatched)} done", flush=True)

    # Keep an earlier usable entry when this run finds no match for it, so a partial run adds
    # to the file instead of dropping entries. Say which ones were kept.
    previous = {}
    if OUT.exists():
        text = OUT.read_text(encoding="utf-8")
        previous = json.loads(text[text.index("{"): text.rindex("}") + 1])
    before = sum(1 for e in previous.values() if usable(e))
    kept = [v for v in volcanoes if usable(previous.get(v["n"], {})) and v["n"] not in result
            and v["n"] not in WRONG_MATCHES]
    for v in kept:
        result[v["n"]] = previous[v["n"]]
    for n in WRONG_MATCHES:
        result.pop(n, None)
    print(f"usable before: {before}; usable after: {sum(1 for e in result.values() if usable(e))}")
    print(f"kept from the earlier file (no new match this run): {len(kept)}")
    for v in kept:
        print(f"  KEPT {v['name']} ({v['country']}): '{previous[v['n']]['title']}'")

    with_photo = sum(1 for r in result.values() if r["thumb"])
    OUT.write_text(
        "// Generated by scripts/build_volcano_photos.py from Wikipedia. Do not edit by hand.\n"
        "window.VOLCANO_PHOTOS = " + json.dumps(result, ensure_ascii=False, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )
    print(f"matched {len(result)} of {len(volcanoes)} volcanoes ({with_photo} with photos)")
    print("wrote", OUT)
    CACHE.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except Stop as err:
        print(f"\nStopped: {err}.")
        print("Progress is saved in the cache file. Run the same command again to resume.")
        sys.exit(1)
