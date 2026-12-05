# Demo video

This folder builds the Guardian demo video (about 3.5 minutes, 1920×1080, AI
voice with subtitles). The scenes are an HTML page that is drawn frame by frame
in a headless browser, so the video can be rebuilt after any change.

The chat part of the video shows the real replies and cards from Guardian run
`5e80d86b`. To show your own ASI:One screen recording there instead, use
`--asi1` (see below).

## Build it

You need `ffmpeg` and `uv`. The voice comes from Microsoft Edge's online text to
speech service, so you need an internet connection.

```sh
cd video
uv venv .venv && uv pip install --python .venv/bin/python edge-tts playwright
.venv/bin/playwright install chromium

.venv/bin/python tts.py              # voice, word timings and subtitles -> build/
.venv/bin/python render.py full      # video -> build/guardian-demo.mp4
.venv/bin/python render.py stills 20 90 150   # quick check: single frames at these seconds
```

You get these files:

- `build/guardian-demo.mp4`: the video with the subtitles drawn on it.
- `build/guardian-demo.srt`: the same subtitles as a separate file, for YouTube.
- `build/narration.wav`: the voice track.

To change what the voice says, edit `script.py`. Words in `{braces}` are cues
for when visuals appear, and `[[$40|forty dollars]]` shows "$40" in the
subtitles but says "forty dollars". Then run `tts.py` and `render.py` again.

## Use your own ASI:One recording

The submission rules ask for the agent working inside ASI:One. To record it:

1. Start a screen recording of the ASI:One tab, ideally 1920×1080.
2. Say *"Triage today's security alerts, keep it under $40"*, click **Approve**
   on the plan card, click **Add $1.00 each** on the pause card, and wait for the
   final bill.
3. Cut the recording so it starts when you send the first message and ends
   when the final bill is on screen.

Then run:

```sh
.venv/bin/python render.py full --asi1 ~/Videos/asi1-run.mp4
```

The recording is sped up or slowed down to fill the demo part of the video
(about 1:12 to 2:38). The voice, subtitles, and callouts stay the same. The
voice reads the numbers from run `5e80d86b`. Your run's numbers will be close,
but the final cost can differ by a few cents.
