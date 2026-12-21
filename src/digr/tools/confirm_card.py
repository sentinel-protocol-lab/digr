"""The confirmation card: the preview in the chat, with a button only the user can press.

Two tools. ``show_confirmation_card`` is the assistant's: it shows the card for
a preview Digr has already made. ``confirm_change`` is the card's own, marked so
the app never offers it to the assistant. It records the user's answer and
nothing else: the assistant's next call does the work, once the answer is there.

Digr can't tell who sent a call, so the whole arrangement rests on the app
keeping ``confirm_change`` to the card, as the MCP Apps specification requires.
"""

from mcp.server.apps import Apps, client_supports_apps
from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, TextContent

from . import _rename_log, _shared, _updates

CARD = "ui://digr/confirm.html"


class ConfirmCard(Apps):
    """The card's tools and page, and a note on each tool call: whether its app
    shows cards, and what the call printed. The update notice is added here too,
    as the one place every reply passes through."""

    async def intercept_tool_call(self, params, ctx, call_next):
        call = _shared.ToolCall(shows_cards=client_supports_apps(ctx))
        token = _shared.current_call.set(call)
        try:
            result = await call_next(ctx)
        finally:
            _shared.current_call.reset(token)
        if call.preview_code and isinstance(result, CallToolResult):
            printed = "".join(c.text for c in result.content if isinstance(c, TextContent))
            _shared.keep_card_text(call, printed)
        # After the card's text is kept, so a card can never show the notice.
        _updates.add_notice(params.name, result)
        return result


async def show_confirmation_card(preview_code: str, ctx: Context) -> dict[str, str]:
    """Show the user a preview as a card with buttons, so they can approve or cancel it.

    preview_code: the code a move, rename or undo preview printed. Then stop and wait:
    the user's press on the card is the only yes that counts, and you can't press it.
    """
    code = preview_code.strip().lower()
    if not client_supports_apps(ctx):
        return {
            "error": "This app doesn't show cards. Show the user the preview and ask for "
            "their go-ahead instead."
        }
    preview = _shared.get_preview(code)
    if preview is None or not preview.text:
        return {"error": f"No preview is waiting with the code '{code}'. Make a new preview."}
    try:
        answer = _rename_log.wait_for_answer(code, preview.promise)
    except (_rename_log.HistoryError, OSError) as e:
        return {
            "error": f"The card could not be shown, because {e}. Check that Digr's settings "
            "folder can be written to."
        }
    if answer != _rename_log.WAITING:
        return {"error": f"The user has already {answer} this preview. Its card can't be shown again."}
    kept = "Cancelled" if preview.other == "Cancel" else "Kept"
    return {
        "preview": preview.text,
        "button": preview.button,
        "other": preview.other,
        "code": code,
        "cancelled": f"{kept}. Nothing was changed.",
        "note": "The user sees this as a card. Wait for their press before you go on.",
    }


async def confirm_change(preview_code: str, ctx: Context, go_ahead: bool | None = None) -> str:
    """The card's own buttons. Not for the assistant.

    Without go_ahead nothing is answered: the card asks what was answered before.
    """
    if not client_supports_apps(ctx):
        return "unusable"
    code = preview_code.strip().lower()
    try:
        if go_ahead is None:
            return _rename_log.saved_answer(code) or "unusable"
        saved = _rename_log.answer_card(code, go_ahead)
    except (_rename_log.HistoryError, OSError):
        return "not saved"
    if not saved:
        return "unusable"
    return _rename_log.APPROVED if go_ahead else _rename_log.CANCELLED


# Self-contained on purpose: the page loads nothing from the internet.
# Everything Digr sends is put in as plain text, never as HTML, so a file's
# name can't change the card.
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Digr</title><style>
:root { color-scheme: light dark; }
body { margin: 0; padding: 16px; font: 14px/1.55 var(--font-sans, system-ui, sans-serif);
  color: var(--color-text-primary, light-dark(#171717, #fafafa)); }
h1 { margin: 0 0 12px; font-size: 15px; font-weight: 500; }
#preview { margin: 0; padding: 12px 14px; max-height: 440px; overflow: auto; font: inherit;
  white-space: pre-wrap; overflow-wrap: anywhere; border-radius: 8px;
  border: 1px solid var(--color-border-primary, light-dark(#d4d4d4, #525252)); }
#buttons { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
button { font: inherit; padding: 8px 14px; border-radius: 8px; cursor: pointer;
  color: inherit; background: transparent;
  border: 1px solid var(--color-border-primary, light-dark(#a3a3a3, #737373)); }
#go { color: var(--color-text-inverse, light-dark(#fff, #171717)); border-color: transparent;
  background: var(--color-background-inverse, light-dark(#171717, #fafafa)); }
button:focus-visible { outline: 2px solid var(--color-ring-primary, #3b82f6); outline-offset: 2px; }
button:disabled { opacity: .5; cursor: default; }
#answer { margin: 12px 0 0; }
#first { font-weight: 500; }
#details { padding: 0; border: 0; text-decoration: underline; }
.answered #answer { margin: 0; }
.answered #preview { margin-top: 12px; }
[hidden] { display: none !important; }
</style></head><body>
<h1 id="title">Digr</h1>
<pre id="preview" tabindex="0" aria-label="Preview">Waiting for the preview...</pre>
<div id="buttons" hidden>
  <button id="go" type="button"></button><button id="other" type="button"></button>
</div>
<p id="answer" role="status" hidden><strong id="first"></strong> <span id="rest"></span>
  <button id="details" type="button" hidden></button></p>
<script>
const el = id => document.getElementById(id);
const root = document.documentElement;
const waiting = new Map();
let nextId = 1, card = null, answered = "";

const post = message => window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
const ask = (method, params) => new Promise((resolve, reject) => {
  const id = nextId++;
  waiting.set(id, { resolve, reject });
  post({ id, method, params });
});
// Digr answers at once, or within 5 seconds when its other copy is busy.
const DIGR_ANSWERS_WITHIN = 20000;
const askDigr = (code, answer) => Promise.race([
  ask("tools/call", { name: "confirm_change", arguments: { preview_code: code, ...answer } }),
  new Promise((_, reject) => setTimeout(() => reject(new Error("no reply")), DIGR_ANSWERS_WITHIN)),
]).then(reply => reply.isError ? "no reply" : textOf(reply)).catch(() => "no reply");
const textOf = result => (result.content || []).map(part => part.text || "").join("");
const lock = locked => { el("go").disabled = el("other").disabled = locked; };
function say(first, rest) {
  el("first").textContent = first;
  el("rest").textContent = rest;
  el("answer").hidden = !first && !rest;
}

function open(isOpen) {
  el("preview").hidden = !isOpen;
  el("details").textContent = isOpen ? "Hide details" : "Show details";
  el("details").setAttribute("aria-expanded", String(isOpen));
}

// Once the answer is saved, the card is one line, with the preview behind a button.
function shrink(first, rest) {
  answered = card.code;
  say(first, rest);
  el("title").hidden = el("buttons").hidden = true;
  el("details").hidden = false;
  el("preview").before(el("answer"));
  document.body.className = "answered";
  open(false);
}

const USED = "This card can't be used any more. Check the chat to see if the change was made, "
  + "or ask for a new preview.";

// Shrinks the card when this is a saved answer, and says whether it was one.
function settled(answer) {
  if (answer === "approved") {
    shrink(`Your answer is saved: ${card.button}.`,
      'The result will appear in the chat. If nothing happens, type "done".');
  } else if (answer === "cancelled") {
    const end = card.cancelled.indexOf(".") + 1;
    shrink(card.cancelled.slice(0, end), card.cancelled.slice(end).trim());
  } else return false;
  return true;
}

async function show(result) {
  let given = null;
  try { given = JSON.parse(textOf(result)); } catch {}
  // The same preview sent again must not bring back buttons already used.
  if (given && given.code && given.code === answered) return;
  card = given && given.code && given.preview && given.button ? given : null;
  answered = "";
  document.body.className = "";
  say("", "");
  el("title").hidden = el("preview").hidden = false;
  el("details").hidden = true;
  el("buttons").after(el("answer"));
  el("buttons").hidden = true;
  lock(false);
  if (!card) {
    el("preview").textContent = (given && given.error) || "The preview could not be shown here.";
    return;
  }
  el("preview").textContent = card.preview;
  el("go").textContent = card.button;
  el("other").textContent = card.other;
  // An app that opens a chat again runs the page from the start with the reply
  // it had then, so only Digr knows whether the buttons have been used.
  const shown = card;
  const answer = await askDigr(card.code, {});
  if (card !== shown || settled(answer)) return;
  if (answer === "unusable") shrink("", USED);
  else el("buttons").hidden = false;
}

async function press(goAhead) {
  if (!card) return;
  const pressed = card;
  lock(true);
  say("", "");
  const answer = await askDigr(card.code, { go_ahead: goAhead });
  if (card !== pressed) return;
  if (settled(answer)) {
    if (answer === "approved")
      tellTheChat(`I pressed "${card.button}" on the Digr card. Go ahead with preview ${card.code}.`);
  } else if (answer === "unusable") {
    say("", USED);
  } else {
    say("", answer === "not saved"
      ? "Your answer wasn't saved, so nothing was changed. Try again."
      : "Digr didn't hear back, so your answer may or may not have been saved. "
        + "Press a button again to make sure.");
    lock(false);
  }
}

// Only a nudge to carry on: the yes is already saved. Apps differ on whether
// the content is a list or a single part, so the second is tried when the first
// is the wrong shape. Never after another error: that can be the user saying no
// to the app's own question, which would then be asked twice.
const WRONG_SHAPE = -32602;
async function tellTheChat(text) {
  const part = { type: "text", text };
  try { await ask("ui/message", { role: "user", content: [part] }); }
  catch (error) {
    if (error.code === WRONG_SHAPE)
      ask("ui/message", { role: "user", content: part }).catch(() => {});
  }
}

function dress(context) {
  if (!context) return;
  if (context.theme) root.style.colorScheme = context.theme;
  const colours = (context.styles && context.styles.variables) || {};
  for (const [name, value] of Object.entries(colours))
    if (name.startsWith("--") && value) root.style.setProperty(name, value);
}

window.addEventListener("message", event => {
  const m = event.data;
  if (event.source !== window.parent || !m || m.jsonrpc !== "2.0") return;
  if (m.method === "ui/notifications/tool-result") show(m.params);
  else if (m.method === "ui/notifications/tool-cancelled" && !card)
    el("preview").textContent = "The preview was stopped. Ask for it again.";
  else if (m.method === "ui/notifications/host-context-changed") dress(m.params);
  else if (m.method === "ui/resource-teardown" || m.method === "ping") post({ id: m.id, result: {} });
  else if (!m.method && waiting.has(m.id)) {
    const { resolve, reject } = waiting.get(m.id);
    waiting.delete(m.id);
    m.error ? reject(m.error) : resolve(m.result);
  }
});
el("go").addEventListener("click", () => press(true));
el("other").addEventListener("click", () => press(false));
el("details").addEventListener("click", () => open(el("preview").hidden));

ask("ui/initialize", { protocolVersion: "2026-01-26",
  appInfo: { name: "digr", version: "1.0.0" }, appCapabilities: {} }).then(result => {
  dress(result.hostContext);
  post({ method: "ui/notifications/initialized" });
  new ResizeObserver(() => post({ method: "ui/notifications/size-changed", params: {
    width: root.scrollWidth, height: Math.ceil(document.body.getBoundingClientRect().height) } }))
    .observe(document.body);
}).catch(() => { el("preview").textContent = "The card could not start in this app."; });
</script></body></html>
"""


def confirm_card() -> ConfirmCard:
    """The card's tools and page, ready to hand to the server."""
    card = ConfirmCard()
    card.tool(resource_uri=CARD)(show_confirmation_card)
    card.tool(resource_uri=CARD, visibility=["app"])(confirm_change)
    card.add_html_resource(CARD, PAGE, title="Digr")
    return card
