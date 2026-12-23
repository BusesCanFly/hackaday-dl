#!/usr/bin/env python3
"""Collect Hackaday's custom art and pick pieces by darkness and colour.

Needs Python 3.9+ and Pillow (pip install pillow).

  hackaday_art_downloader.py                   sync, then show what's available
  hackaday_art_downloader.py --tone dark       download every dark piece
  hackaday_art_downloader.py --tone dark --base blue --accent orange,red
  hackaday_art_downloader.py --base black --accent green --limit 50 --out ~/Pictures/saver
  hackaday_art_downloader.py --tone dark --list         show matches, download nothing
  hackaday_art_downloader.py --tone dark --from art     copy from a folder of art you already have
  hackaday_art_downloader.py --remove-repeats art       move repeats out of a folder, into art-repeats

--base    the colour covering the most area (any of the ones you list)
--accent  other colours that stand out (must have all of the ones you list)

The first run reads every Hackaday post since 2014, which takes 10 to 30 minutes. When a server asks
it to slow down, it waits and then goes more gently. If it stops, run it again: it carries on.
"""
import argparse, colorsys, functools, gzip, html, http.client, io, json, os, re, shutil, signal, ssl, string
import sys, threading, time, urllib.error, urllib.parse, urllib.request, zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from PIL import Image

API = "https://public-api.wordpress.com/rest/v1.1/sites/hackaday.com/posts/"
HUES = [(14, "red"), (42, "orange"), (68, "yellow"), (160, "green"), (195, "teal"),
        (250, "blue"), (290, "purple"), (345, "pink"), (361, "red")]
COLORS = ["black", "gray", "white", "brown"] + list(dict.fromkeys(n for _, n in HUES))
TONES = {"dark": (0, 30), "medium": (30, 55), "light": (55, 101)}  # brightness, 0-100
ACCENT_MIN = 3    # % of the picture a vivid colour must cover to count as an accent
WORKERS = 4       # requests in flight at once
API_GAP = .5      # seconds between requests to the post list: nobody publishes its limit
GAP = .2          # seconds between requests to Hackaday, whose host asks crawlers for under 10 a second
BATCH = 20        # pages of posts between saves of the index
TRIES = 4         # attempts per request when the connection itself fails
PAUSE = 60.0      # seconds to wait when a server says "slow down" (sooner can lengthen a block); doubles
MAX_WAIT = 300.0  # give up, until the next run, when a server wants a longer wait than this
VERSION = 3       # bump to make existing caches rebuild
FIRST_YEAR = "2014-01-01T00:00:00Z"   # the custom art starts in 2014
UPLOADS = "https://hackaday.com/wp-content/uploads/"
# Art that no rule in is_art() can tell from a photo, found by eye.
EXTRAS = set("""
2014/08/flo1111.jpg 2014/09/1991a_large.jpg 2014/09/bill_grande.jpg 2014/09/munich-party.jpg
2014/10/tesla-1.jpg 2014/11/had-munich-scene.jpg 2014/11/trinkets-02.jpg 2014/12/cellphone.jpg
2014/12/randomness.jpg 2015/01/baby-1.jpg 2015/01/retro1.jpg 2015/04/czech-peripherals.jpg
2015/04/hackaday-io-collaboration-features.jpeg 2015/05/jail_main.jpg 2015/06/chat.jpg
2015/08/tindie-11.jpg 2015/09/kidsrobots.jpg 2015/10/makerbot.jpg 2015/10/rice.jpg
2015/11/antikythera.jpg 2015/11/socks_main.jpg 2015/12/acme.jpg 2015/12/hackers-startups.jpg
2015/12/lise.jpg 2015/12/omnibus-ad.jpg 2015/12/omnibuswide.jpg 2015/12/starkiller-base1.jpg
2016/01/adafruitcontest-03.jpg 2016/01/con.jpg 2016/02/broken.jpg 2016/02/camless.jpg
2016/02/mosesfeatured.jpg 2016/02/routerbot.jpg 2016/03/pcr-flipped.jpg 2016/03/stolentech.jpg
2016/04/powdered_material_featured.png 2016/07/hope_final.jpg 2016/11/1kb.jpg
2017/02/had_unconference_sf.jpg 2017/03/had_unconference_chicago01.jpg
2017/03/had_unconference_la01.jpg 2017/11/cybermonday-01.jpg 2018/01/repairprint_bg.jpg
2018/06/workshop_preview.jpg 2019/05/Commodore-Animals.jpg 2019/06/Digikey_Contest-02_1920x1080.png
2019/06/HAD-Fixes-02.jpg 2019/12/yosys.png 2020/02/3D-Printing-New.jpg 2020/06/Snap.jpg
2021/05/2048x1149_Retro.png 2021/05/HackadayPrize_2021_Color-featured-1.jpg
2021/08/1024x512_Halloween.png 2021/11/lost.jpg 2021/12/555-timer-contest-1200x628-1.png
2022/03/1200x628_SF.png 2023/03/01_Education.jpg 2023/08/AppleARM.webp 2026/03/niantic_feat.jpg
""".split())
STOP = threading.Event()   # set while run() winds down, so waiting threads stop at once


class Busy(OSError):
    """A server keeps asking us to slow down, or the run is being stopped."""


class Host:
    """Pacing shared by every thread talking to one server."""

    def __init__(self, gap):
        self.lock = threading.Lock()
        self.gap = gap                             # seconds between requests
        self.resume = self.next = 0.0              # no requests before / next free slot
        self.strikes = 0                           # "slow down" replies in a row
        self.dead = None                           # why we gave up on this server, once we have

    def wait(self):
        """Block until this thread may send a request."""
        while True:
            with self.lock:
                if self.dead:
                    raise Busy(self.dead)
                now = time.monotonic()
                start = max(self.resume, self.next)
                if start <= now:
                    self.next = now + self.gap
                    return
            if STOP.wait(start - now):
                raise Busy("stopped")

    def slow_down(self, name, asked):
        """The server said 429. Pause every thread, then space requests out more than before."""
        with self.lock:
            now = time.monotonic()
            if self.resume > now:    # another thread heard it first and the pause is already on
                return
            wait = max(asked, PAUSE * 2 ** self.strikes)
            if wait > MAX_WAIT:
                self.dead = f"{name} keeps asking us to slow down" + (
                    f" (it said to wait {asked / 60:.0f} minutes)." if asked > MAX_WAIT else ".")
                raise Busy(self.dead)
            if not self.strikes:     # going too fast, as opposed to still being held off
                self.gap = min(max(self.gap * 2, .1), 4)
            self.strikes += 1
            self.resume = now + wait
            print(f"  {name} asked us to slow down. Waiting {wait:.0f} seconds (Ctrl-C is safe)...", file=sys.stderr)


HOSTS = {}


def fetch(url, headers={}):
    """GET a URL, politely: every thread shares each server's pace and its pauses."""
    name = urllib.parse.urlsplit(url).netloc
    host, errors = HOSTS.setdefault(name, Host(API_GAP if url.startswith(API) else GAP)), 0
    while True:
        host.wait()
        sent = time.monotonic()
        try:
            req = urllib.request.Request(urllib.parse.quote(url, safe=string.punctuation),   # non-ASCII file names
                                         headers={"User-Agent": "hackaday-art/1.1", **headers})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
            if sent >= host.resume:  # an answer to something sent before a pause says nothing about now
                host.strikes = 0
            return data
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                after = e.headers.get("Retry-After") or ""
                try:
                    asked = float(after) if after.isdigit() else (
                        parsedate_to_datetime(after) - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError):
                    asked = 0
                host.slow_down(name, asked)
                continue
            if e.code < 500:         # 404 and friends: asking again won't help
                raise
            error = e
        except (OSError, EOFError, zlib.error, http.client.HTTPException) as e:
            if isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
                raise OSError(f"Python can't verify {name}'s certificate ({e.reason}). With Python from "
                              "python.org on a Mac, run 'Install Certificates.command' in its Applications folder.") from e
            error = e
        errors += 1
        if errors == TRIES:          # never an HTTPError: to callers that always means "this one file"
            raise OSError(f"{name}: {error}")
        if STOP.wait(2 ** errors):
            raise Busy("stopped")


def run(fn, items):
    """map() on several threads. After an error or Ctrl-C the other threads stop promptly."""
    ex = ThreadPoolExecutor(WORKERS)
    try:
        return list(ex.map(fn, items))
    except BaseException as e:
        STOP.set()
        if isinstance(e, KeyboardInterrupt):   # say so at once, and make a second Ctrl-C harmless
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            print("\nStopping (requests already sent get up to 20 seconds to finish)...", file=sys.stderr)
        raise
    finally:
        ex.shutdown(cancel_futures=True)
        STOP.clear()


def posts(after):
    """Batches of posts since `after`, oldest first, each with how far through we are (0 to 1)."""
    def page(n):
        q = {"number": 100, "page": n, "after": after, "order": "ASC",
             "fields": "date,title,URL,featured_image,post_thumbnail,categories"}
        try:
            return json.loads(fetch(API + "?" + urllib.parse.urlencode(q), {"Accept-Encoding": "gzip"}))
        except ValueError as e:
            raise OSError(f"the post list sent something unreadable ({e})") from None
    first = page(1)
    last = -(-first["found"] // 100)
    for n in range(1, last + 1, BATCH):
        rest = run(page, range(max(n, 2), min(n + BATCH, last + 1)))
        yield [p for d in [first] * (n == 1) + rest for p in d["posts"]], min(n + BATCH - 1, last) / last


@functools.lru_cache(None)
def stamped(url):
    """Small images in the art's shape can be photos. The art was saved by Photoshop on a Mac."""
    try:
        head = fetch(url, {"Range": "bytes=0-4095"})[:4096]
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):     # refused, which is not the same as gone
            raise
        return False                 # the file is gone
    return b"Photoshop" in head and b"Macintosh" in head


def is_art(url, width, height, categories):
    """Hackaday's Original Art category misses many pieces, so also go by shape and size."""
    if "Original Art" in categories or width == 3519 or url.removeprefix(UPLOADS) in EXTRAS:
        return True
    if not height or abs(width / height - 3000 / 1815) > .004:
        return False
    return width == 3000 or "Hackaday Columns" in categories or stamped(url)


def color_name(r, g, b):
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    if v < .2:
        return "black"
    if s < .18:
        return "white" if v > .8 else "gray"
    name = next(n for top, n in HUES if h * 360 < top)
    if name == "red" and s < .5 and v > .75:
        return "pink"
    if name == "pink" and s < .5 and v < .6:   # mauve
        return "purple"
    return "brown" if name in ("orange", "yellow") and (v < .55 or s < .4) else name


def analyse(data):
    im = Image.open(io.BytesIO(data)).convert("RGBA").convert("RGB")
    raw = im.resize((64, 39)).tobytes()
    px = list(zip(raw[::3], raw[1::3], raw[2::3]))
    share, vivid = Counter(), Counter()
    for p in px:
        name = color_name(*p)
        share[name] += 1
        if max(p) > 100 and max(p) - min(p) > .45 * max(p):
            vivid[name] += 1
    pct = lambda c: {k: round(100 * n / len(px), 1) for k, n in c.most_common()}
    base = share.most_common(1)[0][0]
    g = im.convert("L")
    small = g.resize((17, 16)).tobytes()   # fingerprint, to spot the same art uploaded twice
    bits = "".join("01"[small[i] > small[i + 1]] for i in range(272) if i % 17 < 16)
    return {"brightness": round(sum(g.resize((64, 39)).tobytes()) / len(px) / 2.55, 1),
            "base": base, "colors": pct(share), "hash": f"{int(bits, 2):064x}",
            "accents": [k for k, n in pct(vivid).items() if n >= ACCENT_MIN and k != base]}


def load(cache):
    """The saved index, or an empty one if there is none this version can use."""
    try:
        index = json.loads((cache / "index.json").read_text())
    except (OSError, ValueError):
        index = {}
    if index.get("version") != VERSION:
        index = {"version": VERSION, "synced": None, "complete": False, "art": {}}
    return index


def save(cache, index):
    part = cache / "index.json.part"
    part.write_text(json.dumps(index, indent=1))
    part.replace(cache / "index.json")


def sync(cache, index):
    """Add new art to the index. Only the first run has to read everything, and it can be resumed."""
    art, started, after = index["art"], datetime.now(timezone.utc), FIRST_YEAR
    if index["synced"]:   # look back a month, in case a post was edited late
        after = (datetime.fromisoformat(index["synced"]) - timedelta(days=30)).isoformat()
    if not index["complete"]:
        print("First run: reading every Hackaday post since 2014. This takes 10 to 30 minutes"
              + (", carrying on from last time..." if index["synced"] else "..."))
    for batch, done in posts(after):
        new = {}
        for p in batch:
            url, t = (p["featured_image"] or "").split("?")[0], p.get("post_thumbnail") or {}
            if url and url not in art:
                x = new.setdefault(url, {"title": html.unescape(p["title"]), "post": p["URL"], "date": p["date"][:10],
                                         "width": t.get("width") or 0, "height": t.get("height") or 0, "cats": set()})
                x["cats"] |= set(p["categories"])
        keep = run(lambda i: is_art(i[0], i[1]["width"], i[1]["height"], i[1].pop("cats")), new.items())
        art.update({u: x for (u, x), ok in zip(new.items(), keep) if ok})
        if batch and not index["complete"]:   # a first run that stops here carries on from this point
            index["synced"] = datetime.fromisoformat(batch[-1]["date"]).astimezone(timezone.utc).isoformat()
            save(cache, index)
            print(f"  {done:4.0%}  posts up to {batch[-1]['date'][:7]}, {len(art)} pieces of art so far")

    refused = []
    def add(url):
        thumb = cache / "thumbs" / filename(url)
        cached = thumb.exists()
        try:
            data = thumb.read_bytes() if cached else fetch(url + "?w=250")
        except urllib.error.HTTPError as e:
            refused.extend([url] * (e.code in (401, 403)))
            if len(refused) > 10:    # the server is saying no to us, not to one lost file
                raise OSError(f"{urllib.parse.urlsplit(url).netloc} is refusing requests ({e})") from None
            return print(f"  skipped {url}: {e}", file=sys.stderr)
        try:
            art[url].update(analyse(data))
            if not cached:
                thumb.write_bytes(data)
        except Exception as e:   # not a picture: left unscored, so the next run tries again
            thumb.unlink(missing_ok=True)
            if cached:           # the saved copy was damaged: fetch a fresh one now
                return add(url)
            print(f"  skipped {url}: {e}", file=sys.stderr)
    todo = [u for u, a in art.items() if "base" not in a]
    try:
        if todo:
            print(f"Fetching {len(todo)} new thumbnails"
                  + (f", about {len(todo) * GAP / 60:.0f} minutes..." if len(todo) * GAP > 90 else "..."))
            run(add, todo)
        index["complete"], index["synced"] = True, started.isoformat()
    finally:
        save(cache, index)


def filename(url):
    return re.sub(r"[^\w.-]", "_", "-".join(url.split("/")[-3:]))


def split_repeats(art):
    """The distinct pieces, darkest first, and {repeat: the piece it repeats} for the others."""
    kept, seen, repeats = [], [], {}
    for url, x in sorted(art.items(), key=lambda i: (i[1]["brightness"], i[0])):
        h = int(x["hash"], 16)
        twin = next((u for u, s in seen if bin(h ^ s).count("1") <= 12), None)
        if twin:
            repeats[url] = twin
        else:
            seen.append((url, h))
            kept.append((url, x))
    return kept, repeats


def pick(art, a):
    lo, hi = TONES.get(a.tone, (0, 101))
    return split_repeats({
        url: x for url, x in art.items()
        if (lo <= x["brightness"] < hi and (not a.base or x["base"] in a.base)
            and set(a.accent) <= set(x["accents"]) and x["width"] >= a.min_width)})[0][:a.limit]


def remove_repeats(art, folder, dry_run):
    """Move repeats into a folder next door. Files that aren't in the index are left alone."""
    folder = folder.expanduser().resolve()
    aside = folder.with_name(folder.name + "-repeats")
    here = {url: x for url, x in art.items() if (folder / filename(url)).is_file()}
    kept, repeats = split_repeats(here)
    for url, twin in sorted(repeats.items()):
        src = folder / filename(url)
        dest, n = aside / src.name, 2
        while dest.exists():         # never overwrite one moved earlier
            dest, n = aside / f"{src.stem}-{n}{src.suffix}", n + 1
        if not dry_run:
            aside.mkdir(exist_ok=True)
            src.rename(dest)
        print(f"  {src.name}  repeats  {filename(twin)}")
    if dry_run:
        print(f"{len(repeats)} repeats in {folder}; nothing moved")
    else:
        print(f"{len(repeats)} repeats moved" + (f" to {aside}" if repeats else "") + f"; {len(kept)} pieces left in {folder}")


def main():
    def colors(s):
        names = [c.strip().lower().replace("grey", "gray") for c in s.split(",")]
        if bad := set(names) - set(COLORS):
            raise argparse.ArgumentTypeError(f"unknown {', '.join(bad)}; use {', '.join(COLORS)}")
        return names
    def accents(s):
        names = colors(s)
        if set(names) & {"black", "gray", "white"}:
            raise argparse.ArgumentTypeError("black, gray and white only work with --base")
        return names
    def positive(s):
        if int(s) < 1:
            raise argparse.ArgumentTypeError("must be 1 or more")
        return int(s)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="colours: " + ", ".join(COLORS))
    ap.add_argument("--tone", choices=TONES)
    ap.add_argument("--base", type=colors, default=[], metavar="COLOR[,COLOR]")
    ap.add_argument("--accent", type=accents, default=[], metavar="COLOR[,COLOR]")
    ap.add_argument("--limit", type=positive, help="keep only the N darkest matches")
    ap.add_argument("--width", type=positive, default=1920, help="download width in pixels (default 1920)")
    ap.add_argument("--min-width", type=int, default=0, help="skip originals narrower than this")
    ap.add_argument("--out", type=Path, help="download folder (default: named after the filters)")
    ap.add_argument("--from", type=Path, dest="source", metavar="FOLDER",
                    help="copy images from this folder when it has them, and download only the rest")
    ap.add_argument("--remove-repeats", type=Path, metavar="FOLDER",
                    help="move repeats of the same drawing out of this folder, into FOLDER-repeats, and stop "
                         "(offline; add --list to only show them)")
    ap.add_argument("--list", action="store_true", help="show matches without downloading or moving anything")
    ap.add_argument("--no-sync", action="store_true", help="skip checking for new art")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "hackaday-art")
    a = ap.parse_args()
    if a.source and not a.source.expanduser().is_dir():
        ap.error(f"argument --from: {a.source} is not a folder")
    if a.remove_repeats:
        if not a.remove_repeats.expanduser().is_dir():
            ap.error(f"argument --remove-repeats: {a.remove_repeats} is not a folder")
        if a.tone or a.base or a.accent or a.limit or a.min_width or a.out or a.source:
            ap.error("--remove-repeats works on a whole folder; it can't be combined with filters, --from or --out")
        a.no_sync = True

    a.cache = a.cache.expanduser()
    (a.cache / "thumbs").mkdir(parents=True, exist_ok=True)
    index = load(a.cache)
    if a.no_sync and not index["complete"]:
        sys.exit(f"--no-sync needs a finished index, and {a.cache / 'index.json'} isn't one. Run once without --no-sync.")
    later = lambda e: "in an hour or so" if isinstance(e, Busy) else "once that is fixed"
    try:
        if not a.no_sync:
            sync(a.cache, index)
    except KeyboardInterrupt:
        sys.exit("Stopped. Run this again: it carries on where it stopped.")
    except OSError as e:
        if not index["complete"]:
            sys.exit(f"Stopped before the first run finished: {e}\nRun this again {later(e)}: it carries on where it stopped.")
        print(f"Couldn't check for new art ({e}). Using what's already saved.", file=sys.stderr)
    art = {u: x for u, x in index["art"].items() if "base" in x}
    if a.remove_repeats:
        return remove_repeats(art, a.remove_repeats, a.list)
    found = pick(art, a)
    if not (a.tone or a.base or a.accent or a.limit or a.min_width or a.out or a.list):
        print(f"{len(found)} pieces of art")
        tone = Counter(t for _, x in found for t, (lo, hi) in TONES.items() if lo <= x["brightness"] < hi)
        for label, c in (("tone", tone), ("base", Counter(x["base"] for _, x in found)),
                         ("accent", Counter(k for _, x in found for k in x["accents"]))):
            print(f"  {label:7}" + ", ".join(f"{k} {n}" for k, n in c.most_common()))
        return print("Add filters to download some; see --help.")
    if a.list:
        for url, x in found:
            print(f'{x["brightness"]:5.1f}  {x["base"]:7}{",".join(x["accents"]) or "-":22}{x["title"]}  {url}')
        return print(f"{len(found)} matches")

    name = "-".join(filter(None, [a.tone, *a.base, a.accent and "with", *(a.accent or []), str(a.width)]))
    out = (a.out or Path("hackaday-art") / name).expanduser()
    out.mkdir(parents=True, exist_ok=True)

    copied, fetched = [], []

    def fits(have, x):   # is the local copy as wide as a download would be? (the resizer can be a pixel short)
        try:
            with Image.open(have) as im:
                return im.width >= min(a.width, x["width"] or a.width) - 1
        except OSError:
            return False

    def get(item):
        dest = out / filename(item[0])
        have = a.source and a.source.expanduser() / dest.name
        if dest.exists():
            return True
        part = dest.with_name(dest.name + ".part")
        try:
            if have and have.exists() and fits(have, item[1]):
                shutil.copyfile(have, part)
                copied.append(dest)
            else:
                part.write_bytes(fetch(f"{item[0]}?w={a.width}"))
                fetched.append(dest)
            part.replace(dest)
            return True
        except urllib.error.HTTPError as e:
            print(f"  failed {item[0]}: {e}", file=sys.stderr)
    try:
        ok = sum(map(bool, run(get, found)))
    except KeyboardInterrupt:
        sys.exit(f"Stopped. Images already in {out} are kept; run this again for the rest.")
    except OSError as e:
        sys.exit(f"Stopped: {e}\nImages already in {out} are kept; run this again {later(e)} for the rest.")
    print(f"{ok} of {len(found)} images in {out}"
          + (f" ({len(copied)} copied from {a.source}, {len(fetched)} downloaded)" if a.source else ""))


if __name__ == "__main__":
    try:
        main()
        sys.stdout.flush()
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
    except BrokenPipeError:          # the output was piped into something like `head`
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
