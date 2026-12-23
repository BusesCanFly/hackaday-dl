⚠️🚨 This is entirely vibe code slop, but it was useful so I wanted to share 🥀 🚨⚠️
# hackaday-dl

Download [Hackaday](https://hackaday.com)'s custom article art, sorted by darkness and colour. Made for screensavers and wallpapers.

<p align="center">
  <img src="gallery.jpg" alt="A grid of Hackaday art: one row per colour, dark to light" width="720">
</p>

About 1,550 pieces as of December 2026: 350 dark, 886 medium, 314 light.

## Prerequisites

- Python 3.9+
- [Pillow](https://pypi.org/project/pillow/)

## Setup

```bash
git clone https://github.com/BusesCanFly/hackaday-dl
cd hackaday-dl
python3 -m venv env
source env/bin/activate
pip install pillow
```

## Usage

```bash
python3 hackaday_art_downloader.py                                  # index the art, show what's available
python3 hackaday_art_downloader.py --tone dark --out dark           # every dark piece
python3 hackaday_art_downloader.py --base blue --accent orange,red  # mostly blue, with orange and red
python3 hackaday_art_downloader.py --tone dark --list               # show matches, download nothing
```

The first run reads every Hackaday post since 2014 to find the art. Expect 10 to 30 minutes, depending on how often the server asks it to slow down. If it stops, run it again and it carries on. Later runs only check for new posts.

Without `--out`, images go in `hackaday-art/`, in a folder named after the filters.

## Options

| Flag | Effect |
|------|--------|
| `--tone dark\|medium\|light` | Filter by overall brightness |
| `--base COLOR[,COLOR]` | The colour covering the most area. Matches any of the ones listed. |
| `--accent COLOR[,COLOR]` | Other colours that stand out. Must have all of the ones listed. |
| `--limit N` | Keep only the N darkest matches |
| `--min-width N` | Skip art whose original is narrower than N pixels |
| `--width N` | Download width in pixels (default 1920). Most originals are 3000. |
| `--out FOLDER` | Where to put the images |
| `--from FOLDER` | Copy from art you already have, download only the rest |
| `--remove-repeats FOLDER` | Move repeats out of a folder, into `FOLDER-repeats`. Works offline. |
| `--list` | Show matches without downloading or moving anything |
| `--no-sync` | Skip checking for new art |
| `--cache FOLDER` | Where the index and thumbnails live (default `~/.cache/hackaday-art`) |

Colours: black, gray, white, brown, red, orange, yellow, green, teal, blue, purple, pink. Black, gray and white only work with `--base`.

## Repeats

Hackaday reuses some drawings, sometimes recoloured or with a detail swapped. Folders the script makes keep one of each, the darkest.

`--remove-repeats` is for folders that already have them. It moves files and never deletes, and leaves anything that isn't Hackaday art alone. Add `--list` to see what would move.

## Credit

The art belongs to [Hackaday](https://hackaday.com) and its artists, mostly [Joe Kim](https://hackaday.com/2017/12/05/joe-kim-where-technology-and-art-collide/). The only copies in this repo are the thumbnails in `gallery.jpg`.
