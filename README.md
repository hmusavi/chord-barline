# chord-barlines

Adds bar lines to chord-and-lyrics charts in PDF form.

## Status

- [x] 1. Extract chords and their positions
- [ ] 2. Draw bar lines on a copy of the chart from a hand-written list
- [ ] 3. Suggest bar positions with the Claude API (no lyrics sent)
- [ ] 4. Correct wrong bar lines by hand

## Usage

Requires [uv](https://docs.astral.sh/uv/).

```
uv run chord-barlines extract chart.pdf            # readable list
uv run chord-barlines extract chart.pdf --json     # full positions
uv run pytest
```

Positions are in PDF points, measured from the top-left corner of the page.
The output contains chords only, never lyrics.

## Supported charts

PDFs with selectable text and chords on their own lines above the lyrics.
Not supported: scans, chords inline with lyrics (`[Am]word`), and
multi-column pages.

PDFs and `.env` files are ignored by Git.
