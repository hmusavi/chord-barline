import json

import anthropic
import httpx2
import pytest
from test_extract import make_pdf

from chord_barlines import app
from chord_barlines.chat import ChatError, Session, details_from_name
from chord_barlines.draw import BarListError


@pytest.fixture
def chart(tmp_path):
    return make_pdf(
        tmp_path / "Paper Boat.pdf",
        [
            (50, 80, "[Verse 1]"),
            (50, 100, "| G    D    Em   x2"),
            (50, 114, "A paper boat goes by"),
            (50, 130, "C    G"),
        ],
    )


def sse(content, stop_reason):
    """A streamed API response, as the server would send it."""
    message = {
        "id": "msg_1", "type": "message", "role": "assistant",
        "model": "claude-opus-5-6", "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
    }  # fmt: skip
    events = [{"type": "message_start", "message": message}]
    for index, block in enumerate(content):
        if block["type"] == "text":
            empty = {**block, "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        else:
            empty = {**block, "input": {}}
            partial = json.dumps(block["input"])
            delta = {"type": "input_json_delta", "partial_json": partial}
        events += [
            {"type": "content_block_start", "index": index, "content_block": empty},
            {"type": "content_block_delta", "index": index, "delta": delta},
            {"type": "content_block_stop", "index": index},
        ]
    end = {"stop_reason": stop_reason, "stop_sequence": None}
    events += [
        {"type": "message_delta", "delta": end, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def text(value):
    return [{"type": "text", "text": value}], "end_turn"


def edit(add=(), remove=(), stop="tool_use"):
    tool_input = {"add": list(add), "remove": list(remove)}
    block = {"type": "tool_use", "id": "t1", "name": "edit_bars", "input": tool_input}
    return [block], stop


def fake_client(*replies):
    """A real SDK client whose server gives these replies in order."""
    queue, requests = list(replies), []

    def handle(request):
        requests.append(json.loads(request.content))
        reply = queue.pop(0)
        if isinstance(reply, int):
            error = {"type": "error", "error": {"type": "x", "message": "no"}}
            return httpx2.Response(reply, json=error)
        headers = {"content-type": "text/event-stream"}
        return httpx2.Response(200, headers=headers, text=sse(*reply))

    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handle))
    client = anthropic.Anthropic(api_key="test", http_client=http, max_retries=0)
    return client, requests


def test_chart_description_has_marks_but_no_lyrics(chart):
    description = Session(chart).describe_chart()
    assert "p1 line 1: [Verse 1]" in description
    assert "p1 line 2: |  1:G@62  2:D@92  3:Em@122  x2" in description
    assert "paper" not in description


def test_claude_edits_the_chart(chart):
    client, requests = fake_client(edit(["1", "3", "5+20"]), text("Done, in 4/4."))
    session = Session(chart, client)
    assert list(session.send("Go"))[-1] == "Done, in 4/4."

    assert session.bar_list() == "1 3\n5+20"
    assert session.output_list.read_text() == "1 3\n5+20\n"
    first, second = requests
    assert "song: Paper Boat\n" in first["messages"][0]["content"]
    assert "goes by" not in json.dumps(requests)
    [result] = second["messages"][-1]["content"]
    assert result["content"] == (
        "p1 line 2: | 1:G 2:D | 3:Em\np1 line 4: 4:C 5:G |"
    )


def test_invalid_edit_changes_nothing_and_is_reported(chart):
    client, requests = fake_client(edit(["1", "99"]), text("Sorry"))
    session = Session(chart, client)
    list(session.send("Go"))
    assert session.bars == []
    [result] = requests[1]["messages"][-1]["content"]
    assert result["is_error"] and "no chord 99" in result["content"]


def test_edit_bars_moves_and_rejects_unknown_removal(chart):
    session = Session(chart)
    session.edit_bars(["1", "2"], [])
    session.edit_bars(["3"], ["2"])
    assert session.bar_list() == "1 3"
    with pytest.raises(BarListError):
        session.edit_bars([], ["2"])
    with pytest.raises(BarListError):
        session.edit_bars(["1+9000"], [])
    assert session.bar_list() == "1 3"


def test_claude_is_told_about_hand_edits_only(chart):
    client, requests = fake_client(edit(["1"]), text("a"), text("b"), text("c"))
    session = Session(chart, client)
    list(session.send("one"))
    list(session.send("two"))
    session.set_bar_list("1 4 # mine")
    list(session.send("three"))
    assert requests[2]["messages"][-1]["content"] == "two"
    last = requests[3]["messages"][-1]["content"]
    assert "<current_bar_list>\n1\n4\n</current_bar_list>" in last
    # Earlier messages must be resent unchanged.
    assert requests[3]["messages"][:-2] == requests[2]["messages"]


def test_restarted_conversation_keeps_the_bars(chart):
    client, requests = fake_client(text("a"), text("b"))
    session = Session(chart, client)
    session.set_bar_list("1")
    list(session.send("one"))
    session.restart_conversation()
    list(session.send("two"))
    [message] = requests[1]["messages"]
    assert "<chart>" in message["content"]
    assert "<current_bar_list>\n1\n" in message["content"]


def test_hand_edited_list_can_be_cleared(chart):
    session = Session(chart)
    session.set_bar_list("1 2")
    session.set_bar_list(" # nothing\n")
    assert session.bars == []


@pytest.mark.parametrize("failure", [401, 429, 500, edit(["2"], stop="max_tokens")])
def test_failed_message_can_be_sent_again(chart, failure):
    client, requests = fake_client(edit(["1"]), failure, text("ok"))
    session = Session(chart, client)
    with pytest.raises(ChatError):
        list(session.send("Go"))
    assert session.bar_list() == "1"
    assert list(session.send("Again"))[-1] == "ok"
    [message] = requests[-1]["messages"]
    assert "<chart>" in message["content"]
    assert "<current_bar_list>" in message["content"]


def test_missing_key_is_explained(chart, monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
                 "ANTHROPIC_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HOME", "USERPROFILE", "APPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    with pytest.raises(ChatError, match="No Claude API key"):
        list(Session(chart).send("Go"))


def test_app_shows_reply_and_new_chart(chart):
    session, *details, chat, pages = app.open_chart(str(chart))[:8]
    assert details == ["Paper Boat", "", "", "", ""] and len(pages) == 1
    session._client, _ = fake_client(edit(["1"]), text("Done"), 429)

    updates = list(app.respond("Go", chat, session, *details))
    assert updates[0][0] == ""
    assert updates[-1][1][-1] == {"role": "assistant", "content": "Done"}
    assert "1" in [update[3] for update in updates]

    failed = list(app.respond("More", updates[-1][1], session, *details))[-1]
    assert failed[0] == "More"  # kept for another try
    assert "rate limit" in failed[1][-1]["content"]


def test_tempo_changes_live_in_the_bar_list(chart):
    session = Session(chart)
    session.set_bar_list("1 3=96 3 3+20")
    assert session.bar_list() == "1 3=96 3 3+20"
    assert "| 1:G" in session.edit_bars(["3=120"], ["3+20"])
    assert session.bar_list() == "1 3=120 3"
    session.edit_bars([], ["3=120"])
    assert session.bar_list() == "1 3"


def test_claude_fills_in_empty_details(chart):
    values = {"song": "", "artist": "", "key": "G major", "tempo": "96"}
    tool_input = {**values, "time_signature": "4/4"}
    block = {"type": "tool_use", "id": "t1", "name": "set_details", "input": tool_input}
    client, requests = fake_client(([block], "tool_use"), text("a"), text("b"))
    session, *details, chat, _ = app.open_chart(str(chart))[:8]
    session._client = client
    details[1] = "Me"
    updates = list(app.respond("Go", chat, session, *details))
    filled = ("Paper Boat", "Me", "G major", "96", "4/4")
    assert filled in [update[-5:] for update in updates]
    assert "artist: Me\nkey: (empty)" in requests[0]["messages"][0]["content"]

    list(app.respond("More", [], session, *filled))
    assert requests[2]["messages"][-1]["content"] == "More"
    app.apply_details(session, "Paper Boat", "Me", "D major", "96", "4/4")
    assert session.details.key == "D major"


@pytest.mark.parametrize(
    "name, artist, song",
    [
        ("Don McLean - American Pie - Chords", "Don McLean", "American Pie"),
        ("Soul Sister", "", "Soul Sister"),
        ("Chords", "", "Chords"),
    ],
)
def test_details_from_file_name(name, artist, song):
    details = details_from_name(name)
    assert (details.artist, details.song) == (artist, song)


def test_app_builds():
    app.build_app()
