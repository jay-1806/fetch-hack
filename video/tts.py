import asyncio, json, re, subprocess
from pathlib import Path

import edge_tts

from script import RATE, SEGMENTS, VOICE

OUT = Path(__file__).parent / "build"
OUT.mkdir(exist_ok=True)
LEAD, GAP, TAIL = 0.6, 0.8, 1.6
TOKEN = re.compile(r"\{(\w+)\}|\[\[([^|\]]+)\|([^\]]+)\]\]|(\S+)")


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def parse(text: str):
    words, markers, pending = [], {}, []
    for m in TOKEN.finditer(text):
        if m.group(1):
            pending.append(m.group(1))
            continue
        caption, spoken = (m.group(2), m.group(3)) if m.group(2) else (m.group(4), m.group(4))
        for name in pending:
            markers[name] = len(words)
        pending = []
        words.append({"caption": caption, "spoken": spoken})
    for name in pending:
        markers[name] = len(words) - 1
    return words, markers


async def synth(seg_id: str, text: str):
    words, markers = parse(text)
    spoken = " ".join(w["spoken"] for w in words)
    comm = edge_tts.Communicate(spoken, VOICE, rate=RATE, boundary="WordBoundary")
    audio, events = bytearray(), []
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            audio += chunk["data"]
        elif chunk["type"] == "WordBoundary":
            events.append((chunk["offset"] / 1e7, (chunk["offset"] + chunk["duration"]) / 1e7, chunk["text"]))
    path = OUT / f"{seg_id}.mp3"
    path.write_bytes(audio)

    chars, owner = "", []
    for i, w in enumerate(words):
        n = norm(w["spoken"])
        chars += n
        owner += [i] * len(n)
    cursor = 0
    for start, end, t in events:
        n = norm(t)
        if not n:
            continue
        pos = chars.find(n, cursor)
        if pos < 0 or pos - cursor > 40:
            print(f"  [{seg_id}] could not align {t!r}")
            continue
        i = owner[pos]
        words[i].setdefault("t", start)
        words[i]["end"] = end
        cursor = pos + len(n)
    known = [i for i, w in enumerate(words) if "t" in w]
    for i, w in enumerate(words):
        if "t" not in w:
            prev = max([k for k in known if k < i], default=known[0])
            w["t"] = words[prev].get("end", words[prev]["t"])
            w["end"] = w["t"] + 0.2
    dur = float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]).strip())
    return {"id": seg_id, "dur": dur, "words": words,
            "markers": {k: words[v]["t"] for k, v in markers.items()}}


def captions(segments):
    caps = []

    def emit(seg, ws):
        caps.append({"start": seg["start"] + ws[0]["t"], "end": seg["start"] + ws[-1]["end"],
                     "text": " ".join(w["caption"] for w in ws)})

    def split(seg, ws):
        text = " ".join(w["caption"] for w in ws)
        if len(text) <= 50:
            return emit(seg, ws)
        best, score = None, None
        for i in range(1, len(ws)):
            left = len(" ".join(w["caption"] for w in ws[:i]))
            s = abs(left - len(text) / 2) - (14 if ws[i - 1]["caption"][-1] in ",;:" else 0)
            if score is None or s < score:
                best, score = i, s
        split(seg, ws[:best])
        split(seg, ws[best:])

    for seg in segments:
        sentence = []
        for w in seg["words"]:
            sentence.append(w)
            if w["caption"][-1] in ".?!":
                split(seg, sentence)
                sentence = []
        if sentence:
            split(seg, sentence)
    for a, b in zip(caps, caps[1:]):
        a["end"] = min(max(a["end"] + 0.25, a["end"]), b["start"])
    return caps


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


async def main():
    segments = []
    for seg_id, text in SEGMENTS:
        text = " ".join(text.split())
        cache = OUT / f"{seg_id}.json"
        if cache.exists() and json.loads(cache.read_text())["text"] == text:
            seg = json.loads(cache.read_text())["seg"]
        else:
            for attempt in range(6):
                try:
                    seg = await synth(seg_id, text)
                    break
                except edge_tts.exceptions.EdgeTTSException as exc:
                    print(f"  retry {seg_id}: {type(exc).__name__}")
                    await asyncio.sleep(4 * 2 ** attempt)
            else:
                raise SystemExit(f"voice failed for {seg_id}")
            cache.write_text(json.dumps({"text": text, "seg": seg}))
        segments.append(seg)
        print(f"{seg_id}: {segments[-1]['dur']:.1f}s")
    t = LEAD
    for seg in segments:
        seg["start"] = t
        seg["markers"] = {k: v + t for k, v in seg["markers"].items()}
        t += seg["dur"] + GAP
    total = t - GAP + TAIL
    caps = captions(segments)
    (OUT / "timeline.json").write_text(json.dumps({"total": total, "segments": segments, "captions": caps}, indent=1))
    (OUT / "guardian-demo.srt").write_text("\n".join(
        f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['text']}\n" for i, c in enumerate(caps, 1)))
    inputs, filters = [], []
    for i, seg in enumerate(segments):
        inputs += ["-i", str(OUT / f"{seg['id']}.mp3")]
        filters.append(f"[{i}:a]adelay={int(seg['start'] * 1000)}:all=1[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(len(segments)))
    subprocess.run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex",
                    ";".join(filters) + f";{mix}amix=inputs={len(segments)}:normalize=0,apad=whole_dur={total}[out]",
                    "-map", "[out]", "-ar", "48000", "-ac", "2", str(OUT / "narration.wav")], check=True)
    print(f"total {total:.1f}s, {len(caps)} captions")


asyncio.run(main())
