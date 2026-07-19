# Zodiac Seal Almanac maintenance rules

## Project shape

This is a dependency-free, single-file static web application. `zodiac-seal-almanac.html` is the only deployable application artifact and must continue to work when opened directly or served by a basic static server.

## Product constraints

- Preserve the two-hour zodiac mapping, with Rat spanning 23:00–01:00.
- Preserve the square seal-almanac composition, twelve distinct palettes, time-progress ink fill, completed-watch traces, and deep-cinnabar `毕` seals.
- Keep all production CSS and JavaScript inside `zodiac-seal-almanac.html`.
- Do not add a backend, build requirement, CDN font, analytics script, or external asset without explicit approval.

## Required verification

- Confirm the displayed seconds and current-watch progress advance in a browser.
- Check all twelve two-hour states when changing time logic.
- Confirm completed cards alone show the `毕` seal and future cards remain unstamped.
- Check desktop and mobile layouts for overflow and text clipping.
- Confirm the HTML contains no external production resource references.
