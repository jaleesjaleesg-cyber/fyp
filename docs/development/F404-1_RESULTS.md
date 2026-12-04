# F404-1 — Sandboxed interactive browser with a dedicated profile

Implementation date: 11 November 2026, Asia/Karachi. Run `run_20261111T034544Z_claude_f4041_ec6d` (Claude Code, Claude Opus 5.5). Owner decision FLG-054 (b). Evidence: [verification summary](evidence/f404-1-verification.json).

**Status: everything except the sign-in workflow is done and verified. The sign-in workflow needs a test account from the owner** (see "What remains").

## What the owner can now do

**Tools → Browser**:
- See whether the dedicated browser is running, the profile size, which account (if any) the owner said they signed in to, and how many background requests were refused.
- **Open to sign in**: a visible window on the dedicated profile, for the owner only. Give the account a name first; it is shown before the assistant acts.
- **Stop browser** and **Clear profile…** (removes its cookies, sign-ins and history).
- **In Chat**: "The assistant may use the browser" is a separate switch (off by default), because the browser's tool descriptions use about 800 tokens of every reply's context.

**Browser tools** (owner "Try it", or the assistant with tool use and the browser switch on):

| Tool | Class | Assistant |
| --- | --- | --- |
| `browser.open` | read | runs on allowed sites; other sites need approval |
| `browser.read`, `browser.scroll`, `browser.back`, `browser.screenshot` | read | runs |
| `browser.follow` (a numbered link) | read | only to the same site or an allowed one; otherwise asks to open it, which needs approval |
| `browser.type` (a numbered field; never a password) | sends data to the site | needs approval of the exact text |
| `browser.press` (a numbered button; may submit a form) | sends data to the site | needs approval |

Results show:
- the page title and address, the text, and the numbered links, buttons and fields;
- every site contacted (with counts) and every refused request;
- screenshots (shown on request, kept privately).

Approvals show the exact text to be typed or the button to be pressed.

## Engine and design

- **Engine**: the system's root-owned Firefox (156 on this host; MPL-2.0 host component, like bubblewrap and curl), headless. It is driven through **W3C WebDriver BiDi** using the `websockets` library already pinned in the lock file. No browser engine is bundled, and the owner's own browsers, profiles, cookies and saved passwords are never touched. A user-installed Chrome in the owner's home folder is deliberately not used, because it is the owner's and user-writable.
- **Dedicated profile** in the app's private data (`browser/profile`, 0700). Its prefs turn off:
  - telemetry, studies, remote settings, safe-browsing lookups, prefetch and speculative connections, DNS-over-HTTPS;
  - WebRTC, geolocation, push, password saving and form autofill, disk cache;
  - automatic updates.

  Downloads go to a private quarantine inside the profile. The profile is never exported.
- **Network gate**: Firefox's only route out is an HTTP CONNECT proxy inside the app.
  - It is open only while a browser action runs: each call arms it, and the end of the call cuts every live connection, including reused keep-alive tunnels.
  - It resolves names itself and refuses private, loopback, link-local and reserved addresses.
  - It refuses plain http (https only) and Firefox's own service hosts.
  - It records every site contacted and every refusal for that call.
  - Background traffic between calls is refused and counted (for example a page's delayed `fetch`).
- **Sandbox**: bubblewrap with every namespace unshared except the network, no capabilities and a cleared environment. Only system files, fonts and certificate stores, a private `/tmp` and the profile directory are visible: no user files. The browser runs in its own process tree, launched from a long-lived owner thread, because bubblewrap's die-with-parent follows the starting *thread*. It is killed on stop, after 5 minutes idle, when the app exits, or if a stop arrives during startup. The sign-in window additionally receives only the display socket.
- **Tabs**: one per conversation, and one for the owner's own Tools-screen actions.
- **Gateway integration**: the same durable calls, approvals, traces, configuration versions, deletion and strict-local refusal as every other tool.
  - The new `tool.external_communication` class is granted only by the owner's own command or approval of one exact action, never by a chat grant.
  - History keeps a summary only (no page text beyond a 600-character excerpt, and no image bytes).
  - Screenshots are private artifacts (schema v13 `tool_artifacts`), erased with their session.

## Verification

All offline on the development host (Fedora 44, Firefox 156, bubblewrap 0.12), except the opt-in real-web case.

- **Real public interactive workflow**:
  - searched the Python documentation (`https://docs.python.org/3/search.html?q=pathlib`), read the script-rendered results, and followed the `pathlib` result;
  - took a 139 KB screenshot;
  - each step lists what it contacted (`docs.python.org`, `analytics.python.org`), and Firefox's settings service was refused ([evidence](evidence/f404-1-real-public-browse.json)).
- **Focused tests**: `tests/foundation/test_f4041_browser.py` (10 cases), using real Firefox in the real sandbox against a local site. They cover:
  - open, follow, back and screenshot, with the image kept privately and not in history, and a trace configuration;
  - the profile's own cookie kept and then cleared, and clearing refused while running;
  - no network between actions: a delayed page `fetch` never arrived, refusals are counted, and every action records its own contacts;
  - the assistant: an unlisted site needs approval; a link to another site is refused before contact; typing and pressing wait for approval, and after approval the form was posted with the typed text and never the password field; typing into a password field is refused;
  - the browser is off for the assistant until switched on;
  - plain http and private addresses refused;
  - stop ends a slow page within 2.5 s and shuts the browser down;
  - strict local refuses; history deletion erases screenshots;
  - the sign-in window gets only the display socket. It is built, not launched, so no window opened on the owner's screen.
- **Full check**: 404 foundation (2 opt-in network tests skipped), 16 frontend and 32 regression tests pass, plus 2 Rust bridge tests. A clean source copy passes 390 with 16 skipped ([evidence](evidence/f404-1-fresh-source-check.json)).
- **Packaged preview** `f18423bd…`, offline, [without](evidence/f404-1-desktop-smoke-no-model.json) and [with](evidence/f404-1-desktop-smoke.json) the model:
  - Firefox starts inside the packaged app (nested sandbox);
  - "Try it" on `browser.open` ends cleanly offline (proxy bad gateway, nothing changed);
  - Stop, Clear profile and strict-local refusal work through the Tools screen;
  - all B301–B404 checks still pass;
  - no browser processes were left afterwards.
- **Browser preview** of the Browser section and page results: no horizontal overflow at 375 px.

### Found and fixed during this run

- FLG-056: reused keep-alive connections could carry browser traffic outside an action's network window and went unrecorded. Every connection is now cut when an action ends.
- FLG-057: a stop that arrived while the browser was starting left a half-started browser running.
- FLG-058: since B401, a stopped reply's partial text was trimmed (losing trailing whitespace). Only completed replies are trimmed again.
- FLG-059: Firefox contacted its remote-settings service during actions despite the profile prefs. The proxy now refuses known Firefox service hosts and records each refusal.
- The browser restarted for every action (thread-bound die-with-parent). It now launches from a long-lived thread.
- Pressing a submit button read the page before the form's navigation started. The wait now detects a new document.
- FLG-055: all tool declarations together cost about 1,750 tokens of a 4,096-token context (the browser about 810). The browser now has its own Chat switch, and B406 must choose tool subsets per request.

## What remains

- **Sign-in workflow (definition of done)**: needs an owner-provided test account. The owner opens **Tools → Browser → Open to sign in**, signs in in the window and closes it. Then I verify, on that account, a submission that needed approval, with the identity shown in the trace.
- Host dependency: Firefox upgrades could change BiDi behaviour. Packaged checks run against the installed version (B903 must pin or qualify supported versions).
- No file-picker uploads, downloads offered to the owner, or multi-window flows.
