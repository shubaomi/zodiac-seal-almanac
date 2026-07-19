# Zodiac Seal Almanac — 十二生肖时辰印谱

A standalone cultural clock that assigns one zodiac animal to each two-hour watch. The seal atlas distinguishes completed, current, and future watches while following each visitor's local browser time.

## Features

- Maps all twelve zodiac animals to distinct two-hour periods.
- Uses twelve contrasting palettes inspired by a traditional seal almanac.
- Shows elapsed, current, and upcoming watches through ink traces and `毕` completion seals.
- Runs entirely in the browser without a backend or build step.

## Run locally

Open `zodiac-seal-almanac.html` directly in a modern browser, or serve this directory:

```bash
python3 -m http.server 8000
```

Then visit `http://127.0.0.1:8000/zodiac-seal-almanac.html`.

## Files

- `zodiac-seal-almanac.html` — standalone application with inline CSS and JavaScript.
- `AGENTS.md` — maintenance constraints and verification guidance.

## Privacy and runtime

The clock uses only the visitor's browser time and time zone. It has no backend, database, API key, analytics request, or external runtime dependency.

The design uses modern CSS features including container queries, `color-mix()`, and registered custom properties, so a current browser is recommended.
