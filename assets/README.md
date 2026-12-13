# Reikun brand assets

**Signal** (Penpot 11.1A) is the primary mark. Its Japanese sun uses flag red `#BC002D`; the Spanish variant uses flag gold `#F1BF00`. **Graphite** (11.1C) is the neutral alternative. All variants use the same flat-ended stem, diagonal foot, and solid disc.

| Mark | On light backgrounds | On dark backgrounds |
| --- | --- | --- |
| Signal | [SVG](emblems/emblem.svg) · [PNG](emblems/emblem.png) | [SVG](emblems/emblem-dark.svg) |
| Graphite | [SVG](emblems/emblem-graphite.svg) · [PNG](emblems/emblem-graphite.png) | [SVG](emblems/emblem-graphite-dark.svg) |

The emblems and [IBM Plex Sans lockups](logos/) have transparent backgrounds. The
[app icons](icons/) have opaque backgrounds so platforms can crop them; the 192
and 512 px PNGs leave room for an OS mask. The [favicon](favicons/favicon.svg)
adapts to light and dark browser chrome, with PNG fallbacks at 16, 32 and 48 px.
Use the [Signal social preview](images/og-image.png) for link sharing.

## Regeneration

From the repository root:

```sh
uv run --with fonttools --with brotli python -m scripts.dev.build_brand_assets
node web/tools/sync-assets.mjs
```

The first step uses the project's Python (3.14), FontTools with Brotli (not project
dependencies, hence `--with`), and `rsvg-convert`
(librsvg). The glyph outlines come from Reikun's committed OFL-licensed IBM Plex subsets:
no font download or system-installed Plex face is needed. The web build only
copies files; it does not run the renderer.
