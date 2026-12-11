---
type: schemas
---

# Schemas

OKF v0.3 native. `type` is the only required field. Standard fields used:
title, description, tags, sources, generated {by, at}, verified [{by, at}],
status, stale_after, superseded_by. A verification counts only when
verified.at >= generated.at; any edit demotes trust until re-verified.
Paths without a leading / resolve file-relative; cross-directory links use /.

Memory extensions use the x-hmv- prefix:
- x-hmv-salience: 0.0-1.0, encoding/retrieval priority
- x-hmv-affect: {valence: -1..1, arousal: 0..1}
- x-hmv-confidence: 0.0-1.0, metamemory calibration
- x-hmv-activation: current activation score, decayed by consolidation
- x-hmv-accessibility: ease of recall; decays, record never does
- x-hmv-valid-from / x-hmv-valid-to: temporal validity of a fact
- x-hmv-prediction-error: expected vs happened, an encoding signal
- x-hmv-encoding-strength: strong traces fade slowly, weak traces fast

Templates live in _templates/, one per type: episode, entity, fact, schema,
skill, intention, expectation, journal, preference, temperament,
identity-review, focus. The record layer stores verbatim originals;
episodes link to them via sources and carry the gist.
