# DESIGN.md — Reelmatic

> The design system of Reelmatic (v2). `picker.html` follows this file; when they disagree, fix one of them.
> Built with the ui-taste skill (github.com/rob1-alt/ui-taste). Last updated: 2026-12-21.

## Principles

1. The picture is the content: chrome stays neutral and quiet so the film sets the mood.
2. One accent (orange) for action and the playhead. One hue (blue) that only ever means "audio".
3. Dense like a pro tool: hairline-separated panels, 12–13px UI text, numbers in monospace.

## Style family

Quiet, technical, hardware-inspired. The grab buttons are **keys**: the shortcut letter is the biggest thing on each one, like a sampler's pads.
References (ui-taste library): `hyperliquid-trade` (flush panels, one accent, header stats as label over value), `teenage-engineering-op-1-landing` (keys as the interface, quiet lowercase labels, line glyphs), `spotify-album` (content brings the colour, chrome stays grey, one strong play button, plain list rows).

## Colour (dark only)

| Token | Value | Role |
|---|---|---|
| `--bg0` | #09090b | stage behind the picture, timeline |
| `--bg` | #0e0e11 | app background, inputs |
| `--s1` | #141418 | panels (header, sidebar, grabs, controls) |
| `--s2` | #1b1b20 | controls, keys |
| `--s3` | #24242a | hover, selected row |
| `--s4` | #2e2e35 | pressed |
| `--line` / `--line2` | white 7.5% / 14% | borders: quiet / hover, floating |
| `--text` | #ececef | primary text |
| `--text2` | #a3a3ad | secondary text (≈7:1 on s1) |
| `--text3` | #868690 | labels, file names, ruler (≈5:1 on s1) |
| `--accent` / `--accent-hi` | #ff5c1f / #ff7a47 | play button, playhead, clip preview, selection marks, focus ring |
| `--audio` | #6f8dff | audio grabs only (key letter, timeline bars, play-to-listen) |
| `--danger` | #ff5252 | errors |

Timeline marks: stills = white diamonds, video clips = light grey bars in the **upper** half of the grabs lane, audio = blue bars in the **lower** half (kind is told by shape as well as colour). Suggestions = hollow outlines. In/out = white brackets over a 9% white wash, stopping above the ruler. Cuts = short white ticks along the bottom edge of the filmstrip, quieter as they get denser, so the pictures stay readable.

## Typography

Families: **Geist** (UI) and **Geist Mono** (timecodes, numbers, sizes, file metadata), bundled in `fonts/` (SIL Open Font License).

| Role | Size / weight | Use |
|---|---|---|
| timecode | Geist Mono 24 / 500, −0.02em | the transport display |
| title | 14 / 600 | brand, panel titles |
| key letter | Geist Mono 17 / 600 | the hero of each key |
| body | 13 / 400–500 | default UI |
| small | 12 | buttons, tabs, key labels |
| label | 11 | stat labels, metadata (mono when it's a number) |

No uppercase micro-labels; sentence case everywhere.

## Space, shape, depth, motion

- 4px grid. Control heights: 28 (buttons, inputs, segmented), 36 (play), 58 (keys).
- Radius: 6 controls · 8 keys, panels' floating bits · 12 dialogs. The play button is the only circle.
- Shadows only on things that float: corner preview, hover tip, toast, settings drawer (only while it's open), dialogs.
- Motion 120–220ms, one easing (`cubic-bezier(.2,.7,.2,1)`), off under `prefers-reduced-motion`.

## Components

- **Buttons**: `.btn` (secondary), `.btn.ghost` (tertiary), `.btn.primary` (accent; one per view, used in dialogs). Icon buttons are 28×28 with a 16px icon.
- **Keys** (`.pad`): letter top-left, icon + lowercase label bottom. Flash the accent border when pressed from the keyboard.
- **Segmented** (`.seg`): speed, clip anchor, format.
- **Icons**: one inline-SVG set (24 grid, 1.6 stroke, round caps) defined in `build/build.py`; never emoji.
- **Settings rows** (`.f`): only what applies right now is shown (no greyed-out rows). A button that belongs to a setting sits on its own line under the help text (`.hb`).
- **Right panel tabs** (`.ptabs`): Grabs · Search · Film — 13px semibold, accent underline on the open one; a small accent dot on Search while indexing runs.
- **Search results** (`.res`): exact-frame thumbnail + one line of content (quoted dialogue with the match in accent, or a person's name) with a mono time range below. On-screen matches (`.look`) are about the picture: a 112px thumbnail, its time, and a small grey meter for how well it matches. Grouped under quiet section labels (Films · Said · People · On screen). Strong matches are marked on the timeline as accent bars along the top edge.
- **People grid** (`.pp`): square face crops, name below (grey "Unnamed" until named), time on screen in mono; double-click to rename (cast names from TMDB autocomplete). Casts over 12 fold to the main 9 plus everyone named.
- **Keywords** (`#kw`, under People): chips by source; a group longer than 9 folds to 8 with a "+N more" chip.
- **Index dialog** (`#ixM`): one checkbox row per kind of index, plain-language cost ("Fast", "The slowest part"), primary Start.
- **Narrow windows**: the controls condense (container queries on `#main`) instead of wrapping — key icons hide, in/out key hints hide, anchor labels become arrows, then speed hides.

## Files

`picker.html` is generated. Edit these, then run `python3 build/build.py`:

- `build/head_body.html`: styles and layout
- `build/app.js`: player, timeline, grabs, settings
- `build/search.js`: the Search and Film panels
- `build/build.py`: the icon set, and the step that joins them up
