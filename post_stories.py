"""Posts the next pictures from the stories folder to Instagram and Facebook."""
import hashlib, json, os, random, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://graph.facebook.com/v25.0"
TZ = ZoneInfo("Asia/Jerusalem")
MAX_LATE = timedelta(minutes=120)
STATE = Path("posted.json")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def api(method, path, token=None, **params):
    data = urllib.parse.urlencode(params)
    url = f"{API}/{path}" + ("?" + data if method == "GET" else "")
    req = urllib.request.Request(
        url, method=method, data=data.encode() if method == "POST" else None,
        headers={"Authorization": "Bearer " + (token or os.environ["IG_TOKEN"]).strip()})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read())["error"]["message"]
        except Exception:
            why = "no details"
        raise RuntimeError(f"Meta error {e.code}: {why}")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def save(state, message, *files):
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
    git("add", str(STATE), *files)
    git("commit", "-m", message)
    git("pull", "--rebase")
    git("push")


def due_slot(times, done, now):
    """The latest time today that has passed, unless handled or too old."""
    slots = [datetime.strptime(f"{now:%Y-%m-%d} {t}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
             for t in times]
    passed = [s for s in slots if s <= now]
    if not passed:
        return None
    slot = max(passed)
    key = f"{slot:%Y-%m-%d %H:%M}"
    return key if now - slot <= MAX_LATE and key not in done else None


def next_pictures(used, count):
    """New pictures first, then the ones that were shown longest ago."""
    files = [p for p in Path("stories").iterdir()
             if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
    return sorted(files, key=lambda p: (used.get(p.name, ""), p.name))[:count]


def prepare(src, text, phone):
    from bidi.algorithm import get_display
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
    tag = hashlib.sha256(src.read_bytes() + (text + phone).encode()).hexdigest()[:20]
    out = Path("ready") / f"{tag}.jpg"
    if out.exists():
        return out
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    page = ImageOps.fit(img, (1080, 1920)).filter(ImageFilter.GaussianBlur(40))
    page = Image.blend(page, Image.new("RGB", page.size, "black"), 0.35)
    img = ImageOps.contain(img, (1080, 1920))
    page.paste(img, ((1080 - img.width) // 2, (1920 - img.height) // 2))
    if phone:
        # Kept above the bottom 250 px, which the app covers with its reply box.
        shade = Image.new("L", page.size, 0)
        ImageDraw.Draw(shade).rounded_rectangle((110, 1400, 970, 1620), 40, fill=185)
        page.paste(Image.new("RGB", page.size, "black"), mask=shade)
        draw = ImageDraw.Draw(page)
        # Basic layout, so the Hebrew is put in order once, by get_display.
        def font(size):
            return ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.BASIC)
        draw.text((540, 1465), get_display(text), "white", font(44), "mm")
        draw.text((540, 1555), phone, "white", font(76), "mm")
    out.parent.mkdir(exist_ok=True)
    page.save(out, "JPEG", quality=90)
    return out


def accounts():
    pages = api("GET", "me/accounts",
                fields="id,name,access_token,instagram_business_account{id,username}")["data"]
    if len(pages) != 1:
        raise RuntimeError(f"Expected one Facebook Page, found {len(pages)}")
    return pages[0]


def to_instagram(page, url):
    user = page["instagram_business_account"]["id"]
    box = api("POST", f"{user}/media", media_type="STORIES", image_url=url)["id"]
    for _ in range(30):
        status = api("GET", box, fields="status_code")["status_code"]
        if status == "FINISHED":
            return api("POST", f"{user}/media_publish", creation_id=box)["id"]
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Picture not processed: {status}")
        time.sleep(5)
    raise RuntimeError("Instagram took too long")


def to_facebook(page, url):
    token = page["access_token"]
    photo = api("POST", f"{page['id']}/photos", token, url=url, published="false")["id"]
    return api("POST", f"{page['id']}/photo_stories", token, photo_id=photo).get("post_id", "ok")


def main():
    settings = json.loads(Path("settings.json").read_text("utf-8"))
    if "--check" in sys.argv:
        page = accounts()
        ig = page.get("instagram_business_account", {})
        print(f"Facebook Page: {page['name']} | Instagram: {ig.get('username', 'NOT CONNECTED')}")
        return 0 if ig else 1
    state = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {}
    done, used = state.setdefault("done", {}), state.setdefault("used", {})
    now = datetime.now(TZ)
    slot = f"{now:%Y-%m-%d %H:%M} manual" if "--now" in sys.argv else \
        due_slot(settings["times"], done, now)
    count = 1 if "--now" in sys.argv else random.randint(*settings["stories_each_time"])
    pictures = next_pictures(used, count)
    if not slot or not pictures:
        print("Nothing to post")
        return 0
    page = accounts()
    ready = [prepare(p, settings["text"], settings["phone"]) for p in pictures]
    # Recorded before posting, so a crash can never post the same slot twice.
    done[slot] = {p.name: {} for p in pictures}
    for i, p in enumerate(pictures):
        used[p.name] = (now + timedelta(seconds=i)).isoformat(timespec="seconds")
    for old in sorted(done)[:-60]:
        del done[old]
    save(state, "Prepare stories", *map(str, ready))
    base = (f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}"
            f"/{git('rev-parse', 'HEAD')}/")
    failed = False
    for picture, file in zip(pictures, ready):
        for name, send in (("instagram", to_instagram), ("facebook", to_facebook)):
            if not settings[name]:
                continue
            try:
                send(page, base + file.as_posix())
                done[slot][picture.name][name] = "posted"
            except Exception as e:
                failed = True
                done[slot][picture.name][name] = "failed"
                print(f"PROBLEM {name}, {picture.name}: {e}")
    print(slot, done[slot])
    save(state, "Stories result")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
