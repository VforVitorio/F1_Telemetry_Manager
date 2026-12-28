# API reference, moved

The authoritative FastAPI reference now lives at the repo-root
[`docs/backend-api.md`](../../../docs/backend-api.md). This file stays
as a pointer so existing links do not 404; it will be removed once the
release notes have migrated.

## Simulation request compatibility

`POST /api/v1/strategy/simulate` accepts `driver2` as an optional string. You
can also omit it or send `null`. The simulator ignores this field when
computing decisions and building the event stream.
