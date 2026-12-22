"""Publishes scheduled Instagram stories listed in schedule.csv."""
import csv, json, os, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://graph.instagram.com/v25.0"
TZ = ZoneInfo("Asia/Jerusalem")
MAX_LATE = timedelta(hours=6)  # older than this is skipped, not posted late
STATE = Path("posted.json")


def api(method, path, **params):
    data = urllib.parse.urlencode(params)
    url = f"{API}/{path}"
    if method == "GET":
        url += "?" + data
    req = urllib.request.Request(
        url, method=method, data=data.encode() if method == "POST" else None,
        headers={"Authorization": "Bearer " + os.environ["IG_TOKEN"].strip()})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Instagram error {e.code}: {e.read().decode()[:500]}")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def save(state, message, *files):
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
    git("add", str(STATE), *files)
    git("commit", "-m", message)
    git("pull", "--rebase")
    git("push")


def parse_when(date, clock):
    for fmt in ("%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(f"{date} {clock}", fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    raise ValueError(f"bad date or time: {date} {clock}")


def due_rows(state, now):
    due, errors = [], []
    with open("schedule.csv", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = (row.get("image") or "").strip()
            if not name:
                continue
            try:
                when = parse_when((row.get("date") or "").strip(),
                                  (row.get("time") or "").strip())
            except ValueError as e:
                errors.append(f"{name}: {e}")
                continue
            key = f"{name} | {when:%Y-%m-%d %H:%M}"
            if key not in state and when <= now:
                due.append((when, key, name))
    return sorted(due), errors


def prepare(name, key):
    """Fit the picture on a 1080x1920 JPEG, the only format Instagram takes."""
    from PIL import Image, ImageOps
    src = Path("stories") / name
    if Path(name).name != name or not src.is_file():
        raise FileNotFoundError(f"{name} is not in the stories folder")
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGBA")
    img = ImageOps.contain(img, (1080, 1920))
    page = Image.new("RGB", (1080, 1920), "black")
    page.paste(img, ((1080 - img.width) // 2, (1920 - img.height) // 2), img)
    out = Path("ready") / ("".join(c for c in key if c.isdigit())[-12:]
                           + f"-{abs(hash(key)) % 10**8}.jpg")
    out.parent.mkdir(exist_ok=True)
    page.save(out, "JPEG", quality=92)
    return out


def publish(user, url):
    box = api("POST", f"{user}/media", media_type="STORIES", image_url=url)["id"]
    for _ in range(30):
        status = api("GET", box, fields="status_code")["status_code"]
        if status == "FINISHED":
            return api("POST", f"{user}/media_publish", creation_id=box)["id"]
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram could not process the picture: {status}")
        time.sleep(5)
    raise RuntimeError("Instagram took too long")


def main():
    if "--check" in sys.argv:
        me = api("GET", "me", fields="user_id,username,account_type")
        print(f"Connected to @{me['username']}, account type: {me.get('account_type')}")
        return 0
    state = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {}
    now = datetime.now(TZ)
    due, errors = due_rows(state, now)
    user = None
    for when, key, name in due:
        if now - when > MAX_LATE:
            state[key] = "skipped: too late"
            save(state, "Skip a late story")
            errors.append(f"{key}: skipped, more than 6 hours late")
            continue
        claimed = False
        try:
            user = user or api("GET", "me", fields="user_id")["user_id"]
            picture = prepare(name, key)
            # Recorded before publishing, so a crash can never post it twice.
            state[key] = "started"
            claimed = True
            save(state, "Prepare a story", str(picture))
            url = (f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}"
                   f"/{git('rev-parse', 'HEAD')}/{picture.as_posix()}")
            state[key] = "posted " + publish(user, url)
            save(state, "Story posted")
            print("Posted:", key)
        except Exception as e:
            errors.append(f"{key}: {e}")
            if claimed and state[key] == "started":
                state[key] = "failed"
                save(state, "Story failed")
    for e in errors:
        print("PROBLEM:", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
