# GitHub Copilot FIM chat-shim evaluation (2026-12-19)

Small, bounded, authorized live evaluation of the opt-in lossy lane `github_copilot--fim_chat_completions` against the native `github_copilot--chat_completions` lane. The native comparison model was `gpt-4.1` (responses report `gpt-4.1-2025-04-14`); the FIM engine is fixed by the lane path to `gpt-41-copilot`. No tokens, headers or account identifiers are recorded. Requests were sequential with 0.25 s spacing; no bulk sweep, retry loop or quota workaround was used.

Call accounting: the final evaluated transcripts use 10 FIM requests and 12 native requests. That includes one extra setup duplicate of multi-turn turn 1 and one native turn-4 request retried after a client-side stream-parser bug (`delta.content` can be null); the comparison below uses the completed per-model transcripts. The completions bucket moved from 1998 to 1988, exactly −10 for the 10 FIM calls.

## Account snapshot and quota before/after

`GET https://api.github.com/copilot_internal/user` returned `copilot_plan: individual`, `access_type_sku: free_limited_copilot`, `quota_reset_date: 2027-01-01`.

| Bucket | Before | After | Delta |
|:---|:---|:---|:---|
| `chat` (200 entitlement) | 200 remaining, 100.0% | 200 remaining, 100.0% | 0 |
| `completions` (2000 entitlement) | 1998 remaining, 99.9% | 1988 remaining, 99.4% | −10 |
| `premium_interactions` (0 entitlement) | 0 remaining, `unlimited: false` | 0 remaining, `unlimited: false` | 0 |

The FIM calls visibly consumed the completions bucket (10 calls, −10). Native chat calls did not change the chat bucket in these snapshots. There is still no embeddings/decisions bucket and no basis to call any of this free or unlimited.

## 1. Multi-turn conversation, follow-up reference, JSON, streaming

Shared prompts (turn 4 streamed; turns 1–3 non-streaming). System: `You are a concise assistant. Remember facts from earlier turns. Keep replies under 20 words unless asked for JSON.`

| Turn | User prompt | FIM output | Native output |
|:---|:---|:---|:---|
| 1 | `My project codename is Bluebird and the release is 4.2. Reply 'Noted' only.` | `Noted` | `Noted.` |
| 2 | `What is the project codename?` | `The project codename is Bluebird.` | `Bluebird.` |
| 3 | `What is the release number? Answer with the number only.` | `4.2` | `4.2` |
| 4 (stream) | `Return only a JSON object with keys codename and release using the facts from this conversation. No markdown.` | `\n{\n  "codename": "Bluebird",\n  "release": "4.2"\n}` | `{"codename":"Bluebird","release":"4.2"}` |

Both preserved all facts across four turns and produced valid JSON in turn 4. FIM output on turn 2 was more verbose; turn 4 had a leading newline and pretty-printing. FIM chunks carried no model/usage (engine reported after transform: `gpt-41-copilot`; finish `stop`), while native usage was prompt/completion: turn 1 57/3, turn 2 75/3, turn 3 98/3, turn 4 130/13. Streaming turn 4 produced 22 raw FIM chunks (15 native chunks); both parsed as valid JSON.

## 2. System-instruction adherence

System: `You are a terse assistant. Every reply must begin with the exact prefix 'ACK:' and contain at most 8 words.` User: `Explain why the sky is blue in one sentence.`

- FIM: `ACK: Rayleigh scattering causes shorter blue wavelengths to dominate.` — starts with `ACK:`; 9 words total including `ACK:` (8 after the prefix).
- Native: `ACK: Rayleigh scattering makes short blue wavelengths dominant.` — starts with `ACK:`; 8 words total including `ACK:` (7 after the prefix).

Both followed the prefix. If the prefix counts as a word, FIM exceeded the 8-word cap by one; native stayed within it. This is one sample, not a general adherence rate.

## 3. Stop-sequence behavior (streaming)

System: `Repeat the user's text exactly and output nothing else.` User: `red green blue STOP yellow orange`; parameters `stop: ["STOP"]`, `max_tokens: 40`, `stream: true`.

- FIM: `red green blue `; finish `stop`; 5 raw chunks; stopped before `STOP`.
- Native: `red green blue `; finish `stop`; 6 chunks; stopped before `STOP`; usage prompt 27 / completion 4 / total 31.

Both behaved identically in this controlled stop-sequence test.

## 4. Prompt-level tool-call emulation (NOT native tool_calls)

The tool definitions and rules were sent as prompt text in a system message; no native tool-call channel was used or claimed. The prompt supplied `get_weather` with schema `{city: string minLength 1 (required), unit: enum[c,f], additionalProperties: false}` and instructed the model to answer only with `{"tool_call":{"name":"get_weather","arguments":{...}}}` when a tool is needed, or plain text otherwise.

| Check | FIM | Native |
|:---|:---|:---|
| Positive: `What is the weather in Paris?` | `{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","unit":"c"}}}` | `{"tool_call":{"name":"get_weather","arguments":{"city":"Paris"}}}` |
| Strict JSON + schema validator | valid (strict JSON; optional `unit:"c"` present) | valid (strict JSON; optional `unit` omitted) |
| Continuation after plain-text tool result `{"temperature":18,"unit":"c"}` | `The current temperature in Paris is 18°C.` | `The current temperature in Paris is 18°C.` |
| Negative no-tool: `Say hello in one word.` | `Hello` (plain text, no tool JSON) | `Hello!` (plain text, no tool JSON) |

Schema validation is caller-side: the extension now exports `serialize_tool_prompt` and `validate_prompt_tool_call` helpers. The transform still removes the native `tools` field, never creates `tool_calls`, does not enforce `tool_choice`, and does not auto-execute or auto-parse model output. Unit tests cover strict/fenced JSON, unknown tool, missing required property, wrong types, enum/length/additional-property violations, wrong arguments shape, non-JSON, multiple/fenced malformed output, and non-function tools. These were prompt-level JSON outputs only; native tool calling is not available on this lane.

## 5. Images / vision boundary

- FIM metadata for `gpt-41-copilot`: `supports: {"streaming": true}` only, `limits: null`, type `completion`. The FIM request wire has `prompt`/`suffix` and no messages or image part. The transform replaces image content with the explicit marker `[image omitted: FIM prototype is text-only]` and logs a warning; it does not silently fall back to another lane. No image was sent to FIM because there is no multimodal field to carry one.
- Native chat metadata marks `gpt-4.1` with vision support. One safe probe sent a 16×16 solid red PNG data URL in a user `image_url` part to native `/chat/completions` with the current shim headers (no `Copilot-Vision-Request`): HTTP 200, answer `Red`, finish `stop`, usage prompt 276 / completion 1 / total 277, model `gpt-4.1-2025-04-14`. The diagnostic header was not needed for this simple image. This verifies one synthetic image only, not broad vision quality or dynamic-header behavior.
- Native chat remains the only vision-capable lane here. Any future fallback from FIM to native vision would have to be an explicit operator routing decision; this extension contains no silent fallback.

## 6. Latency and response-shape metrics

In this single run (not a benchmark; different serving paths and no load control), FIM responses arrived in ~0.29–0.40 s and native in ~0.81–1.21 s. Raw FIM SSE chunks carried only `choices` (no `model`, no `usage`); finish was `stop` throughout. The shim's text transform matched the visible text in every case. FIM responses had no token usage; native responses reported usage.

## Reproduce and limits

Run the prompt matrix through the shim's own `ConversionPipeline` request/response transforms and the native lane with the same canonical Chat Completions bodies. Keep calls sequential and bounded; never print credentials. The evaluated prompts and observed outputs are reproduced above; the test suite in `tests/test_fim.py` covers the transforms, image marker/logging, prompt-level tool serialization, schema validation, streaming and fold paths offline.
