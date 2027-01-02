"""The chat app: a chart preview beside a conversation with Claude."""

from collections.abc import Iterator
from dataclasses import astuple

import gradio as gr
import pypdfium2
from dotenv import find_dotenv, load_dotenv
from pdfplumber.utils.exceptions import PdfminerException
from PIL import Image
from pypdf.errors import PyPdfError

from .chat import ChatError, Session
from .draw import BarListError, Details, DetailsError
from .extract import NoTextError
from .layout import SIZES, Layout
from .match import Match, MatchError
from .score import FORMATS, ScoreError, load_score

_SCALE = 2  # preview pixels per point
# Ask where to save the file. Firefox and Safari cannot, nor can a page
# inside another site: there the browser downloads it in its usual way.
_SAVE_AS = """async (file) => {
    if (!file) return;
    const name = file.orig_name || file.path.split(/[\\\\/]/).pop();
    const download = () => {
        const link = document.createElement("a");
        link.href = file.url;
        link.download = name;
        link.click();
    };
    if (!window.showSaveFilePicker) return download();
    const types = name.endsWith(".pdf")
        ? [{ description: "PDF", accept: { "application/pdf": [".pdf"] } }]
        : [{ description: "Bar list", accept: { "text/plain": [".txt"] } }];
    let target;
    try {
        target = await window.showSaveFilePicker({
            suggestedName: name, types, id: "charts", startIn: "documents",
        });
    } catch (error) {
        if (error.name !== "AbortError") download();
        return;
    }
    try {
        const response = await fetch(file.url);
        if (!response.ok) throw new Error(`error ${response.status}`);
        const data = await response.blob();
        const output = await target.createWritable();
        await output.write(data);
        await output.close();
    } catch (error) {
        alert(`${name} was not saved: ${error.message}`);
    }
}"""
SUGGEST = "Work out the bar lines for the whole song."


def preview(session: Session) -> list[Image.Image]:
    """The drawn chart, with chord numbers, as one image per page."""
    document = pypdfium2.PdfDocument(session.output_numbered)
    try:
        return [page.render(scale=_SCALE).to_pil().convert("RGB") for page in document]
    finally:
        document.close()


def _chart_outputs(session: Session) -> tuple:
    """Values for the preview, bar list and three files to download."""
    return (
        preview(session),
        session.bar_list(),
        str(session.output_pdf),
        str(session.output_numbered),
        str(session.output_list),
    )


def open_chart(path: str | None, text_size: int = 100) -> tuple:
    """Values for: session, five details, chat, preview, bar list, three downloads,
    score button, remove button, score status, bar lines button,
    three download buttons."""
    if not path:
        return (
            None,
            *astuple(Details()),
            *([], [], "", None, None, None),
            *_score_outputs(None),
            _bars_button(None),
            *_download_buttons(False),
        )
    try:
        session = Session(path, layout=Layout(text_size))
    except (OSError, NoTextError, BarListError) as error:
        raise gr.Error(f"Cannot use this chart: {error}") from error
    except (PdfminerException, PyPdfError) as error:
        raise gr.Error("This file cannot be read as a PDF.") from error
    if not session.chart.chords:
        raise gr.Error("No chord lines were found in this chart.")
    if not session.is_clean:
        gr.Warning("Some logos, notices or links could not be removed from this chart.")
    if session.chart.skipped:
        places = ", ".join(f"p{s.page} line {s.line}" for s in session.chart.skipped)
        gr.Warning(f"Some lines look partly like chords but were skipped: {places}")
    return (
        session,
        *astuple(session.details),
        [],
        *_chart_outputs(session),
        *_score_outputs(session),
        _bars_button(session),
        *_download_buttons(True),
    )


def _download_buttons(enabled: bool) -> list[dict]:
    return [gr.update(interactive=enabled)] * 3


def _bars_button(session: Session | None) -> dict:
    if session and session.score:
        return gr.update(value="Add bar lines from the score", interactive=True)
    return gr.update(
        value="Suggest all bar lines with Claude",
        interactive=session is not None,
    )


def _score_outputs(session: Session | None) -> tuple:
    """Values for the score button, remove button and score status."""
    score = session.score if session else None
    if score is None:
        status = "Optional: MusicXML (best), PDF, or photos of the pages."
    elif score.sends_pages:
        status = (
            f"**{score.name}**: only Claude can read a PDF or photo. ⚠️ These pages, "
            "**including any lyrics on them**, are sent to Claude when you send a "
            "message. To add the bar lines without Claude, use MusicXML."
        )
    else:
        status = (
            f"**{score.name}**: the bar lines are added from it without Claude. "
            "If you send a message, only its bars, beats and chords are sent."
        )
    return (
        gr.update(interactive=session is not None),
        gr.update(visible=score is not None),
        status,
    )


def add_score(paths: list[str] | None, session: Session | None, *details: str) -> tuple:
    """Values for: score button, remove button, score status, five details,
    preview, bar list, three downloads, bar lines button."""
    if session is None:
        raise gr.Error("Open a chart first.")
    _set_details(session, details)
    try:
        session.use_score(load_score(paths or []))
    except (OSError, ScoreError, DetailsError) as error:
        raise gr.Error(f"Cannot use this score: {error}") from error
    return _score_and_chart(session)


def remove_score(session: Session, *details: str) -> tuple:
    """The same values as add_score."""
    _set_details(session, details)
    session.use_score(None)
    return _score_and_chart(session)


def _score_and_chart(session: Session) -> tuple:
    return (
        *_score_outputs(session),
        *astuple(session.details),
        *_chart_outputs(session),
        _bars_button(session),
    )


def add_bars(history: list, session: Session | None, *details: str) -> Iterator[tuple]:
    """Bar lines for the whole song: from the score if there is one, and only
    otherwise from Claude. The same values as respond."""
    if session is None or session.score is None:
        yield from respond(SUGGEST, history, session, *details)
        return
    _set_details(session, details)
    if not session.score.bars:
        raise gr.Error(
            "Only Claude can read a PDF or photo. Upload the score as MusicXML, "
            "or send a message to have Claude read these pages."
        )
    before = session.bar_list()
    try:
        match = session.bars_from_score()
    except MatchError as error:
        reason = str(error)
        if "only one note at a time" in reason:
            reason = (
                "This score has no chord symbols and only one note at a time, so "
                "there is not enough information to match its notes to the chart's "
                "chords."
            )
        history = [
            *history,
            {"role": "user", "content": "Add bar lines from the score."},
            {
                "role": "assistant",
                "content": (
                    f"{reason} No bar lines were changed. Upload a score with chord "
                    "symbols or simultaneous notes, or send a message asking Claude "
                    "to suggest bar lines from the chart."
                ),
            },
        ]
        yield gr.skip(), history, *_chart_outputs(session), *astuple(session.details)
        return
    except BarListError as error:
        raise gr.Error(
            f"The chart could not be redrawn with the score's bar lines: {error}. "
            "Nothing was changed."
        ) from error
    history = [
        *history,
        {"role": "user", "content": "Add bar lines from the score."},
        {"role": "assistant", "content": _match_report(match, before)},
    ]
    yield gr.skip(), history, *_chart_outputs(session), *astuple(session.details)


def _match_report(match: Match, before: str) -> str:
    rows = ["Bar lines added from the score, without Claude."]
    if match.transposed:
        rows.append(
            "The score is in another key than the chart, so check the key above."
        )
    if match.tempos:
        changes = ", ".join(f"{m.speed} at chord {m.chord}" for m in match.tempos)
        rows.append(f"Tempo changes marked: {changes}.")
    if match.unmatched:
        numbers = ", ".join(map(str, match.unmatched))
        rows.append(f"Not found in the score, so check around these chords: {numbers}.")
    if match.jumps:
        numbers = ", ".join(map(str, match.jumps))
        rows.append(
            "The chart and score continue differently, for example with another "
            f"repeat, so check from these chords: {numbers}."
        )
    if before:
        rows.append(
            "This replaced the earlier bar list. To get it back, paste this into "
            f'"Edit the bar list by hand":\n\n```\n{before}\n```'
        )
    return "\n\n".join(rows)


def respond(
    text: str, history: list, session: Session | None, *details: str
) -> Iterator[tuple]:
    """Values for: message box, chat, preview, bar list, three downloads,
    five details."""
    if session is None:
        raise gr.Error("Open a chart first.")
    if not text.strip():
        raise gr.Error("Type a message first.")
    _set_details(session, details)
    unchanged = (gr.skip(),) * 10
    history = [*history, {"role": "user", "content": text}]

    def show(reply: str) -> list:
        return [*history, {"role": "assistant", "content": reply}]

    yield "", show("Working on it…"), *unchanged
    seen = session.bars, session.details
    reply = ""
    try:
        for reply in session.send(text):
            if (session.bars, session.details) != seen:
                seen = session.bars, session.details
                chart = *_chart_outputs(session), *astuple(session.details)
            else:
                chart = unchanged
            yield gr.skip(), show(reply or "Working on it…"), *chart
        yield gr.skip(), show(reply.strip() or "Done."), *unchanged
    except ChatError as error:
        problem = f"{reply.strip()}\n\n⚠️ {error}".strip()
        yield (
            text,
            show(problem),
            *_chart_outputs(session),
            *astuple(session.details),
        )


def _set_details(session: Session, details: tuple[str, ...]) -> None:
    try:
        session.set_details(Details(*details))
    except DetailsError as error:
        raise gr.Error(f"Song details not printed: {error}") from error


def apply_details(session: Session | None, *details: str) -> tuple:
    """Values for the preview, bar list and three downloads."""
    if session is None:
        return (gr.skip(),) * 5
    _set_details(session, details)
    return _chart_outputs(session)


def apply_layout(session: Session | None, text_size: int) -> tuple:
    """Values for the preview, bar list and three downloads."""
    if session is None:
        return (gr.skip(),) * 5  # used when a chart is opened
    try:
        session.set_layout(Layout(text_size))
    except BarListError as error:
        raise gr.Error(f"Text size not changed: {error}") from error
    return _chart_outputs(session)


def apply_list(text: str, session: Session | None) -> tuple:
    """Values for the preview, bar list and three downloads."""
    if session is None:
        raise gr.Error("Open a chart first.")
    try:
        session.set_bar_list(text)
    except BarListError as error:
        raise gr.Error(f"Bar list not applied: {error}") from error
    return _chart_outputs(session)


def build_app() -> gr.Blocks:
    with gr.Blocks(title="Chord bar lines", analytics_enabled=False) as app:
        session = gr.State(None)
        gr.Markdown(
            "# Chord bar lines\n"
            "Open a chart, then add the bar lines from a music score or with "
            "Claude. Claude is used only when you send a message, or ask for bar "
            "lines without a score. It receives the song details, chords, section "
            "names and your messages, not the chart's lyrics or its PDF."
        )
        with gr.Row():
            with gr.Column():
                upload = gr.File(label="Chart (PDF)", file_types=[".pdf"], height=110)
                with gr.Group():
                    with gr.Row():
                        song = gr.Textbox(label="Song")
                        artist = gr.Textbox(label="Artist")
                    with gr.Row():
                        key = gr.Textbox(label="Key / scale", placeholder="A major")
                        tempo = gr.Textbox(label="Tempo (or range)", placeholder="120 or 96-120")
                        metre = gr.Textbox(label="Time signature", placeholder="4/4")
                gr.Markdown(
                    "Printed at the top of the PDF. Key, tempo and time signature "
                    "are filled in from the music score, or type them yourself."
                )
                with gr.Row():
                    score = gr.UploadButton(
                        "Upload music score",
                        file_types=FORMATS,
                        file_count="multiple",
                        interactive=False,
                    )
                    remove = gr.Button("Remove score", visible=False)
                score_status = gr.Markdown(_score_outputs(None)[2])
                suggest = gr.Button(
                    "Suggest all bar lines with Claude", variant="primary"
                )
                chat = gr.Chatbot(label="Claude", height=420, buttons=["copy"])
                message = gr.Textbox(
                    label="Message",
                    placeholder="For example: chord 7 lasts two bars",
                )
                send = gr.Button("Send")
            with gr.Column():
                text_size = gr.Dropdown(
                    [(f"{size}%", size) for size in SIZES],
                    value=100,
                    label="Text size",
                    info="Lines too wide for the page are enlarged less.",
                )
                pages = gr.Gallery(
                    label="Preview with chord numbers",
                    columns=1,
                    height=640,
                    object_fit="contain",
                )
                with gr.Row():
                    downloads = [
                        gr.Button(label, interactive=False)
                        for label in (
                            "Download PDF",
                            "Download numbered PDF",
                            "Download bar list",
                        )
                    ]
                files = [gr.File(visible=False) for _ in downloads]
                with gr.Accordion("Edit the bar list by hand", open=False):
                    bars = gr.Textbox(
                        label="Bar list",
                        info="5 = before chord 5. 5+40 = 40 points right of its start. "
                        "5=120 = tempo 120 from chord 5.",
                        lines=8,
                    )
                    apply = gr.Button("Apply")

        chart = [pages, bars, *files]
        for button, file in zip(downloads, files, strict=True):
            button.click(None, file, None, js=_SAVE_AS)
        details = [song, artist, key, tempo, metre]
        # One event at a time: they all change the same session.
        serial = {"concurrency_id": "session", "concurrency_limit": 1}
        score_info = [score, remove, score_status]
        upload.change(
            open_chart,
            [upload, text_size],
            [session, *details, chat, *chart, *score_info, suggest, *downloads],
            **serial,
        )
        gr.on(
            [box.input for box in details],
            apply_details,
            [session, *details],
            chart,
            trigger_mode="always_last",  # keep up with typing
            show_progress="hidden",
            **serial,
        )
        text_size.input(
            apply_layout,
            [session, text_size],
            chart,
            trigger_mode="always_last",
            **serial,
        )
        score.upload(
            add_score,
            [score, session, *details],
            [*score_info, *details, *chart, suggest],
            **serial,
        )
        remove.click(
            remove_score,
            [session, *details],
            [*score_info, *details, *chart, suggest],
            **serial,
        )
        gr.on(
            [message.submit, send.click],
            respond,
            [message, chat, session, *details],
            [message, chat, *chart, *details],
            **serial,
        )
        suggest.click(
            add_bars,
            [chat, session, *details],
            [message, chat, *chart, *details],
            **serial,
        )
        chat.clear(
            lambda current: current and current.restart_conversation(),
            session,
            None,
            **serial,
        )
        apply.click(apply_list, [bars, session], chart, **serial)
    return app


def launch() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    build_app().launch(inbrowser=True)
