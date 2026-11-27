# Changelog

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
