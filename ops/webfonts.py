"""The webfonts `rebuild.html` and `messages.html` carry inside them.

Both documents are read when something is wrong: on a host, from a phone, or
from the published copy of the almanac that operations.md section 19 links.
Until 2026-12-06 both fetched their fonts from Google with a stylesheet link,
which made two bets on a bad night -- that the network is up, and that a third
party feels like serving it -- and told that third party who was reading an
operations document, and when. HW-0026 commits both generated views because
the host has no toolchain at three in the morning; a font that needs the
internet at the same hour is the same mistake in different clothes.

So the font travels inside the document, base64 in a `data:` URL. Not a
sibling `fonts/` directory, because neither document travels with a
directory: `messages.html` is published as a single file, and both get copied
to wherever they are wanted. One file that works anywhere beats two that have
to stay together.

The woff2 files in `fonts/` are committed for the same reason one layer up: a
generator that downloaded them would itself be the thing calling Google, and
would need the network to run. They are Google's own latin subsets byte for
byte -- the same bytes these browsers were already fetching, so nothing
renders differently for having moved.

Latin only, which is all the link ever fetched in practice. Checked on
2026-12-06: every character in both documents is inside LATIN below except
`[ballot box]`, `[pencil]` and `[half circle]`, which are outside Google's
latin subset too and have always come from a system font. The price of
self-containment is that a character beyond Latin-1 arriving in
`messages.json` later will render in the fallback face rather than fetch a
subset for itself -- so the first non-Latin-1 message will look wrong rather
than quietly cost a request, which is the better of the two failures.

Both families are under the SIL Open Font License 1.1, which asks that the
copyright notice travel with the font. Serving one from here is
redistribution, so each document carries the notice at the head of its fonts
and the full texts sit beside the files in `fonts/`.

The module is `webfonts.py` and the files are in `fonts/` on purpose: a
directory named `fonts` beside a module named `fonts` is a namespace package
shadowing a module, and `import fonts` would quietly get the empty one.
"""

import base64
import pathlib

FONTS = pathlib.Path(__file__).resolve().parent / "fonts"

# Google's own latin unicode-range, copied verbatim from the css2 response on
# 2026-12-06. It belongs here rather than being left off: without it the
# browser decodes a face before discovering it cannot set the text in front of
# it, which is the whole job of a unicode-range.
LATIN = (
    "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, "
    "U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, "
    "U+2212, U+2215, U+FEFF, U+FFFD"
)

# One file covering 400-700, because Google publishes Plex Sans with a weight
# axis -- and Plex Mono without one, which is why the mono below is a file per
# weight. rebuild.html gains a real 700 from this: its <strong> asked for 700
# while the old link offered 400, 500 and 600, so the browser set them in 600.
SANS = ("IBM Plex Sans", "ibm-plex-sans-latin.woff2", "400 700")

# Weight axis, optical size pinned at 36. The full 6-72 optical-size space is
# 132 KB against 58 KB pinned, measured against Google both ways; it sets two
# headings here, at 24px and 32-45px, so a pin near the top of that range buys
# 74 KB of document back for a difference nobody will find across an h2.
SERIF = ("Newsreader", "newsreader-latin.woff2", "400 500")

# The copyright notice the licence asks to travel with the font, per family,
# and the file holding the licence it is under. Keyed by the part of the family
# name that identifies the typeface, since Plex Sans and Plex Mono are two
# faces of one release and carry one notice between them.
NOTICES = {
    "IBM Plex": ('Copyright 2017 IBM Corp, Reserved Font Name "Plex"',
                 "OFL-IBM-Plex.txt"),
    "Newsreader": ("Copyright 2020 The Newsreader Project Authors",
                   "OFL-Newsreader.txt"),
}


def mono(weight: int) -> tuple[str, str, str]:
    """IBM Plex Mono at one weight: Google has no weight axis for it."""
    return ("IBM Plex Mono", f"ibm-plex-mono-{weight}-latin.woff2", str(weight))


def face(family: str, filename: str, weight: str) -> str:
    """One @font-face rule with the font itself in the `src`."""
    data = base64.b64encode((FONTS / filename).read_bytes()).decode("ascii")
    return (
        "@font-face{"
        f"font-family:'{family}';font-style:normal;font-weight:{weight};"
        f"font-display:swap;src:url(data:font/woff2;base64,{data}) "
        f"format('woff2');unicode-range:{LATIN};"
        "}"
    )


def notice(*specs: tuple[str, str, str]) -> str:
    """The licence notice for exactly the faces embedded, and no others.

    Built from the families given rather than written out once, because the
    two documents embed different sets: a flat notice promising Newsreader to
    a page that does not carry it is a licence claim about a font that is not
    there, which is the kind of wrong that survives for years.
    """
    named = [key for key in NOTICES if any(f.startswith(key) for f, _, _ in specs)]
    lines = [f"     {key:<11}-- {NOTICES[key][0]}" for key in named]
    files = ", ".join(f"ops/fonts/{NOTICES[key][1]}" for key in named)
    return "\n".join([
        "/* The fonts below travel in this file so that reading it calls",
        "   nobody. Licensed under the SIL Open Font License 1.1:",
        *lines,
        f"   Full text{'s' if len(named) > 1 else ''}: {files}.",
        "   ops/webfonts.py says why they are here and not on a CDN. */",
    ])


def embed(*specs: tuple[str, str, str]) -> str:
    """A `<style>` element holding the notice and the faces asked for.

    One face per line, long as those lines are, so that a diff of a
    regenerated document still shows which font changed.
    """
    rules = "\n".join(face(*spec) for spec in specs)
    return f"<style>\n{notice(*specs)}\n{rules}\n</style>"
