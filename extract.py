"""GA6 night chart robot. Waits for the chart, reads the digit PNGs, publishes, submits."""
import base64, io, json, os, re, subprocess, time
from datetime import datetime, timezone
import requests
from PIL import Image
from playwright.sync_api import sync_playwright

# 5x7 pixel font used by the chart's tooltip pictures ('1' is 3 wide)
FONT = {
    "0": ".###. #...# #..## #.#.# ##..# #...# .###.",
    "1": ".#. ##. .#. .#. .#. .#. ###",
    "2": ".###. #...# ....# ...#. ..#.. .#... #####",
    "3": "####. ....# ....# .###. ....# ....# ####.",
    "4": "...#. ..##. .#.#. #..#. ##### ...#. ...#.",
    "5": "##### #.... #.... ####. ....# ....# ####.",
    "6": ".###. #.... #.... ####. #...# #...# .###.",
    "7": "##### ....# ...#. ..#.. .#... .#... .#...",
    "8": ".###. #...# #...# .###. #...# #...# .###.",
    "9": ".###. #...# #...# .#### ....# ....# .###.",
}
FONT = {d: g.split() for d, g in FONT.items()}
NEED = 12
DATA_URI = re.compile(r"data:image/png;base64,([A-Za-z0-9+/=]+)")
CODE = re.compile(r"\bD\d{2,3}\b")
SELECTOR = ("svg circle, svg rect, svg path, svg g[tabindex], [data-code], [data-date], "
            "[aria-label], [tabindex], [class*=point], [class*=dot], [class*=bar]")


def runs(flags):
    out, start = [], None
    for i, f in enumerate(list(flags) + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            out.append((start, i))
            start = None
    return out


def read_digits(png):
    """Return the whole number written in a PNG (bytes), or None if unsure."""
    try:
        im = Image.open(io.BytesIO(png)).convert("RGBA")
    except Exception:
        return None
    white = Image.new("RGBA", im.size, "white")
    g = Image.alpha_composite(white, im).convert("L")
    w, h = g.size
    hist = g.histogram()
    bg = hist.index(max(hist))
    ink = g.point(lambda v: 255 if abs(v - bg) > 80 else 0)
    box = ink.getbbox()
    if not box:
        return None
    ink = ink.crop(box)
    w, h = ink.size
    px = ink.load()
    out = ""
    for x0, x1 in runs(any(px[x, y] for y in range(h)) for x in range(w)):
        part = ink.crop((x0, 0, x1, h))
        b = part.getbbox()
        if b[3] - b[1] < 0.7 * h:  # commas and dots are short
            continue
        cols = 3 if (x1 - x0) / h < 0.55 else 5
        small = part.resize((cols, 7), Image.BOX)
        cells = [small.getpixel((c, r)) > 127 for r in range(7) for c in range(cols)]
        scores = sorted(
            (sum(a != (b == "#") for a, b in zip(cells, "".join(rows))), d)
            for d, rows in FONT.items() if len(rows[0]) == cols)
        if scores and scores[0][0] <= 3:
            out += scores[0][1]
        elif out:  # an unreadable symbol after the first digit: do not guess
            return None
    return int(out) if 3 <= len(out) <= 7 else None


def from_source(text):
    """Method 1: pair each embedded picture with the date code written next to it."""
    text = text.replace("\\/", "/")
    parts = DATA_URI.split(text)  # [text, b64, text, b64, ..., text]
    best = {}
    for side in (-1, 1):  # code written before the picture, or after it
        found = {}
        for i in range(1, len(parts), 2):
            codes = CODE.findall(parts[i + side])
            if not codes:
                continue
            value = read_digits(base64.b64decode(parts[i]))
            if value is not None:
                found[codes[-1] if side == -1 else codes[0]] = value
        if len(found) > len(best):
            best = found
    return best


def from_hover(page):
    """Method 2: act like a person. Hover each point and photograph the tooltip picture."""
    found = {}
    for el in page.query_selector_all(SELECTOR)[:300]:
        try:
            el.hover(timeout=800)
            page.wait_for_timeout(150)
            label = el.evaluate("e => [...e.attributes].map(a => a.value).join(' ') + ' ' + e.textContent")
            tips = page.query_selector_all("[class*=tooltip i], [role=tooltip], [id*=tooltip i]")
            tip_text = " ".join(t.inner_text() for t in tips if t.is_visible())
            codes = set(CODE.findall(tip_text)) or set(CODE.findall(label))
            if len(codes) != 1:
                continue
            for img in page.query_selector_all("img, canvas"):
                if img.is_visible():
                    value = read_digits(img.screenshot(timeout=800))
                    if value is not None:
                        found[codes.pop()] = value
                        break
        except Exception:
            pass
        if len(found) >= NEED:
            break
    return found


def scrub(s):
    s = re.sub(r"[\w.+-]+(@|%40)[\w.-]+", "EMAIL", s)
    return re.sub(r"quizSign=[^\"'&\s]+", "quizSign=X", s)


def read_chart(url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        bodies = []

        def keep(r):
            try:
                if any(t in r.headers.get("content-type", "") for t in ("json", "javascript", "html")):
                    bodies.append(r.text())
            except Exception:
                pass

        page.on("response", keep)
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)
        html = page.content()
        everything = " ".join([html] + bodies)
        values = from_source(html)
        if len(values) < NEED:
            values = max(values, from_source(everything), key=len)
        if len(values) < NEED:
            values = max(values, from_hover(page), key=len)
        text = page.inner_text("body")
        m = (re.search(r"assignment\W{0,20}(?:id\W{0,10})?\b([0-9a-f]{24})\b", text + " " + everything, re.I)
             or re.search(r"\b([0-9a-f]{24})\b", text))
        if len(values) < NEED:  # keep evidence so the script can be fixed
            os.makedirs("debug", exist_ok=True)
            open("debug/page.html", "w").write(scrub(html))
            page.screenshot(path="debug/page.png", full_page=True)
        browser.close()
    return values, m.group(1) if m else None


def notify(msg):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    print(msg, flush=True)
    if topic:
        try:
            requests.post("https://ntfy.sh/" + topic, data=msg.encode(), timeout=10)
        except Exception:
            pass


def publish(aid, values):
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    values = dict(sorted(values.items()))
    json.dump({"assignment": aid, "values": values}, open("report.json", "w"), indent=2)
    script = open(os.path.abspath(__file__)).read()
    open("extract.txt", "w").write(f"# Run at {stamp}. Needs: pip install requests pillow playwright\n{script}")
    open("README.md", "w").write(
        f"# GA6 chart report\n\nRead at {stamp}. report.json holds the values; extract.txt holds the script.\n"
        "The script decodes the digit pictures in the chart tooltips.\n")

    def git(*a):
        subprocess.run(["git", *a], check=True)

    git("add", "report.json", "README.md", "extract.txt")
    git("commit", "-m", "chart report")
    git("pull", "--rebase")
    git("push")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    return f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/blob/{sha}/report.json"


def submit(link):
    """Type the link into GA6 using your saved sign-in."""
    exam, auth = os.environ.get("EXAM_URL", "").strip(), os.environ.get("AUTH_STATE", "").strip()
    if not (exam and auth):
        return False
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(storage_state=json.loads(base64.b64decode(auth)))
        page = context.new_page()
        page.goto(exam, wait_until="networkidle", timeout=90000)
        heading = page.get_by_text("GitHub report permalink").first
        heading.wait_for(timeout=60000)
        heading.locator("xpath=following::input[1]").fill(link)
        heading.locator("xpath=following::button[contains(., 'Submit and grade')][1]").click()
        page.wait_for_timeout(20000)
        result = heading.locator("xpath=ancestor::*[3]").inner_text()
        print("GA6 says:", scrub(result[-600:]), flush=True)
        browser.close()
    return True


def main():
    url = os.environ["CHART_URL"].strip()
    stop_at = time.time() + 60 * int(os.environ.get("MAX_MINUTES", "330"))
    partial_tries = 0
    last_status = None
    while time.time() < stop_at:
        try:
            r = requests.get(url, timeout=30)
            if r.status_code != last_status:
                last_status = r.status_code
                print("chart link status:", r.status_code, flush=True)
                if r.status_code in (401, 403):
                    notify("Chart link rejected. Copy a fresh one from GA6 into CHART_URL.")
            if r.status_code == 200:
                values, aid = read_chart(url)
                print(f"read {len(values)}/12 values, id={'yes' if aid else 'NO'}", flush=True)
                partial_tries += 1 if values else 0
                if aid and (len(values) >= NEED or (partial_tries >= 3 and len(values) >= 6)):
                    link = publish(aid, values)
                    notify("Report published: " + link)
                    try:
                        notify("Submitted to GA6. Check your score." if submit(link)
                               else "Auto-submit not set up. Submit this link NOW: " + link)
                    except Exception as e:
                        notify(f"Auto-submit failed ({type(e).__name__}). Submit NOW: {link}")
                    return
        except Exception as e:
            print("error:", type(e).__name__, flush=True)
        time.sleep(30)


if __name__ == "__main__":
    main()
