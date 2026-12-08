# hermes-a2ui-slack

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that renders
[A2UI v1.0](https://a2ui.org/specification/v1.0-a2ui/) surfaces (the Agent-to-UI protocol) as
native Slack Block Kit in the thread the agent is already talking in, and routes everything the
user does with them back to the same session.

[한국어 README](README.ko.md)

**Why:** an agent that can only reply in text has to ask "reply 1 to approve, 2 to hold". With
A2UI it describes a UI as JSON (cards, forms, data tables, charts, live plans, dialogs) and this
plugin turns it into Slack blocks. The user clicks; the agent gets a structured `action` event
with the form values as its next user turn.

The rendering, surface state and interaction handling live in the framework-agnostic library
[a2ui-blockkit](https://github.com/kimjisub/a2ui-blockkit); this repository is the Hermes
adapter (about 300 lines). The library's README has the full
[Block Kit coverage matrix](https://github.com/kimjisub/a2ui-blockkit#block-kit-coverage).

## Install

```bash
hermes plugins install kimjisub/hermes-a2ui-slack
# a2ui-blockkit is not on PyPI; Hermes' package manager skips direct-URL requirements, so install
# the pinned commit from pyproject.toml into Hermes' Python environment:
uv pip install --python <hermes venv python> \
  "a2ui-blockkit @ git+https://github.com/kimjisub/a2ui-blockkit@<sha from pyproject.toml>"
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
      settings:
        agent_guidance: true   # default; see "Getting the agent to use it"
```

Without injection, cards still render, but a press tells the clicker "Could not deliver this to
the agent" and the card stays answerable. The tools and the guidance appear in new sessions after
the plugin is enabled.

Tools (toolset `a2ui`): `a2ui_render(messages, progressive?)` and `a2ui_capabilities()`.

## Getting the agent to use it

Two things decide whether a model sends a card instead of text: it must know the tool exists
and when a card is the better answer, and it must be able to reach the tool. The plugin handles
both through public Hermes plugin APIs.

**Guidance in the system prompt.** With `settings.agent_guidance: true` (the default) the plugin
registers a system prompt section, `a2ui-slack.cards`, through
`ctx.register_system_prompt_section` (Hermes'
[cache-safe system prompt sections](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/hooks.md)).
Hermes renders it once per new session and freezes it, so the prompt cache is unaffected. The
section is the library's compact guide (`agent_guidance(compact=True)`, about 2,400 characters
plus a tool-search note; Hermes caps a section at 4,000): when to send a card (choices and
approvals, multi-field input, comparisons, tables and charts, multi-step progress, alerts), when
to answer in text, the envelope shape and the Slack components. It is added to Slack sessions
only; other platforms get nothing. The full guide with recipes comes back from
`a2ui_capabilities`.

To turn it off: `plugins.entries.a2ui-slack.settings.agent_guidance: false` (new sessions). Hermes
versions without `register_system_prompt_section` skip it silently.

**Tool search.** When Hermes' tool search is active (`tools.tool_search.enabled`, default `auto`),
every plugin tool is deferred behind `tool_search` / `tool_describe` / `tool_call`: Hermes treats
a plugin toolset as never "direct" (`is_deferrable_tool_name` in `tools/deferral.py`), and there is
no per-plugin opt-out. The plugin therefore:

- ends the guidance section with how to reach a deferred tool: `tool_call` with name `a2ui_render`
  and `{"messages": [...]}`, or `tool_search("slack card")`;
- starts the tool description with "Post interactive Slack cards: buttons, forms, tables,
  charts.", because the deferred-tool listing shows a tool's first sentence.

To keep every tool eager instead, set `tools.tool_search.enabled: off`. That applies to all tools
and MCP servers, so it costs context on every turn.

## How it works

- **Envelopes in, Slack writes out.** `a2ui_render` applies A2UI envelopes to this conversation's
  surfaces and posts or edits one message per surface. Cards only ever go to the current channel
  and thread. `progressive: true` renders after every envelope so a card visibly builds up.
- **Catalogs.** The basic catalog renders as classic Block Kit. With the Slack catalog id
  (`https://github.com/kimjisub/a2ui-blockkit/catalogs/slack/v1/catalog.json`) the agent gets
  every Block Kit block: native cards and carousels, `Row`s as real side-by-side layout blocks
  (weights become column widths), containers, data tables with row actions, charts, plans and task
  cards, rich text, context actions with feedback buttons, every select menu, file input in
  modals, workflow buttons, auth providers. The A2UI Composer Slack catalog id is accepted as an
  alias.
- **Streaming.** A `Plan` or `TaskCard` surface streams through `chat.startStream` /
  `appendStream` / `stopStream` when Hermes' Slack client supports them; otherwise it is posted and
  edited with throttled `chat.update`.
- **State** in `<HERMES_HOME>/cache/a2ui-slack/surfaces.json`. Keys include a hash of the session
  key, so one thread can never touch another thread's card. Entries expire after 14 days.
- **Interactions.** Hermes' Slack app routes `a2ui:*` actions and the fixed `auth_provider_*`
  actions (`ctx.register_slack_action_handler`); the plugin adds the modal `view_submission`
  listener and the external-select `block_suggestion` listener on the native `slack_bolt` app
  handed to its `register_platform_handler` factory. A press is checked against the requester,
  runs `@checks`, and is injected into the same session:

  ```
  [A2UI action] surface=<id> action=<name> context=<json>
  component=<id> by=<@U…> at=<ISO time>
  dataModel=<json>      # only with sendDataModel: true
  ```

  The card freezes so a double click cannot start two turns; the agent's next update unfreezes
  it. Tabs, live inputs and modal opens (including a modal pushed from a modal) need no agent turn.

## Limitations

- **Private Hermes internals, isolated in `_compat.py`**, both waiting for an upstream public seam:
  - `SlackAdapter._get_client` picks the right workspace client in multi-workspace installs.
    Without it the plugin uses the documented `app.client` (primary workspace).
  - `gateway.approval_actor.may_answer` lets chat admins and configured approvers answer a card,
    as for Hermes' own approval prompts. Without it only the requester can answer.
- App Home surfaces are supported by the library but not exposed by this adapter (the tool only
  targets the current conversation).
- Cards are posted with the Slack client directly, not through the adapter's send path (it takes
  text, not raw blocks), so the transcript records the tool call but not the card, and
  `reply_in_thread: false` does not apply.
- The new Slack blocks (card, carousel, layout, container, data table, data visualization,
  context actions, alert, auth provider, plan, task card) and the streaming calls are verified by
  golden JSON and fakes, not yet against the live Slack API. If Slack rejects a payload, the card
  is re-rendered once with classic blocks only.
- At most 300 components per surface, 100 KB per call, 10 pending agent calls per render.
- **Disclosure:** the plugin calls only the Slack Web API through Hermes' Slack connection,
  stores surface state in the Hermes home directory, and runs no background processes beyond the
  gateway's event loop.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install "pytest>=8,<10" -e ../a2ui-blockkit   # or the pinned git dependency
python -m pytest -q tests                         # no Hermes install needed
hermes plugins validate . --install-deps
```

## License

MIT © 2026 Jisub Kim. See [LICENSE](LICENSE).
