# hermes-a2ui-slack

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that renders
[A2UI v1.0](https://a2ui.org/specification/v1.0-a2ui/) surfaces (Google's Agent-to-UI protocol)
as native Slack Block Kit cards in the thread the agent is already talking in, and routes
everything the user does with them back to the same session.

**Why:** an agent that can only reply in text has to ask "reply 1 to approve, 2 to hold". With
A2UI it describes a UI (cards, forms, tabs, dialogs) as JSON, and this plugin turns it into Slack
blocks. The user clicks; the agent gets a structured `action` event with the form values.
Validation, tab switching and dependent text run inside Slack without a round trip.

## Demo

`examples/` holds two surfaces, the Block Kit JSON they render to, and Block Kit Builder links
(`examples/builder_urls.md`), so you can preview them without installing anything:

- **Deploy approval** (`deploy_approval.a2ui.json`): a release summary, an optional note and
  *Approve* / *Hold* buttons. *Approve* sends the agent
  `[A2UI action] surface=deploy_approval_42 action=approve context={"releaseId":"rel_42","note":"…"}`
  and freezes the card with "✅ @user → Approve · sent to the agent" until the agent updates it.
- **Team dinner RSVP** (`dinner_rsvp.a2ui.json`): text, number, radio, checkbox, date and
  checkbox inputs. *Submit* sends every value (and the whole data model: `sendDataModel: true`).

## Install

```bash
hermes plugins install kimjisub/hermes-a2ui-slack
hermes plugins enable a2ui-slack
```

Button presses, modal submits and agent function calls reach the agent through
`ctx.inject_message`, a host API Hermes keeps off for every plugin until you allow it:

```yaml
# config.yaml
plugins:
  entries:
    a2ui-slack:
      allow_gateway_injection: true
```

Without it cards still render, but a press tells the clicker "Could not deliver this to the
agent" and the card stays answerable. The setting is read on every call (no restart). The tools
appear in new sessions after the plugin is enabled.

Tools (toolset `a2ui`): `a2ui_render(messages, progressive?)` and `a2ui_capabilities()`.

## How it works

- **Envelopes in, Slack writes out.** `a2ui_render` applies A2UI envelopes in order to this
  conversation's surfaces, renders each touched surface once (envelopes in one call are
  coalesced) and posts or edits its message. Cards only ever go to the current channel and
  thread. `progressive: true` renders after every envelope so a card visibly builds up.
- **Renderer** (`renderer.py`, `functions.py`): pure functions from components + data model to
  Block Kit. Every binding is evaluated with the v1.0 rules and the full basic-catalog function
  set; Slack limits are enforced by degrading, never by failing.
- **State** in `<HERMES_HOME>/cache/a2ui-slack/surfaces.json`: per surface the message, components,
  data model, UI state (active tabs, check errors, RPC status) and requester. Keys include a hash
  of the session key, so one thread can never touch another thread's card. Entries expire after
  14 days.
- **Interactions** (action ids prefixed `a2ui:`) are acked within 3 s and checked against the
  user who created the card. A button press folds the card's input values into the data model,
  runs `@checks`, and injects into the same session:

  ```
  [A2UI action] surface=<id> action=<name> context=<json>
  component=<id> by=<@U…> at=<ISO time>
  dataModel=<json>      # only with sendDataModel: true
  ```

  The card then freezes, so a double click cannot start two turns; the agent's next update
  unfreezes it. Tabs, live inputs and modal opens are handled locally with no agent turn.
- **Errors** go back as A2UI renderer `error` messages: in the tool result while the agent's turn
  is open, or injected as `[A2UI error] {...}` after a click.

## A2UI v1.0 coverage

| Spec item | Status | Notes |
|---|---|---|
| `createSurface` (inline `components` / `dataModel`, `sendDataModel`) | Full | Duplicate id → `INTEGRITY_ERROR`; delete + create in one call rebuilds the card in place |
| `updateComponents` / `updateDataModel` / `deleteSurface` | Full | Same message edited; delete strikes the card through |
| `callRendererFunction` → `rendererFunctionResponse` | Full | Validated against catalog definitions (`catalogId`, `allowedCallers`, `requiresUserActivation`, args); the data model is captured at the call's place in the stream. Basic-catalog functions are `rendererOnly`, so agents can call only the Slack catalog's `notify`, `copyText`, `getDataModel` |
| `callAgentFunction` ← `agentFunctionResponse` | Full | Functions no catalog implements locally go to the agent from bindings, `@checks` and Button `functionCall`s. Sent in the tool result, or injected as `[A2UI callAgentFunction]`. Identical calls are shared; pending values show "…", pending checks block the press; a failed binding resolves to null and is reported as `EXPRESSION_ERROR` |
| Renderer → agent `error` | Full | `VALIDATION_FAILED` (JSON pointer paths), `INTEGRITY_ERROR`, `CATALOG_NOT_FOUND`, `UNALLOWED_PARENT` / `UNALLOWED_CHILD`, `EXPRESSION_ERROR`, `INVALID_FUNCTION_CALL`, `EXECUTION_ERROR` |
| Capabilities | Full | `a2ui_capabilities` returns `a2uiRendererCapabilities` (`supportedCatalogIds` + the Slack catalog inline). There is no transport handshake, so the agent asks with a tool call instead |
| Catalog resolution, per-component `@catalogId` / per-call `catalogId` | Full | Basic + Slack catalogs can be mixed. Unknown catalogs → `CATALOG_NOT_FOUND`, and basic-named components still render (lenient). A surface without `catalogId` uses the basic catalog (lenient; a strict renderer would fail) |
| Basic functions (`required`, `regex`, `length`, `numeric`, `email`, `formatString`, `formatNumber`, `formatCurrency`, `formatDate`, `pluralize`, `openUrl`, `and`, `or`, `not`, `@index`) | Full | Passes all 105 `evaluate_function` and 92 expression-parser cases of the A2UI conformance suite. Formatting is English only (no locale data) |
| `@checks` | Full | On button press: the button's checks and the checks of the inputs its action sends. Failures appear inline under each field plus an ephemeral summary; nothing is sent. In modals, `response_action: errors`. Slack can't disable buttons (see limits) |
| `@accessibility` | Partial | `label` → `accessibility_label` / `alt_text` / fallback text; `description` → input `hint` / alt text; `hidden` → left out of the fallback text. `live` has no Slack equivalent |
| `@metadata` / extensions | Full | `@metadata.extensions.slack`: `color`, `embed`, `inputType` |
| Text, Column, List (+ templates), Row, Card, Divider, Icon, Image | Full | Block markdown → `markdown` block; Card + `slack.color` at the end → colour-bar attachment; Row of images → gallery |
| Button | Full | Variants map to primary / default; borderless buttons in crowded rows fold into an overflow menu; `openUrl` → link button |
| TextField | Partial | shortText / longText / number / email / url / rich text map to native inputs; `obscured` is not masked (no Slack password input) |
| CheckBox, ChoicePicker, Slider, DateTimeInput | Partial | Native checkboxes / radio / selects / number / date-time pickers. Slider is a number input; `min`/`max` of DateTimeInput are not enforced by the picker; `chips` display style is a regular widget |
| Tabs | Full | Real tab bar (buttons, a select beyond 5 tabs); switching re-renders locally |
| Modal | Full | Trigger opens a real Slack modal; content inputs, tabs, buttons and live updates work inside it. A modal nested in a modal is shown inline |
| Video / AudioPlayer | Partial | Native `video` block only for embeddable URLs (`slack.embed`); otherwise a link (with poster thumbnail). Audio is always a link |
| Two-way binding / reactivity | Partial | Inputs read by other components re-render on change (`dispatch_action`, throttled): selections immediately, text and number inputs on Enter. Inputs nothing depends on report their values with the next button press |
| Streaming / progressive rendering | Partial | Each call is a frame; edits are throttled to one per second per card; `progressive` renders per envelope. Tool calls are atomic, so there is no token-level streaming |
| Custom catalogs supplied by the agent (inline catalogs) | None | Only the two built-in catalogs are registered (spec: inline catalogs flow renderer → agent) |
| `weight`, `justify`, `align`, Image `fit` / size variants | None | Block Kit has no flex layout or image sizing |

## Slack limits

Things Slack's platform cannot do, and what the plugin does instead:

| A2UI expects | Slack reality (reason) | What happens |
|---|---|---|
| Buttons whose checks fail are disabled | Block Kit buttons have no disabled state | The press is intercepted, nothing is sent, and the failures appear inline |
| Inputs bind two-way on every keystroke | Message inputs send nothing while typing; `dispatch_action` on text inputs only fires on Enter (or per character, which would rate-limit) | Values are read on button press; dependent components refresh on Enter / selection |
| `obscured` text fields | No password input element exists | Shown as a normal field labelled "not masked in Slack" |
| Row / Column layout, `weight`, `justify`, `align` | Blocks stack vertically; only fields, context and actions sit side by side | Rows become fields, context, action rows or galleries; layout hints are ignored |
| Image sizing (`fit`, feature variants) | Image blocks are full width; context images are tiny | Icon/avatar → context image, everything else → image block |
| Arbitrary video | `video` blocks need the app's unfurl domains plus the `links.embed:write` scope | Video block only with `slack.embed: true`; otherwise a link |
| Audio playback | No audio element | A link |
| `copyText` to the clipboard | No clipboard API | The text is shown in a code block (one-click copy in Slack) |
| `openUrl` from the agent | The agent has no user gesture (`requiresUserActivation`), and Slack can only open URLs from a button the user clicks | Agent calls are rejected per spec; `openUrl` actions become link buttons |
| Unlimited content | 50 blocks per message (100 per modal), 3000 chars per section, 12,000 markdown chars per message, 75-char button labels, 25 elements per actions block, 100 select options, one table per message (100 rows × 20 columns), modal titles and buttons ≤ 24 chars | Content is trimmed or split, buttons and inputs are kept first, and a note is added |
| Same layout on edit | `chat.update` may keep what the user already typed into an input with the same `block_id` | New initial values from the agent can appear only after the field is cleared |
| Colour bar anywhere | Attachments always render below the blocks | Only trailing coloured Cards become attachments |
| Rich blocks everywhere | Some workspaces or clients reject `markdown`, `table`, `video` blocks or attachments (`invalid_blocks`) | The card is re-rendered once without them and stays conservative |
| Interactions from anyone | Everyone in the channel sees the card | Only the requester (and chat admins, when Hermes exposes its approval policy) can press buttons or submit modals; anyone may switch tabs |
| Accessibility `live` regions | No ARIA-live equivalent | Ignored |
| Message edits at stream speed | About one `chat.update` per second per message | Throttled and coalesced |

## Limitations

- **Private Hermes internals, isolated in `_compat.py`**, both waiting for an upstream public seam:
  - `SlackAdapter._get_client` picks the right workspace client in multi-workspace installs. Without
    it the plugin uses the documented `app.client` (primary workspace).
  - `gateway.approval_actor.may_answer` lets chat admins and configured approvers answer a card, as
    for Hermes' own approval prompts. Without it only the requester can answer.
- Cards are posted with the Slack client directly, not through the adapter's send path (it takes
  text, not raw blocks), so the transcript records the tool call but not the card, and
  `reply_in_thread: false` does not apply.
- A card stays frozen after a press until the agent updates or deletes it.
- At most 300 components per surface, 100 KB per call, 10 pending agent calls per render.
- **Disclosure:** the plugin calls only the Slack Web API through Hermes' Slack connection,
  stores surface state in the Hermes home directory, and runs no background processes beyond the
  gateway's event loop.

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

`_vendor/` (the A2UI regex-dialect and expression parsers), `catalogs/basic_catalog_v1_0.json` and
`tests/conformance/` come from the [A2UI project](https://github.com/a2ui-project/a2ui),
Copyright 2024 Google LLC, Apache License 2.0 (`_vendor/LICENSE-APACHE-2.0`).
