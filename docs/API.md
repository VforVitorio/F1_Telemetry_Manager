# Telemetry API

The [F1 StratLab API guide](https://github.com/VforVitorio/F1-StratLab/blob/main/docs/pages/backend-api.md)
lists the REST routes, authentication settings and stream formats. For the
running version, open `/docs` or read `/openapi.json` on the backend. The
standard local backend serves [Swagger UI](http://127.0.0.1:8000/docs).
`GET /health` checks liveness without contacting a model provider.

The native ChatGPT plan launcher uses `127.0.0.1:5188`.
`GET /api/v1/chat/health` checks local account and model selection in this mode.
With LM Studio or the OpenAI API configured, that route probes model discovery.
The [installation guide](instructions/INSTALL_INSTRUCTIONS.md) covers each mode.

## Simulation request compatibility

`POST /api/v1/strategy/simulate` accepts `driver2` as an optional string. You
can also omit it or send `null`. The simulator ignores this field when
computing decisions and building the event stream.
