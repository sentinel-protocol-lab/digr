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

from . import _rename_log, _shared

CARD = "ui://digr/confirm.html"


class ConfirmCard(Apps):
    """The card's tools and page, and a note on each tool call: whether its app
    shows cards, and what the call printed."""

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


async def confirm_change(preview_code: str, go_ahead: bool, ctx: Context) -> str:
    """The card's own buttons. Not for the assistant."""
    if not client_supports_apps(ctx):
        return "unusable"
    try:
        saved = _rename_log.answer_card(preview_code.strip().lower(), go_ahead)
    except (_rename_log.HistoryError, OSError):
        return "not saved"
    if not saved:
        return "unusable"
    return _rename_log.APPROVED if go_ahead else _rename_log.CANCELLED


# Self-contained on purpose: Digr makes no internet connections, so the page
# loads nothing. Everything Digr sends is put in as plain text, never as HTML,
# so a file's name can't change the card.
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
[hidden] { display: none !important; }
</style></head><body>
<h1>Digr</h1>
<pre id="preview" tabindex="0" aria-label="Preview">Waiting for the preview...</pre>
<div id="buttons" hidden>
  <button id="go" type="button"></button><button id="other" type="button"></button>
</div>
<p id="answer" role="status" hidden></p>
<script>
const el = id => document.getElementById(id);
const root = document.documentElement;
const waiting = new Map();
let nextId = 1, card = null;

const post = message => window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
const ask = (method, params) => new Promise((resolve, reject) => {
  const id = nextId++;
  waiting.set(id, { resolve, reject });
  post({ id, method, params });
});
const textOf = result => (result.content || []).map(part => part.text || "").join("");
const say = text => { el("answer").textContent = text; el("answer").hidden = !text; };
const lock = locked => { el("go").disabled = el("other").disabled = locked; };

function show(result) {
  try { card = JSON.parse(textOf(result)); } catch { card = null; }
  if (!card || !card.code || !card.preview || !card.button) {
    el("preview").textContent = (card && card.error) || "The preview could not be shown here.";
    card = null;
    return;
  }
  el("preview").textContent = card.preview;
  el("go").textContent = card.button;
  el("other").textContent = card.other;
  el("buttons").hidden = false;
}

async function press(goAhead) {
  if (!card) return;
  lock(true);
  say("");
  let answer = "not saved";
  try {
    const reply = await ask("tools/call", { name: "confirm_change",
      arguments: { preview_code: card.code, go_ahead: goAhead } });
    if (!reply.isError) answer = textOf(reply);
  } catch {}
  if (answer === "approved") {
    say('Approved. The result will appear in the chat. If nothing happens, type "done".');
    tellTheChat(`I pressed "${card.button}" on the Digr card. Go ahead with preview ${card.code}.`);
  } else if (answer === "cancelled") {
    say(card.cancelled);
  } else if (answer === "unusable") {
    say("This card can't be used any more. Ask for a new preview.");
  } else {
    say("Your answer wasn't saved, so nothing was changed. Try again.");
    lock(false);
  }
}

// Only a nudge to carry on: the yes is already saved. Apps differ on whether
// the content is a list or a single part, so the second is tried if the first
// is turned down.
async function tellTheChat(text) {
  const part = { type: "text", text };
  try { await ask("ui/message", { role: "user", content: [part] }); }
  catch { ask("ui/message", { role: "user", content: part }).catch(() => {}); }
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
  else if (m.method === "ui/notifications/host-context-changed") dress(m.params);
  else if (m.method === "ui/resource-teardown" || m.method === "ping") post({ id: m.id, result: {} });
  else if (!m.method && waiting.has(m.id)) {
    const { resolve, reject } = waiting.get(m.id);
    waiting.delete(m.id);
    m.error ? reject(new Error(m.error.message)) : resolve(m.result);
  }
});
el("go").addEventListener("click", () => press(true));
el("other").addEventListener("click", () => press(false));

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
