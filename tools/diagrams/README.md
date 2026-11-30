# Diagram sources

The SVG diagrams in [docs/images](../../docs/images) are generated from the scripts in this folder, so that layout, colours and wording stay consistent across diagrams.

| Item | Value |
| --- | --- |
| Requirements | Python 3.10 or later with Pillow; the Liberation Sans font (metric compatible with Arial), path set with `DIAGRAM_FONT_DIR` |
| Generate all diagrams | `python tools/diagrams/build.py` |
| PNG previews | Set `DIAGRAM_PREVIEW_DIR` to a folder; previews are not committed |
| Style | Local zone green, cloud zone blue, management plane purple, people amber, external parties grey; no em or en dashes in labels |

Each script draws one diagram with explicit coordinates. Text is measured with the font metrics, so labels wrap inside their boxes in the same way in every browser that renders Arial or a metric-compatible font.

---

Reviewed and curated with the help of AI.
