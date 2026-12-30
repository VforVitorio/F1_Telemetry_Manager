# Telemetry API

The [F1 StratLab API guide](https://github.com/VforVitorio/F1-StratLab/blob/main/docs/pages/backend-api.md)
lists the REST routes, authentication settings and stream formats. For the
running version, open `/docs` or read `/openapi.json` on the backend.

## Simulation request compatibility

`POST /api/v1/strategy/simulate` accepts `driver2` as an optional string. You
can also omit it or send `null`. The simulator ignores this field when
computing decisions and building the event stream.
