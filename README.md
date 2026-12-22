# Reelmatic

A Mac app for scrubbing through local videos and grabbing stills, short clips and audio samples, with search for finding the moment you want. Everything runs on your own computer.

- **Scrub** a filmstrip and waveform, jump cut to cut, and step frame by frame.
- **Grab** stills, 5 and 10 second clips (or any in/out range), and audio samples, always cut from the original file.
- **Search** what's on screen ("rain on a window"), what's said, and who's in the shot, in one video or all of them.
- **Film info** from TMDB, if you add a free API key: cast names matched to faces, and keywords.

## Install

Needs a Mac (Apple Silicon recommended) and [Homebrew](https://brew.sh).

```sh
brew install ffmpeg uv
git clone https://github.com/paulcastoral/reelmatic.git
cd reelmatic
./install.sh
```

That builds **Reelmatic.app** in `~/Applications`. Right-click a video and choose Open With > Reelmatic, or open it from Spotlight. If you move the folder, run `./install.sh` again.

The first launch downloads a few Python packages. Indexing a video for search downloads the models the first time: about 1.5 GB, plus 1.6 GB for dialogue.

## Keys

| Key | Does |
|---|---|
| Space | Play / pause |
| J K L | Back 5 s, pause, play (L again for faster) |
| Up / Down | Previous / next cut (or search result) |
| S | Still |
| Q / W / C | 5 s, 10 s or custom-length clip |
| I / O, then X | Set in and out, grab that range |
| A | Audio sample |
| / | Search |
| F | Find shots like this frame |
| B / P | Hide the video list / the corner preview |
| ? | All shortcuts |

## Where things go

- Grabs: `~/Movies/Video Bits/<video name>/`, in `stills`, `clips` and `audio`
- Settings, search indexes and scrub copies: `~/Movies/Video Bits/.picker/`. Your TMDB key is stored there, never in this folder.

## Command line

`vidgrab.py` picks the most distinct stills and clips from a video automatically:

```sh
uv run vidgrab.py film.mkv --stills 24 --clips 12
uv run vidgrab.py film.mkv --mode edit --prores
```

`grab.sh` wraps it for Finder Quick Actions.

## The code

| File | What it is |
|---|---|
| `picker.py` | Local server, video preparation, exports, app window |
| `finder.py` | Search, people, keywords, TMDB |
| `indexer.py` | The models, in a separate process |
| `vidgrab.py` | Cut detection and exporting; also the command-line tool |
| `build/` | The interface. Edit these, then run `python3 build/build.py` to regenerate `picker.html` |
| `DESIGN.md` | The design system |

## Credits

This product uses the TMDB API but is not endorsed or certified by TMDB. Fonts are Geist and Geist Mono (SIL Open Font License, see `fonts/`). Search uses MobileCLIP2, Whisper (mlx-whisper or faster-whisper), and OpenCV's YuNet and SFace.
