# Diagram sources

The SVG diagrams in [docs/images](../../docs/images) are generated from the scripts in this folder, so that layout, colours and wording stay consistent across diagrams.

| Item | Value |
| --- | --- |
| Requirements | Python 3.10 or later; Pillow with the Raqm layout engine (`python -c "from PIL import features; print(features.check('raqm'))"` prints `True`); Liberation Sans 2.1.5 (metric compatible with Arial), folder set with `DIAGRAM_FONT_DIR` (default `/usr/share/fonts/metric-compat`) |
| Generate all diagrams | `python tools/diagrams/build.py` |
| Check without writing | `python tools/diagrams/build.py --check` names every diagram whose SVG file differs from its script and exits with an error |
| PNG previews | Set `DIAGRAM_PREVIEW_DIR` to a folder; previews are not committed |
| Style | Local zone green, cloud zone blue, management plane purple, people amber, external parties grey; text at least 4.5:1 against its fill; no connector crosses a title or label; no em or en dashes in labels |

Each script draws one diagram with explicit coordinates. Text is measured with the font metrics and the Raqm layout engine, so labels wrap inside their boxes in the same way in every browser that renders Arial or a metric-compatible font, and a new generation reproduces the committed files byte for byte. Pillow without Raqm measures text slightly differently; the scripts therefore stop when Raqm or a font file is missing. Run the check before every commit that changes `tools/diagrams` or `docs/images`.

---

Reviewed and curated with the help of AI.
