# Gemini API Free Tier Rate Limits Reference

- **Recorded:** 12 November 2026 (`OPS022`, `B504`)
- **Source:** Owner-supplied Google AI Studio / Gemini API Rate Limit console snapshot (`Free tier`, `Gemini Project 22`, 28-day window; peak usage `0` across all rows at capture time)
- **Machine-readable companion:** [`docs/development/evidence/gemini-free-tier-limits.json`](../development/evidence/gemini-free-tier-limits.json)
- **Adapter implementation:** [`services/supervisor/src/fyp_supervisor/providers.py`](../../services/supervisor/src/fyp_supervisor/providers.py) (`GEMINI_MODELS`, `PROVIDER_TEMPLATES`)

---

## 1. Key & Quota Governance (`IDEA-005`)

1. **Workspace credential file (`.env`):**
   - Stored at workspace root `.env` (`chmod 0600`, excluded by [`.gitignore`](../../.gitignore) and never copied by [`scripts/check_fresh_source.py`](../../scripts/check_fresh_source.py)).
   - Contains 7 standalone Free Tier keys (`GEMINI_API_KEY_1` through `GEMINI_API_KEY_7`) using Google's `AQ.<base64url>` format (`53` characters).
   - **Never** copy raw key values into source code, SQLite tables, `.session` files, logs, traces, prompts, or portable exports.
2. **Single-key-per-connection rule (no automatic rotation):**
   - Each configured provider profile binds to **one** `cred_<uuid>` reference in [`CredentialStore`](../../services/supervisor/src/fyp_supervisor/credentials.py) (`os_keyring_secret_service` or `0600` `profile_vault_0600`).
   - Automated tests and live verifiers ([`scripts/verify_b504_live_gemini.py`](../../scripts/verify_b504_live_gemini.py)) must budget within **one** explicitly chosen key (`FYP_GEMINI_API_KEY` or `--dotenv-var GEMINI_API_KEY_1`) and **never** rotate across keys to bypass per-key quotas.
3. **Practical Free Tier selection for M5 / M6 (`B605`) / M9 (`B901`, `B904`):**
   - **Default high-volume text/multimodal model:** `gemini-3.5-flash-lite` (**15 RPM · 250K TPM · 500 RPD** per key).
   - **Higher-reasoning frontier Flash model:** `gemini-3.8-flash` (**5 RPM · 250K TPM · 20 RPD** per key; `gemini-3.6-flash` has the same **5 RPM · 250K TPM · 20 RPD** budget).
   - **Paid-only models (`0` Free Tier quota):** `gemini-4-argon`, `gemini-4-carbon`, and `gemini-3.1-pro-preview` all have **`0` RPM / `0` TPM / `0` RPD** on Free Tier and fail closed (`0/0 RPD`) on `free_quota` connections unless switched to a Paid Tier project.
   - **Grounding tools on Gemini 3+:** Both `Search grounding` (`Gemini 3 and newer`) and `Map grounding` have **`0` RPD** on Free Tier.

---

## 2. Rate Limits by Model (Free Tier, per Project / Key)

*Legend:* **RPM** = Requests per minute · **TPM** = Input tokens per minute · **RPD** = Requests per day.

### 2.1 Text-Out Models

| Console Model Name | Interactions API Model ID | RPM | TPM | RPD | Product Status |
| --- | --- | --- | --- | --- | --- |
| **Gemini 3.8 Flash** | `gemini-3.8-flash` | **5** | **250K** (`250,000`) | **20** | Active preset (frontier Flash reasoning) |
| **Gemini 3.6 Flash** | `gemini-3.6-flash` | **5** | **250K** (`250,000`) | **20** | Active preset |
| **Gemini 3.5 Flash Lite** | `gemini-3.5-flash-lite` | **15** | **250K** (`250,000`) | **500** | Active default preset (high-quota Free Tier) |
| **Gemini 3.1 Flash Lite** | `gemini-3.1-flash-lite` | **15** | **250K** (`250,000`) | **500** | Active preset |
| **Gemini 3 Flash** | `gemini-3-flash-preview` | **5** | **250K** (`250,000`) | **20** | Supported custom `gemini-*` ID |
| **Gemini 3.1 Pro** | `gemini-3.1-pro-preview` | **0** | **0** | **0** | Paid Tier only (`0` Free Tier quota) |
| **Gemini 4 Argon** | `gemini-4-argon` | **0** | **0** | **0** | Paid Tier only (`0` Free Tier quota) |
| **Gemini 4 Carbon** | `gemini-4-carbon` | **0** | **0** | **0** | Paid Tier only (`0` Free Tier quota) |
| Gemini 2.5 Flash | `gemini-2.5-flash` | 5 | 250K (`250,000`) | 20 | Legacy — blocked by `DEPRECATED_GEMINI_PREFIXES` |
| Gemini 2.5 Flash Lite | `gemini-2.5-flash-lite` | 10 | 250K (`250,000`) | 20 | Legacy — blocked by `DEPRECATED_GEMINI_PREFIXES` |
| Gemini 2.5 Pro | `gemini-2.5-pro` | 0 | 0 | 0 | Legacy — blocked by `DEPRECATED_GEMINI_PREFIXES` |
| Gemini 2 Flash | `gemini-2.0-flash` | 0 | 0 | 0 | Legacy — blocked by `DEPRECATED_GEMINI_PREFIXES` |
| Gemini 2 Flash Lite | `gemini-2.0-flash-lite` | 0 | 0 | 0 | Legacy — blocked by `DEPRECATED_GEMINI_PREFIXES` |

### 2.2 Agents & Decisions API

| Console Model Name | Category | RPM | TPM | RPD |
| --- | --- | --- | --- | --- |
| Antigravity | Agents | 60 | 100K (`100,000`) | 100 |
| Deep Research Pro Preview | Agents | 0 | 0 | 0 |
| Gemini Decision 1 | Decisions API | 200 | 50K (`50,000`) | 10K (`10,000`) |

### 2.3 Multi-Modal Generative Models (TTS, Image, Video, Audio)

| Console Model Name | Category | RPM | TPM | RPD |
| --- | --- | --- | --- | --- |
| Gemini 3.8 Flash TTS | Multi-modal generative models | 3 | 10K (`10,000`) | 10 |
| Gemini 3.8 Flash Lite TTS | Multi-modal generative models | 3 | 10K (`10,000`) | 10 |
| Gemini 3.1 Flash TTS | Multi-modal generative models | 3 | 10K (`10,000`) | 10 |
| Gemini 2.5 Flash TTS | Multi-modal generative models | 3 | 10K (`10,000`) | 10 |
| Gemini 2.5 Pro TTS | Multi-modal generative models | 0 | 0 | 0 |
| Nano Banana (Gemini 2.5 Flash Preview Image) | Multi-modal generative models | 0 | 0 | 0 |
| Nano Banana Pro (Gemini 3 Pro Image) | Multi-modal generative models | 0 | 0 | 0 |
| Nano Banana 2 (Gemini 3.1 Flash Image) | Multi-modal generative models | 0 | 0 | 0 |
| Nano Banana 2 Lite (Gemini 3.1 Flash Lite Image) | Multi-modal generative models | 0 | 0 | 0 |
| Gemini Nano Banana 2.1 | Multi-modal generative models | 0 | 0 | 0 |
| Gemini Omni 1.1 Flash | Multi-modal generative models | 0 | 0 | 0 |
| Gemini Omni 1.2 Flash | Multi-modal generative models | 0 | 0 | 0 |
| Lyria 3 Clip | Multi-modal generative models | 0 | 0 | 0 |
| Lyria 3 Pro | Multi-modal generative models | 0 | 0 | 0 |

### 2.4 Live API Models

| Console Model Name | Category | RPM | TPM | RPD |
| --- | --- | --- | --- | --- |
| Gemini 3.8 Live | Live API | Unlimited | 65K (`65,000`) | Unlimited |
| Gemini 3.8 Live Extended Thinking | Live API | Unlimited | 65K (`65,000`) | Unlimited |
| Gemini 3.5 Transcribe | Live API | 3 | 10K (`10,000`) | 25 |
| Gemini 3.5 Transcribe Live | Live API | Unlimited | 20K (`20,000`) | Unlimited |
| Gemini 3.5 Live Translate | Live API | Unlimited | 20K (`20,000`) | Unlimited |
| Gemini 3 Flash Live | Live API | Unlimited | 65K (`65,000`) | Unlimited |
| Gemini 2.5 Flash Native Audio Dialog | Live API | Unlimited | 1M (`1,000,000`) | Unlimited |

### 2.5 Other Models (Gemma, Embeddings, Robotics, Computer Use)

| Console Model Name | Category | RPM | TPM | RPD |
| --- | --- | --- | --- | --- |
| Gemma 4 26B | Other models | 30 | 16K (`16,000`) | 14.4K (`14,400`) |
| Gemma 4 31B | Other models | 30 | 16K (`16,000`) | 14.4K (`14,400`) |
| Gemini Embedding 1 | Other models | 100 | 30K (`30,000`) | 1K (`1,000`) |
| Gemini Embedding 2 | Other models | 100 | 30K (`30,000`) | 1K (`1,000`) |
| Gemini Robotics ER 2 Preview | Other models | 5 | 250K (`250,000`) | 20 |
| Computer Use Preview | Other models | 0 | 0 | 0 |

---

## 3. Built-In Provider Grounding Tools (Free Tier)

| Tool | Model / Scope | RPM | TPM | RPD |
| --- | --- | --- | --- | --- |
| **Search grounding** | `Gemini 3 and newer` | — | — | **0** |
| Search grounding | `Gemini 2` | — | — | 1.5K (`1,500`) |
| Search grounding | `Gemini 2.5` | — | — | 1.5K (`1,500`) |
| Search grounding | `Default` | — | — | 1.5K (`1,500`) |
| **Map grounding** | All listed models (`Deep Research Pro Preview`, `Gemini 2 Flash`, `Computer Use Preview`, `Gemini 2.5 Flash`, `Gemini 2.5 Flash Lite`, `Gemini 2.5 Pro`, `Gemini 3 Flash`, `Gemini 3.1 Pro`, `Gemini 3.1 Flash Lite`, `Gemini 3.1 Flash TTS`, `Gemini 3.6 Flash`, `Gemini 3.5 Flash Lite`, `Gemini 3.5 Transcribe`, `Gemini 3.8 Flash`, `Gemini 4 Argon`, `Gemini 4 Carbon`, `Gemini Robotics ER 2 Preview`) | — | — | **0** |
