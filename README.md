# Local agent harness

A working local-first agent harness: an open-weight model on your own server, a memory vault you own, gated tools, and a dashboard that shows what the agent knows and why. No platform account. Your data stays on your hardware.

This is the skeleton of a system running daily in my house. The code and structure are public. The memory, voice samples, and personal data are not in here and never will be.

## What is in here

- `dashboard/` the operator dashboard and harness modules: heartbeat cycles, nightly memory consolidation, weekly identity review, sleep and material gating, vault tools, and state export for the UI.
- `vault/` the memory vault skeleton: five stores (episodic, semantic, procedural, prediction, self), schemas, templates, consolidation and evaluation docs, and `tools/vault.py` for stats, validation, decay, and recall. Directories ship empty.
- `voice/` the voice gateway and client: local speech in and out, enrollment, and calibration pages.
- `wake-word/` the wake-word training pipeline: dataset building, training, and streaming evaluation. Bring your own enrolled samples.

## Design choices

- **Memory consolidates, it does not accumulate.** Episodes are distilled nightly into durable facts and preferences, with decay for what stops mattering.
- **Identity review.** The agent periodically checks its own journal claims against the record and flags where it over-claimed. Changes to temperament or habit need operator approval.
- **Gated tools and audit.** Tool access is explicit, and actions land in a log the operator can read.
- **Citation-enforced answers.** Retrieval answers point at vault sources or say it does not know.
- **Quiet by default.** Heartbeat cycles decide whether anything is worth surfacing. Most cycles surface nothing.

## Running it

Expect to adapt paths, model endpoints, and service units to your host. The dashboard expects a local llama.cpp-compatible server and the vault beside it. `dashboard/requirements.txt` lists Python dependencies. Voice models and wake-word training data are yours to supply.

## Related

- [Hive Chat platform](https://github.com/SeeingBlue/hive-chat-platform) and [wrapper](https://github.com/SeeingBlue/hive-chat-wrapper): the multi-agent system this harness grew out of.

## License

MIT. See `LICENSE`.

## Connectors

Public-data connectors work out of the box: web search/fetch, GitHub repo search, weather (Open-Meteo, set MIRA_HOME_PLACE), news headlines (RSS).

Optional personal connectors are off unless the operator configures them via environment variables. Nothing connects by default and both are read-only:

- Home Assistant: set HA_URL and HA_TOKEN (long-lived access token). Reads entity states.
- Calendar: set CALENDAR_ICS_URL to a private ICS feed URL. Reads upcoming events.
