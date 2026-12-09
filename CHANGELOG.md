# Changelog

## 0.3.1

### Changed

- a2ui-blockkit pinned to `1d95bbd` (0.1.1), which fixes the three payloads Slack rejected when
  every message golden was posted live: rich-text inputs in messages now render as multiline
  plain-text inputs, workflow buttons only use real Workflow Builder link triggers (others become
  link buttons), and an `invalid_blocks` reply is repaired element by element from Slack's
  json-pointers (an undownloadable image becomes its alt text) before the conservative re-render.

## 0.3.0

### Added

- Agent guidance: Slack sessions get a cache-safe system prompt section (`a2ui-slack.cards`,
  through `ctx.register_system_prompt_section`) with the library's compact guide on when a card
  beats text, plus how to call `a2ui_render` when Hermes' tool search defers plugin tools.
  Setting `plugins.entries.a2ui-slack.settings.agent_guidance` (default `true`).
- Every Block Kit block and element through a2ui-blockkit's Slack catalog (cards, carousels,
  side-by-side layouts, containers, data tables, charts, streamed plans, context actions, selects,
  file input, workflow buttons, auth providers).
- Auth provider clicks (`auth_provider_connect` / `auth_provider_disconnect`) and external-select
  typeahead (`block_suggestion`) are routed to the library.

### Changed

- Depends on a2ui-blockkit pinned to `a0ff9d7` (published at github.com/kimjisub/a2ui-blockkit).
- README rewritten for the adapter. The earlier statement that Block Kit has no flex layout is
  removed: Rows render as Slack layout blocks with weights as column widths.

## 0.2.0

- The plugin became a thin Hermes adapter over the a2ui-blockkit library.

## 0.1.1

### Fixed

- Buttons authored in the A2UI v0.8 nested shape (`"component": {"Button": {...}}`) rendered but
  did nothing when pressed: click resolution read the raw stored component and found no action.
  Components are now normalized once at ingestion (`createSurface` / `updateComponents`) into the
  canonical v1.0 flat shape and stored that way, so rendering, click resolution, `@checks`, tabs,
  modals, live bindings and function calls all see the same shape. Surfaces stored by older
  versions are normalized on read.
- v0.8 spellings are normalized consistently: `children.explicitList` / `children.template`,
  `literalString` / `literalNumber` / `literalBoolean` / `literalArray`, `{"path": ...}` bindings,
  v0.8 actions `{name, context: [{key, value}]}` and `functionCall.call`. The tool result notes
  when a payload was normalized.
- A button press that resolves to no action no longer fails silently: the presser gets an
  ephemeral ("This button has no action attached; nothing was sent to the agent."), a WARNING is
  logged with the surface and component id, and the agent receives an `[A2UI error]` with code
  `VALIDATION_FAILED`. Link (`openUrl`) buttons stay quiet.

## 0.1.0

- Initial release.
