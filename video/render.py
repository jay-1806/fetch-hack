import io, json, subprocess, sys, urllib.request, zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parent
BUILD = ROOT / "build"
FPS = 30


FONT_ZIP = "https://github.com/rsms/inter/releases/download/v4.1/Inter-4.1.zip"


def font() -> None:
    target = ROOT / "fonts" / "InterVariable.woff2"
    if target.exists():
        return
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(FONT_ZIP).read())) as z:
        target.write_bytes(z.read("web/InterVariable.woff2"))


def asi1_frames(recording: Path) -> int:
    """Stretch a screen recording of the same run in ASI:One to fit the demo part of the video."""
    tl = json.loads((BUILD / "timeline.json").read_text())
    seg = {s["id"]: s for s in tl["segments"]}
    span = seg["tech"]["start"] - seg["demo1"]["start"]
    length = float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(recording)]).strip())
    out = BUILD / "asi1"
    out.mkdir(exist_ok=True)
    for old in out.glob("*.jpg"):
        old.unlink()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(recording), "-vf",
                    f"setpts={span / length:.6f}*PTS,fps={FPS},scale=1080:770:force_original_aspect_ratio=decrease",
                    "-q:v", "3", str(out / "%05d.jpg")], check=True)
    return len(list(out.glob("*.jpg")))


def page_html(asi1: int = 0) -> Path:
    font()
    tl = (BUILD / "timeline.json").read_text()
    html = (ROOT / "video.html").read_text().replace("/*TIMELINE*/null", tl)
    if asi1:
        html = html.replace("<script>\nconst TL", f"<script>window.ASI1_FRAMES = {asi1};</script>\n<script>\nconst TL")
    out = ROOT / "page.html"
    out.write_text(html)
    return out


def open_page(p):
    browser = p.chromium.launch(args=["--force-color-profile=srgb", "--font-render-hinting=none"])
    page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
    page.goto((ROOT / "page.html").as_uri())
    page.evaluate("document.fonts.ready")
    page.wait_for_timeout(300)
    return browser, page


def draw(page, t: float) -> None:
    page.evaluate("""async t => {
        render(t);
        const img = document.getElementById('asi1');
        if (window.ASI1_FRAMES && img.getAttribute('src')) await img.decode().catch(() => {});
    }""", t)


def stills(times):
    with sync_playwright() as p:
        browser, page = open_page(p)
        for t in times:
            draw(page, t)
            page.screenshot(path=str(BUILD / f"still-{t:06.1f}.png"))
        browser.close()


def chunk(args):
    idx, first, last = args
    out = BUILD / f"part{idx}.mp4"
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg",
                            "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                            "-r", str(FPS), str(out)], stdin=subprocess.PIPE)
    with sync_playwright() as p:
        browser, page = open_page(p)
        for f in range(first, last):
            draw(page, f / FPS)
            enc.stdin.write(page.screenshot(type="jpeg", quality=93))
        browser.close()
    enc.stdin.close()
    enc.wait()
    return out


def full(workers=4):
    total = json.loads((BUILD / "timeline.json").read_text())["total"]
    frames = int(total * FPS)
    step = -(-frames // workers)
    jobs = [(i, i * step, min(frames, (i + 1) * step)) for i in range(workers)]
    with ProcessPoolExecutor(workers) as ex:
        parts = list(ex.map(chunk, jobs))
    (BUILD / "parts.txt").write_text("".join(f"file '{p}'\n" for p in parts))
    final = BUILD / "guardian-demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(BUILD / "parts.txt"),
                    "-i", str(BUILD / "narration.wav"), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-shortest", "-movflags", "+faststart", str(final)], check=True)
    print(final)


if __name__ == "__main__":
    args = sys.argv[1:]
    recording = None
    if "--asi1" in args:
        i = args.index("--asi1")
        recording = Path(args[i + 1])
        del args[i:i + 2]
    page_html(asi1_frames(recording) if recording else 0)
    if args and args[0] == "stills":
        stills([float(x) for x in args[1:]])
    else:
        full()
