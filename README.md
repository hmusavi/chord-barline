---
title: Chord Barlines
emoji: 🎹
colorFrom: blue
colorTo: yellow
sdk: gradio
sdk_version: 6.34.0
python_version: "3.12"
app_file: app.py
license: mit
---

# chord-barlines

chord-barlines turns a chord-and-lyrics PDF into a chart you can play in time.
Such charts show which chord to play over which word, but not how long each chord
lasts. This app adds the missing bar lines, so you can see where each bar starts.

- **Bar lines from a music score.** Upload the song as MusicXML or MIDI, and the
  app matches its chords to those of your chart. This happens without AI.
- **Bar lines from Claude.** Without a score, Claude suggests them from the chord
  names and positions, and you can correct them in a chat. The chart's lyrics are
  not sent. You can also edit the bar lines by hand.
- **Song details.** The key, tempo and time signature are printed at the top, and
  tempo changes where they happen.
- **A clean page.** Logos, images, links and notices are left out, the chords are
  blue, and chords stay on the same page as their lyric.
- **Easy to read.** Enlarge the text up to 160% and add page numbers.

You work in your browser, with a preview of the chart beside the chat. The result
is a new PDF to play from, a second one with numbered chords for checking, and a
list of the bar lines to continue from later. The original PDF is never changed.
There are also commands for the terminal.

## Setup

1. Install [uv](https://docs.astral.sh/uv/).
2. Create a Claude API key at <https://platform.claude.com/settings/keys>. Copy
   the whole key (it starts with `sk-ant-`); it is shown only once. API use is
   billed to your Console account, separately from a Claude subscription.
3. Copy `.env.example` to `.env` and put the key after `ANTHROPIC_API_KEY=`.

Only the chat needs a key. The other commands work without one.

## Start and stop the app

To start, open a terminal in the project folder and run:

```
uv run chord-barlines app
```

The app opens in your browser. If it does not, open the address shown in the
terminal, usually <http://127.0.0.1:7860>. Keep the terminal open: the app runs
there, and the browser only shows it. You do not need to type anything. If the
terminal seems stuck after you click in it, press `Enter` once: in some Windows
terminals, selecting text pauses the program.

To stop, press `Ctrl+C` in that terminal. Closing the browser tab does not stop
the app. Download your files first, because the app's own copies are temporary.

Restart the app after changing `.env`.

## Usage guide

1. **Open a chart.** Drop the original PDF on "Chart (PDF)". Do not use a
   `-bars` copy, or new bar lines are drawn over the old ones.
2. **Check the song details.** The song and artist come from the file name and
   help Claude recognise the song. Everything you fill in is printed at the top
   of the PDF. The key, tempo and time signature stay empty until you add a
   music score or type them. The song and artist are not printed again if the
   chart already has both as its title.
3. **Add the sheet music, if you have it.** Choose "Upload music score". This
   is the best way to get the bars right, and with MusicXML it does not need
   Claude. See [Sheet music](#sheet-music).
4. **Add the bar lines.** With a score, choose "Add bar lines from the score":
   this happens on your computer. Without one, choose "Suggest all bar lines
   with Claude", which can take a minute or more. The preview shows the bar
   lines, with an orange number beside each chord.
5. **Play along and check.** Expect some mistakes. The reply names the places
   to check first.
6. **Correct mistakes** in either way:
   - Tell Claude, using the chord numbers: "chord 7 lasts two bars", or "two
     chords per bar in the verses".
   - Open "Edit the bar list by hand", change the [list](#bar-list) and choose
     "Apply". Claude sees your changes with your next message.
7. **Set the page layout**, if you like, above the preview. "Text size" enlarges
   the chart up to 160%, and "Add page numbers" adds them to the footer. Both
   apply to the two PDFs. See [Text size](#text-size).
8. **Download** what you need. In Chrome and Edge you choose the folder and name
   each time. Firefox and Safari use their own download setting; in Firefox, turn
   on "Always ask you where to save files".

| Button | File | Contents |
|---|---|---|
| Download PDF | `<chart>-bars.pdf` | the chart with bar lines, to play from |
| Download numbered PDF | `<chart>-numbered.pdf` | the same with chord numbers, to check and correct |
| Download bar list | `<chart>-bars.txt` | the list of bar lines, to continue later |

To continue later, open the original chart, paste the saved bar list into "Edit
the bar list by hand" and choose "Apply".

The bin icon starts a new conversation and keeps the bar lines. Opening another
chart replaces the current one.

### Sheet music

The score should be the same arrangement as the chart, preferably with chord
symbols above the staff. A different key is fine.

"Add bar lines from the score" matches the chart's chords to the score's chords
and replaces the whole bar list; the reply keeps a copy of the old one. It needs
MusicXML, or a MIDI file with full chords. If the score has no chord symbols, the
chords are worked out from its notes, which is less certain. A score that does
not fit the chart is refused.

Claude gets the score only if you send a message:

| Format | Files | What Claude receives |
|---|---|---|
| MusicXML (best) | `.mxl`, `.musicxml`, `.xml` | bars, beats, chords and rehearsal marks |
| MIDI | `.mid`, `.midi` | bars, beats and notes |
| PDF | `.pdf`, up to 50 pages | the pages, **including any lyrics** |
| Photos or scans | `.jpg`, `.png`, `.webp` | the pages, **including any lyrics** |

The key, tempo and time signature are read from the score: at once for MusicXML
and MIDI, and with your first message for a PDF or photos. Values you typed are
kept. If a score's stated key does not fit its notes, the key is left for Claude
to settle. If the score is in another key than the chart, correct the key
yourself.

If the tempo changes during the song, the field shows the slowest and fastest
values, such as `96–120`. The PDF prints it with its beat, as in ♩ = 96–120. A
number alone counts quarter notes. For another beat, type `dotted quarter = 60`;
`half` and `eighth` work too. Words such as `Slowly` are printed as they are.

"Add bar lines from the score" also prints each new tempo above or beside the
chord where it starts. Only tempos that last at least two bars count, so slowing down briefly
or playing freely is not marked. To mark tempos yourself, add entries such as
`36=138` to the [bar list](#bar-list), or ask Claude. They use the beat of the
tempo at the top.

For photos, select all the pages at once. Export MuseScore and Guitar Pro files
as MusicXML first. Pages can be misread, so check those results with more care.

### If something goes wrong

| Message | What to do |
|---|---|
| No Claude API key found | Create `.env` as described in [Setup](#setup), then restart the app |
| The API key was rejected | Copy the whole key again, then restart the app |
| The API returned an error about credit or billing | Add credit in the Console, then try again |
| No selectable text found | The PDF is a scan, which is not supported |

### What is sent to Claude

Nothing is sent unless you send a message, or choose "Suggest all bar lines with
Claude". Then the Claude API receives the song details, chord names and positions, section
names, other marks on chord lines, and what you type. It does not receive the
chart's lyrics or its PDF. For a music score, see [Sheet music](#sheet-music).

### Bar list

A text file of chord numbers separated by spaces, commas or new lines:

```
# verse
1 3 4      # a bar line just before chords 1, 3 and 4
4+60       # a bar line 60 points right of the start of chord 4
3=120      # a new tempo from chord 3 on, printed as ♩ = 120
```

A chord whose number is left out shares a bar with the chord before it. Here,
chord 2 is in the same bar as chord 1. Use the `+` form where no chord starts
the bar, or to close the end of a line. There are 72 points in an inch.

### What is left out

The PDFs hold only the song: its title, notes, section headings, chords and
lyrics, plus what this app adds. Images, logos, drawings, links, copyright lines,
page numbers, and headers and footers repeated on several pages are removed, and
so are pages with nothing else on them. The chords are printed in blue. Every page gets the footer "Generated by
chord-barlines". If something could not be removed, a warning says so.

The chart's rights do not change: keep the copies for your own use, unless its
owner allows more.

### Page breaks

If a page ends with a line of chords and their lyric starts the next page, the
chords are moved to that page, together with a section heading just above them.
The page is made slightly taller if there is no room. The original PDF is never
changed.

### Text size

Enlarged text continues on extra pages when needed. Chords stay with their lyric,
and bar lines and chord numbers grow with the text. A line that would become too
wide for the page is enlarged as far as it fits. Rotated pages cannot be enlarged.

The bar list does not depend on the text size.

## Command line

```
uv run chord-barlines extract chart.pdf            # list chords (no lyrics)
uv run chord-barlines extract chart.pdf --json     # full positions
uv run chord-barlines number chart.pdf             # writes chart-numbered.pdf
uv run chord-barlines draw chart.pdf bars.txt      # writes chart-bars.pdf
uv run pytest                                      # run the tests
```

`draw` can also print song details at the top: `--song`, `--artist`, `--key`,
`--tempo` and `--time`. `draw` and `number` both accept `--text-size 130` (100 to
160, in steps of 10) and `--page-numbers`.

`number` and `draw` never change the original chart. They replace an existing
output file; use `-o` to choose another name. Positions are in PDF points,
measured from the top-left corner of the page.

## Publish to Hugging Face

You can run the app online as a [Hugging Face Space](https://huggingface.co/docs/hub/spaces-overview),
so that it works without your computer. The settings block at the top of this
file, `app.py` and `requirements.txt` are there for this.

Before you start:

- **Cost.** Creating a Gradio Space needs a paid Hugging Face plan, such as
  [PRO](https://huggingface.co/pro). Claude API use is billed separately.
- **Keep the Space private.** Anyone who can open the app spends your Claude
  API credit, because it uses your key and has no login of its own.
- **Your charts leave your computer.** Charts you open are uploaded to
  Hugging Face's servers, lyrics included. Claude still does not receive the
  lyrics.

### First time

Run these in the project folder. Replace `USERNAME` with your Hugging Face name.

1. Create a token with **write** access at
   <https://huggingface.co/settings/tokens>, then sign in with it:

   ```
   uvx hf auth login
   ```

2. Create a private Space. This also stores the key from your `.env` file as a
   secret of the Space:

   ```
   uvx hf repos create USERNAME/chord-barlines --type space --sdk gradio --private --secrets-file .env
   ```

3. Upload the app. The command names the files to send, so `.env` and your
   charts are not uploaded:

   ```
   uvx hf upload USERNAME/chord-barlines . . --type space --include README.md --include app.py --include requirements.txt --include "src/chord_barlines/*.py"
   ```

4. Open `https://huggingface.co/spaces/USERNAME/chord-barlines` while signed in.
   The first build takes a few minutes. Then use the app as described in the
   [usage guide](#usage-guide).

### Later

- **Update:** run the upload command again. The Space rebuilds itself.
- **Stop or start:** use Pause and Restart in the Space's Settings, or
  `uvx hf spaces pause USERNAME/chord-barlines` and `restart`.
- **Change the key:** edit `ANTHROPIC_API_KEY` under "Variables and secrets" in
  the Space's Settings.
- **If it does not start:** read the Logs on the Space's page, or run
  `uvx hf spaces logs USERNAME/chord-barlines` (add `--build` if the build failed).

## Supported charts

PDFs with selectable text and chords on their own lines above the lyrics.
Not supported: scans, chords inline with lyrics (`[Am]word`), and
multi-column pages. Rotated pages are also not supported
for drawing or numbering.

PDFs and `.env` files are ignored by Git.
