# hermes-a2ui-slack

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that renders
[A2UI v1.0](https://a2ui.org/specification/v1.0-a2ui/) surfaces (Google's Agent-to-UI protocol)
as interactive Slack Block Kit cards, in the thread the agent is already talking in, and sends
button presses back to the same session as the next user turn.

**Why:** an agent that can only reply in text has to ask "reply 1 to approve, 2 to hold". With
A2UI it describes a small UI (a card, a form, buttons) as JSON, and this plugin turns it into a
native Slack card. The user clicks; the agent gets a structured `action` event with the form
values.

## Demo

`examples/` holds two surfaces, their rendered Block Kit JSON, and Block Kit Builder links
(`examples/builder_urls.md`) so you can see them without installing anything:

- **Deploy approval** (`deploy_approval.a2ui.json`): a card with the release summary, an optional
  note field and *Approve* / *Hold* buttons. Pressing *Approve* sends the agent
  `[A2UI action] surface=deploy_approval_42 action=approve context={"releaseId":"rel_42","note":"…"}`
  and freezes the card with "✅ @user → Approve · sent to the agent" until the agent updates it.
- **Team dinner RSVP** (`dinner_rsvp.a2ui.json`): a form with a text field, a number field, radio
  buttons, checkboxes, a date picker and a checkbox. *Submit* sends every field value in the
  action context (and the full data model, because the surface sets `sendDataModel: true`).

## Install

```bash
hermes plugins install kimjisub/hermes-a2ui-slack
hermes plugins enable a2ui-slack
```

Button presses reach the agent through `ctx.inject_message`, a host API Hermes keeps off for every
plugin until you allow it in `config.yaml`:

```yaml
plugins:
  entries:
    a2ui-slack:
      allow_gateway_injection: true
```

Without it, cards still render, but a press shows the clicker "Could not deliver this to the
agent" and the card stays answerable. The setting is read on every call, so no restart is needed.
The `a2ui_render` tool appears in new sessions after the plugin is enabled.

## How it works

- **Tool `a2ui_render(messages=[...])`** (toolset `a2ui`) applies A2UI envelopes in order:
  `createSurface`, `updateComponents`, `updateDataModel`, `deleteSurface`. Cards are only ever
  posted to the current session's channel and thread; there is no channel argument.
- **Renderer** (`renderer.py`) is pure: components + data model in, Block Kit blocks + fallback
  text out. It resolves `@path` bindings (including relative paths in list templates) and
  `formatString`, and degrades instead of failing when Slack limits are hit (50 blocks, 3000-char
  sections, 150-char headers, 75-char button labels, 25 elements per actions block, 100 select
  options), keeping buttons and inputs last to go.
- **State** lives in `<HERMES_HOME>/cache/a2ui-slack/surfaces.json`: per surface the channel,
  thread, message `ts`, components, data model and requester. Keys include a hash of the session
  key, so one thread can never update another thread's card. Entries expire after 14 days.
- **Clicks** (action ids prefixed `a2ui:`) are acked within 3 seconds, checked against the user who
  created the card, folded into the data model with the card's input values, and injected into
  the same session:

  ```
  [A2UI action] surface=<id> action=<name> context=<json>
  component=<id> by=<@U…> at=<ISO time>
  dataModel=<json>      # only with sendDataModel: true
  ```

  The card then freezes (no buttons, "sent to the agent" footer) so a double click cannot start
  two turns. Any update from the agent makes it answerable again.

## Supported A2UI subset

| Area | Status |
|---|---|
| Messages | `createSurface` (inline `components` / `dataModel`), `updateComponents`, `updateDataModel`, `deleteSurface` |
| Components | Text, Column, Row, List, Card, Divider, Image, Icon, Button, TextField, CheckBox, ChoicePicker, Slider, DateTimeInput; Tabs and Modal (flattened); Video and AudioPlayer (as links) |
| Bindings | `@path` (absolute and relative), list templates, `formatString`, `formatNumber`, `formatCurrency`, `pluralize`, `and` / `or` / `not`, `required`, `@index` |
| Actions | `event` (sent to the agent), `functionCall: openUrl` (link button) |
| v0.8 inputs | `usageHint`, `MultipleChoice`, `literalString`, `explicitList`, templates (accepted for robustness) |

### Not supported

- `callRendererFunction` / `callAgentFunction` RPC and their responses
- `@checks` validation
- `formatDate` (the value is shown as-is)
- custom catalogs and per-component `@catalogId` mixing
- capability exchange (renderer capabilities are not advertised)
- renderer → agent `error` reporting
- `@accessibility`
- streaming / progressive rendering
- `Tabs` and `Modal` are flattened into the card; `Video` and `AudioPlayer` become links
- input values are only read when a button is pressed

### Slack-inherent limits

- Input blocks in messages send no event when edited; values arrive with the next button press.
- `CheckBox` sits in an actions block (an input block would print its label twice), so toggling
  sends an event that the plugin acks and ignores.
- `obscured` text fields are not masked; Slack has no password input.
- Images must be public `http(s)` URLs.
- After `chat.update` with the same `block_id`s, Slack clients may keep what the user typed, so
  a new initial value from the agent may not show until the input is cleared.

## Limitations

- **Private Hermes internals, isolated in `_compat.py`.** Both need an upstream public seam:
  - `SlackAdapter._get_client` picks the right workspace client in multi-workspace installs. If it
    is missing the plugin uses the documented `app.client` (primary workspace).
  - `gateway.approval_actor.may_answer` lets chat admins and configured approvers answer a card,
    as for Hermes' own approval prompts. If it is missing only the requester can answer.
- Cards are posted with `chat.postMessage` directly, not through the adapter's send path, so the
  transcript records the tool call but not the card, and the adapter's thread tracking and
  `reply_in_thread: false` do not apply (cards always go to the session's thread).
- A card stays frozen after a press until the agent updates or deletes it.
- At most 300 components per surface and 100 KB per call.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install "pytest>=8,<10"
python -m pytest -q tests          # no Hermes install needed
python examples/build_examples.py  # regenerate golden fixtures after renderer changes
hermes plugins validate . --install-deps
```

## License

MIT © 2026 Jisub Kim. See [LICENSE](LICENSE).
