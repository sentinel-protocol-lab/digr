"""The card's page: what each button sends, and what the user is then told.

The page's own script runs in Node, against a pretend page and a pretend app.
Nobody who uses Digr needs Node; it is only for these tests.
"""

import json
import os
import re
import shutil
import subprocess

import pytest

from digr.tools.confirm_card import PAGE

# Runs the page's script, plays the steps it is given, and prints what the user
# would see and what the page sent to the app after each one.
PRETEND_APP = r"""
const vm = require("node:vm");
const { script, ids, steps, before } = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const elements = {}, listeners = [], timers = [];
let sent = [];
const element = id => ({ id, textContent: "", hidden: false, disabled: false, className: "",
  attributes: {}, clicks: [], style: { setProperty() {} },
  addEventListener(kind, run) { this.clicks.push(run); },
  setAttribute(name, value) { this.attributes[name] = value; },
  before() {}, after() {}, focus() {}, getBoundingClientRect: () => ({ height: 1 }) });
for (const [id, hidden] of Object.entries(ids)) { elements[id] = element(id); elements[id].hidden = hidden; }
const parent = { postMessage: message => sent.push(message) };
const window = { parent, addEventListener: (kind, run) => listeners.push(run) };
vm.runInNewContext(script, { window, console,
  setTimeout: run => timers.push(run),
  ResizeObserver: class { observe() {} },
  document: { getElementById: id => elements[id], documentElement: element("html"),
    body: element("body") } });
const deliver = (data, source = parent) => listeners.forEach(run => run({ data, source }));
const asked = method => sentEver.filter(m => m.method === method).at(-1);
const sentEver = [];
const seen = () => {
  const { go, other, buttons, preview, answer, first, rest, details, title } = elements;
  const now = { go: go.textContent, other: other.textContent, title: !title.hidden,
    buttons: buttons.hidden ? "gone" : go.disabled && other.disabled ? "off"
      : go.disabled || other.disabled ? "mixed" : "on",
    preview: preview.hidden ? null : preview.textContent,
    said: answer.hidden ? "" : `${first.textContent} ${rest.textContent}`.trim(),
    details: answer.hidden || details.hidden ? null : details.textContent, sent };
  sent = [];
  return now;
};
(async () => {
  const shown = [];
  for (const [kind, value, extra] of steps) {
    if (kind === "press") { if (!elements[value].disabled) elements[value].clicks.forEach(run => run()); }
    else if (kind === "time passes") timers.splice(0).forEach(run => run());
    else if (kind === "reply") deliver({ jsonrpc: "2.0", id: asked(value).id, ...extra });
    else if (kind === "tell") deliver({ jsonrpc: "2.0", method: value, params: extra });
    else if (kind === "stranger") deliver({ jsonrpc: "2.0", method: value, params: extra }, {});
    else if (kind === "stranger replies")
      deliver({ jsonrpc: "2.0", id: asked(value).id, ...extra }, {});
    else throw new Error("unknown step " + kind);
    await new Promise(done => setImmediate(done));
    // A card that has just appeared asks what was answered before.
    const asks = sent.find(m => m.method === "tools/call" && !("go_ahead" in m.params.arguments));
    if (asks && before) deliver({ jsonrpc: "2.0", id: asks.id, ...before });
    await new Promise(done => setImmediate(done));
    sentEver.push(...sent);
    shown.push(seen());
  }
  console.log(JSON.stringify(shown));
})();
"""

CARD = {
    "preview": "From /Drums/\n  1. kick.wav", "button": "Move 3 files", "other": "Cancel",
    "code": "abcde", "cancelled": "Cancelled. Nothing was changed.",
}
RESULT = "ui/notifications/tool-result"


def _text(text):
    return {"content": [{"type": "text", "text": text}]}


def _shows(card=CARD):
    return ("tell", RESULT, _text(json.dumps(card)))


def _digr_says(answer):
    return ("reply", "tools/call", {"result": _text(answer)})


WAITING = {"result": _text("waiting")}


@pytest.fixture
def play():
    """Play some steps on the page and return what each one led to."""
    node = shutil.which("node")
    if not node:
        if os.environ.get("CI"):
            pytest.fail("Node is needed to test the card's page")
        pytest.skip("Node isn't installed")
    (script,) = re.findall(r"<script>(.*?)</script>", PAGE, re.S)
    ids = {
        re.search(r'id="(\w+)"', tag)[1]: " hidden" in tag
        for tag in re.findall(r"<\w+ [^>]*id=[^>]*>", PAGE)
    }

    def played(*steps, before=WAITING):
        run = subprocess.run(
            [node, "-e", PRETEND_APP],
            input=json.dumps({"script": script, "ids": ids, "steps": steps, "before": before}),
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    return played


def _calls(step):
    return [m["params"] for m in step["sent"] if m.get("method") == "tools/call"]


def _messages(step):
    return [m["params"]["content"] for m in step["sent"] if m.get("method") == "ui/message"]


def test_the_card_shows_the_preview_and_both_buttons(play):
    (shown,) = play(_shows())

    assert shown["preview"] == CARD["preview"]
    assert (shown["go"], shown["other"], shown["buttons"]) == ("Move 3 files", "Cancel", "on")
    assert shown["said"] == "" and shown["details"] is None


@pytest.mark.parametrize("button, go_ahead", [("go", True), ("other", False)])
def test_each_button_sends_its_own_answer_once(play, button, go_ahead):
    _, pressed, again = play(_shows(), ("press", button), ("press", button))

    assert _calls(pressed) == [
        {"name": "confirm_change", "arguments": {"preview_code": "abcde", "go_ahead": go_ahead}}
    ]
    # Off until Digr replies, and nothing claimed before it does.
    assert pressed["buttons"] == "off" and pressed["said"] == ""
    assert _calls(again) == []


def test_a_saved_yes_shrinks_the_card_and_tells_the_chat(play):
    *_, saved, opened, closed = play(
        _shows(), ("press", "go"), _digr_says("approved"), ("press", "details"), ("press", "details")
    )

    assert saved["said"] == (
        "Your answer is saved: Move 3 files. The result will appear in the chat. "
        'If nothing happens, type "done".'
    )
    assert (saved["buttons"], saved["preview"], saved["title"]) == ("gone", None, False)
    assert saved["details"] == "Show details"
    ((message,),) = _messages(saved)
    assert "Go ahead with preview abcde" in message["text"]
    assert (opened["preview"], opened["details"]) == (CARD["preview"], "Hide details")
    assert (closed["preview"], closed["details"]) == (None, "Show details")
    assert opened["buttons"] == closed["buttons"] == "gone"


@pytest.mark.parametrize("words", ["Cancelled. Nothing was changed.", "Kept. Nothing was changed."])
def test_a_saved_cancel_shrinks_the_card_and_sends_no_message(play, words):
    *_, saved = play(
        _shows({**CARD, "cancelled": words}), ("press", "other"), _digr_says("cancelled")
    )

    assert saved["said"] == words
    assert (saved["buttons"], saved["preview"], saved["details"]) == ("gone", None, "Show details")
    assert _messages(saved) == []


NOT_SAVED = "Your answer wasn't saved, so nothing was changed. Try again."
NO_REPLY = (
    "Digr didn't hear back, so your answer may or may not have been saved. "
    "Press a button again to make sure."
)


@pytest.mark.parametrize(
    "what_happens, said",
    [
        (_digr_says("not saved"), NOT_SAVED),
        (("reply", "tools/call", {"error": {"code": -32000, "message": "timed out"}}), NO_REPLY),
        (("reply", "tools/call", {"result": {"isError": True, **_text("approved")}}), NO_REPLY),
        (_digr_says("something else"), NO_REPLY),
        (("time passes",), NO_REPLY),
    ],
    ids=["not saved", "an error", "a failed call", "an unknown answer", "silence"],
)
def test_without_a_saved_answer_the_buttons_come_back(play, what_happens, said):
    *_, failed, cancel = play(_shows(), ("press", "go"), what_happens, ("press", "other"))

    assert failed["said"] == said
    assert (failed["buttons"], failed["preview"]) == ("on", CARD["preview"])
    assert _messages(failed) == []
    assert [call["arguments"]["go_ahead"] for call in _calls(cancel)] == [False]


def test_a_card_that_cannot_be_used_says_so_and_its_buttons_stay_off(play):
    *_, used, again = play(_shows(), ("press", "go"), _digr_says("unusable"), ("press", "go"))

    assert used["said"] == (
        "This card can't be used any more. Check the chat to see if the change was made, "
        "or ask for a new preview."
    )
    assert used["buttons"] == "off"
    assert _messages(used) == [] and _calls(again) == []


@pytest.mark.parametrize(
    "reply, tries_again",
    [
        ({"error": {"code": -32602, "message": "Invalid params"}}, True),
        ({"error": {"code": -32000, "message": "The user declined"}}, False),
        ({"result": {"isError": True}}, False),
        ({"result": {}}, False),
    ],
    ids=["wrong shape", "declined with an error", "declined", "sent"],
)
def test_the_chat_message_is_sent_again_only_when_its_shape_was_wrong(play, reply, tries_again):
    *_, after = play(
        _shows(), ("press", "go"), _digr_says("approved"), ("reply", "ui/message", reply)
    )

    assert len(_messages(after)) == (1 if tries_again else 0)
    if tries_again:
        assert _messages(after)[0]["type"] == "text"
    assert after["said"].startswith("Your answer is saved")


def test_waiting_for_the_user_to_allow_the_chat_message_never_times_out(play):
    *_, saved, later = play(
        _shows(), ("press", "go"), _digr_says("approved"), ("time passes",)
    )

    assert later["said"] == saved["said"] and later["sent"] == []


def test_nobody_but_the_app_is_listened_to(play):
    fake = _text(json.dumps({**CARD, "preview": "Nothing will be moved"}))
    _, preview, _, answer = play(
        _shows(),
        ("stranger", RESULT, fake),
        ("press", "go"),
        ("stranger replies", "tools/call", {"result": _text("approved")}),
    )

    assert preview["preview"] == CARD["preview"]
    assert answer["said"] == "" and answer["buttons"] == "off"


def test_digrs_error_is_shown_instead_of_a_card(play):
    (shown,) = play(_shows({"error": "No preview is waiting with the code 'abcde'."}))

    assert shown["preview"] == "No preview is waiting with the code 'abcde'."
    assert shown["buttons"] == "gone"


@pytest.mark.parametrize("broken", ["not json", '{"preview": "cut sh', "null", "{}"])
def test_a_broken_card_has_no_buttons_even_after_a_good_one(play, broken):
    first, *_, after = play(
        ("tell", RESULT, _text(broken)), _shows(), ("tell", RESULT, _text(broken))
    )

    for shown in (first, after):
        assert shown["preview"] == "The preview could not be shown here."
        assert shown["buttons"] == "gone"


def test_a_stopped_call_does_not_leave_the_card_waiting(play):
    stopped = ("tell", "ui/notifications/tool-cancelled", {"reason": "stopped"})

    assert play(stopped)[0]["preview"] == "The preview was stopped. Ask for it again."
    assert play(_shows(), stopped)[1]["preview"] == CARD["preview"]


@pytest.mark.parametrize(
    "before, said",
    [
        ("approved", "Your answer is saved: Move 3 files. The result will appear in the chat. "
         'If nothing happens, type "done".'),
        ("cancelled", CARD["cancelled"]),
        ("unusable", "This card can't be used any more. Check the chat to see if the change was "
         "made, or ask for a new preview."),
    ],
)
def test_a_reopened_card_that_was_answered_has_no_buttons(play, before, said):
    """Going back into a chat runs the page again from the start."""
    shown, opened = play(_shows(), ("press", "details"), before={"result": _text(before)})

    (asked,) = _calls(shown)
    assert asked["arguments"] == {"preview_code": "abcde"}
    assert shown["said"] == said
    assert (shown["buttons"], shown["preview"], shown["details"]) == ("gone", None, "Show details")
    # It was told once already; opening the chat must not start anything.
    assert _messages(shown) == []
    assert opened["preview"] == CARD["preview"] and opened["buttons"] == "gone"


def test_a_card_has_no_buttons_until_digr_says_it_is_waiting(play):
    shown, later = play(_shows(), ("time passes",), before=None)

    assert (shown["preview"], shown["buttons"]) == (CARD["preview"], "gone")
    # Digr never replied: the buttons come, and a press is checked by Digr anyway.
    assert later["buttons"] == "on"


@pytest.mark.parametrize(
    "before",
    [
        {"error": {"code": -32000, "message": "no"}},
        {"result": {"isError": True, **_text("approved")}},
        {"result": _text("not saved")},
    ],
    ids=["an error", "a failed call", "busy"],
)
def test_a_card_that_cannot_ask_digr_still_has_its_buttons(play, before):
    (shown,) = play(_shows(), before=before)

    assert shown["buttons"] == "on" and shown["said"] == ""


def test_the_same_card_sent_again_does_not_bring_back_used_buttons(play):
    *_, again, new = play(
        _shows(), ("press", "go"), _digr_says("approved"), _shows(), _shows({**CARD, "code": "fghij"})
    )

    assert again["buttons"] == "gone" and again["said"].startswith("Your answer is saved")
    assert new["buttons"] == "on" and new["said"] == "" and new["preview"] == CARD["preview"]
