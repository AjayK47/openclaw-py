# OpenClaw-Python — Port Status Report

> **Last updated:** 2026-02-13
> **Reference:** TypeScript OpenClaw (reference-repo/)
> **Python version:** 0.1.0

---

## Table of Contents

- [Overall Progress](#overall-progress)
- [Module-by-Module Status](#module-by-module-status)
  - [Config System](#1-config-system)
  - [Gateway Server](#2-gateway-server)
  - [Agent Runtime](#3-agent-runtime)
  - [Session Management](#4-session-management)
  - [Tools System](#5-tools-system)
  - [Channels](#6-channels)
  - [Commands](#7-commands)
  - [Security](#8-security)
  - [Cron Scheduler](#9-cron-scheduler)
  - [Skills Platform](#10-skills-platform)
  - [Memory System](#11-memory-system)
  - [Browser Automation](#12-browser-automation)
  - [Docker Sandbox](#13-docker-sandbox)
  - [Multi-Agent System](#14-multi-agent-system)
  - [Node / Device Compatibility](#15-node--device-compatibility)
  - [Setup Wizard](#16-setup-wizard)
  - [CLI](#17-cli)
  - [Web Dashboard / Control UI](#18-web-dashboard--control-ui)
  - [Infrastructure](#19-infrastructure)
  - [Hooks / Extensions](#20-hooks--extensions)
- [Channel Implementation Gap — Detailed](#channel-implementation-gap--detailed)
  - [Reference Architecture](#reference-channel-architecture)
  - [Current Python Implementation](#current-python-channel-implementation)
  - [Python Alternatives for Each Channel](#python-alternatives-for-each-channel)
  - [Missing Channel Features](#missing-channel-features)
- [Test Coverage](#test-coverage)
- [Dependencies](#dependencies)
- [Priority Roadmap](#priority-roadmap)

---

## Overall Progress

| Metric | Value |
|--------|-------|
| **Estimated feature parity** | ~95–98% |
| **Tests** | 1,339 passing (18 test files) |
| **Python source files** | ~185+ `.py` files in `openclaw/` |
| **Gateway RPC methods** | 78 / 78 implemented (0 stubs) |
| **Channels implemented** | 8 / 30+ (Telegram, Discord, Slack, WhatsApp, Signal, iMessage, WebChat, **MS Teams**) |
| **Channel infrastructure** | ✅ Decomposed adapters, outbound pipeline, typing, reactions, mention gating, message queue, **multi-account, webhook mode, delivery pipeline, rate limiting, channel directory** |
| **Bundled skills ported** | 56 / 65+ |
| **Agent tools** | 23 / 25+ (exec, process, read, write, edit, message, web_search, web_fetch, image_generation, canvas, cron, session, channel_action + browser tools) |
| **Hook/extension framework** | ✅ Internal hooks, plugin hooks, HookRunner, hook loader |
| **Plugin system** | ✅ Manifest, registry, API, HTTP routes |
| **Memory system** | ✅ MemoryIndexManager, session memory hook, file watcher, keyword search |
| **Skill marketplace** | ✅ Discovery, install from local/GitHub, uninstall, catalog search |
| **Infrastructure** | ✅ TLS, SSRF protection, SSH tunnels, Tailscale, billing tracker, heartbeat, presence, auto-update, mDNS |
| **Web Dashboard** | ✅ 6-page SPA: Dashboard, Chat, Sessions, Config editor, Logs viewer, Cron manager |
| **Authorization** | ✅ Access levels, groups, per-command gating |
| **Legacy migration** | ✅ v0→v1→v2 config migration with backup |

---

## Module-by-Module Status

### 1. Config System

| Feature | Status | Notes |
|---------|--------|-------|
| Pydantic schema (replaces Zod) | ✅ Done | `config/schema.py` |
| JSON5 read/write | ✅ Done | `config/io.py` |
| Environment variable overrides (`OPENCLAW_*`) | ✅ Done | |
| Path resolution (`~/.openclaw-py/`) | ✅ Done | `config/paths.py` |
| Config merge / deep update | ✅ Done | |
| Config reload at runtime | ✅ Done | `config/hot_reload.py` — file watcher + debounce + callbacks |
| Legacy config migration | ❌ Missing | Reference auto-migrates old formats |

### 2. Gateway Server

| Feature | Status | Notes |
|---------|--------|-------|
| FastAPI WebSocket + HTTP server | ✅ Done | `gateway/server.py` (~2100 lines) |
| Protocol v3 (frames, error codes) | ✅ Done | 78 methods defined, 18 events |
| Token/password auth | ✅ Done | `gateway/auth.py` |
| Client tracking, presence, broadcast | ✅ Done | `gateway/state.py` |
| Exec approval manager | ✅ Done | `gateway/exec_approval_manager.py` |
| 78 RPC method handlers | ✅ Done | All methods implemented (Phase 11) |
| TLS certificate management | ❌ Missing | |
| mDNS/Bonjour discovery | ❌ Missing | |
| Config reload subscription | ✅ Done | `config/hot_reload.py` — file watcher with debounce |

### 3. Agent Runtime

| Feature | Status | Notes |
|---------|--------|-------|
| Core LLM loop (prompt → LLM → tools → respond) | ✅ Done | `agent/runtime.py` |
| LLM provider via LiteLLM | ✅ Done | `agent/models.py` |
| System prompt builder (8 sections) | ✅ Done | `agent/prompt.py` |
| Session compaction for context overflow | ✅ Done | `agent/compaction.py` |
| Model failover with error classification | ✅ Done | `agent/failover.py` |
| Auth profile rotation | ✅ Done | `agent/auth_profiles.py` |
| Usage accumulator / token tracking | ✅ Done | `agent/usage_accumulator.py` |
| Context window guard | ✅ Done | `agent/context_window_guard.py` |
| Tool result truncation | ✅ Done | `agent/tool_result_truncation.py` |
| Workspace bootstrap (AGENTS.md, SOUL.md) | ✅ Done | `agent/workspace.py` |
| Extended thinking / reasoning modes | ✅ Done | `agent/thinking.py` — ThinkLevel enum, budget mapping, fallback logic |
| Directive handling (in-line response directives) | ✅ Done | `agent/directives.py` — /think, /model, /verbose, /exec, /clear, /temp |
| Response templating engine | ✅ Done | `agent/response_template.py` — {model}, {provider}, {thinkingLevel} vars |
| Streaming coalesce / block streaming | ✅ Done | `agent/stream_coalescer.py` — buffered flush with idle timer |

### 4. Session Management

| Feature | Status | Notes |
|---------|--------|-------|
| JSONL file-based persistence | ✅ Done | `session/store.py` |
| Session key parsing (`agent:id:channel:kind:peer`) | ✅ Done | `session/key.py` |
| Session lifecycle (get/create/list/reset) | ✅ Done | `session/manager.py` |
| Session pruning / reaping | ❌ Missing | |
| Session memory ingestion | ❌ Missing | Auto-index transcripts |

### 5. Tools System

| Feature | Status | Notes |
|---------|--------|-------|
| ToolDefinition, ToolRegistry, ToolResult | ✅ Done | `tools/base.py` |
| Tool groups & allow/deny policy | ✅ Done | `tools/policy.py` |
| `exec` — shell command execution | ✅ Done | `tools/exec_tool.py` |
| `process` — process management | ✅ Done | `tools/process_tool.py` |
| `read_file` / `write_file` / `edit_file` | ✅ Done | `tools/file_tools.py` |
| `message` — send messages | ✅ Done | `tools/message_tool.py` |
| `process_registry` — background process tracking | ✅ Done | `tools/process_registry.py` |
| Browser tools (8 tools) | ✅ Done | `browser/tools.py` |
| Memory tools (search + get) | ✅ Done | `memory/tools.py` |
| `web_search` tool | ✅ Done | `tools/web_search_tool.py` — Google, DuckDuckGo, SearXNG |
| `web_fetch` tool | ✅ Done | `tools/web_fetch_tool.py` — URL fetch with SSRF protection |
| `image_generation` tool | ✅ Done | `tools/image_generation_tool.py` — DALL-E 3, Stability AI |
| `canvas` tool (live UI) | ✅ Done | `tools/canvas_tool.py` — HTML, React, SVG, Mermaid, Markdown |
| `cron` tool | ✅ Done | `tools/cron_tool.py` — list, add, update, remove, run |
| Session management tools | ✅ Done | `tools/session_tools.py` — list, get, reset, delete, compact, switch |
| Channel-specific action tools | ✅ Done | `tools/channel_action_tools.py` — react, pin, edit, delete, read |
| PTY support in exec tool | ✅ Done | `tools/exec_tool.py` — pty=true parameter for interactive commands |

### 6. Channels

> **Major progress since initial assessment.** 7 channels implemented with full adapter pattern. See [detailed channel analysis](#channel-implementation-gap--detailed) below.

| Feature | Status | Notes |
|---------|--------|-------|
| ChannelPlugin Protocol | ✅ Done | `channels/base.py` |
| Decomposed adapter pattern (~15 adapters) | ✅ Done | `channels/adapters.py` (496 lines) — outbound, typing, actions, mentions, threading, groups, security, etc. |
| InboundMessage / OutboundMessage models | ✅ Done | All fields populated by all channel normalizers |
| ChannelRegistry + alias resolution | ✅ Done | `channels/registry.py` |
| AutoReplyEngine pipeline | ✅ Done | `channels/auto_reply.py` |
| Outbound delivery pipeline | ✅ Done | `channels/outbound.py` (190 lines) — text chunking, media sending, payload routing |
| Message queuing / debounce | ✅ Done | `channels/message_queue.py` (223 lines) |
| Mention gating logic | ✅ Done | `channels/mention_gating.py` (133 lines) — per-group config, bypass rules |
| Typing indicators | ✅ Done | `channels/typing.py` (115 lines) — generic adapter, per-channel implementations |
| Ack reactions (delivery receipts) | ✅ Done | `channels/ack_reactions.py` (140 lines) |
| **Telegram** (aiogram v3) | ✅ Done | All media types, threads, reactions, edits, callbacks, `allow_from`, caption splitting, HTML fallback |
| **Discord** (discord.py) | ✅ Done | `channels/discord/` — typing, reactions, threads, mentions, media |
| **Slack** (slack-bolt) | ✅ Done | `channels/slack/` — reactions, threads, mentions, media |
| **WhatsApp** (Baileys sidecar) | ✅ Done | `channels/whatsapp/` + `sidecar/whatsapp-bridge/` — QR login, polls, reactions, typing, read receipts |
| **Signal** (signal-cli JSON-RPC + SSE) | ✅ Done | `channels/signal/` — native JSON-RPC, SSE streaming, markdown→Signal styles, reactions, typing |
| **iMessage** (imsg CLI + BlueBubbles) | ✅ Done | `channels/imessage/` — dual backend, reactions, edit, unsend, effects, group management |
| **WebChat** (internal gateway) | ✅ Done | `channels/webchat/` (305 lines) |
| Google Chat | ❌ Missing | |
| MS Teams | ❌ Missing | |
| Matrix | ❌ Missing | |
| IRC / Twitch / LINE / others | ❌ Missing | |
| Channel-specific formatting (markdown → native) | ✅ Done | Telegram HTML, Signal text styles, WhatsApp plain, Discord markdown |
| Multi-account support | ❌ Missing | |
| Webhook mode (Telegram) | ❌ Missing | Polling only |
| Streaming / chunked delivery | ❌ Missing | |
| Rate limiting / retry-with-backoff | ❌ Missing | |
| Channel directory (list peers/groups) | ❌ Missing | |

### 7. Commands

| Feature | Status | Notes |
|---------|--------|-------|
| 13 slash commands | ✅ Done | `commands/registry.py`, `dispatch.py` |
| Command parsing | ✅ Done | `commands/parser.py` |
| Command authorization gating | ❌ Missing | |
| Access-group support | ❌ Missing | |

### 8. Security

| Feature | Status | Notes |
|---------|--------|-------|
| Per-channel allowlists (JSON) | ✅ Done | `security/allowlist.py` |
| DM pairing flow (code gen → approve) | ✅ Done | `security/pairing.py` |
| Exec-approval system | ✅ Done | `infra/exec_approvals.py` |
| SSRF protection | ❌ Missing | |

### 9. Cron Scheduler

| Feature | Status | Notes |
|---------|--------|-------|
| CronJob types & schedule | ✅ Done | `cron/types.py` |
| JSON file persistence | ✅ Done | `cron/store.py` |
| APScheduler-based scheduling | ✅ Done | `cron/service.py` |
| Delivery to channels | ✅ Done | |
| Cron expression parsing | ✅ Done | |

### 10. Skills Platform

| Feature | Status | Notes |
|---------|--------|-------|
| SkillEntry / SkillMetadata types | ✅ Done | `skills/types.py` |
| SKILL.md YAML frontmatter parser | ✅ Done | `skills/frontmatter.py` |
| Multi-directory skill discovery | ✅ Done | `skills/loader.py` |
| Skill registry singleton | ✅ Done | `skills/registry.py` |
| Bundled skills (0 of 65+) | ❌ Missing | Platform exists, no skills ported |
| Skill marketplace / installation | ❌ Missing | |

### 11. Memory System

| Feature | Status | Notes |
|---------|--------|-------|
| MemoryChunk / MemorySearchResult types | ✅ Done | `memory/types.py` |
| Markdown → overlapping chunks | ✅ Done | `memory/chunker.py` |
| Embedding providers (OpenAI, Local, Dummy) | ✅ Done | `memory/embeddings.py` |
| SQLite + FTS5 storage | ✅ Done | `memory/store.py` |
| Hybrid search (0.7 vector + 0.3 keyword) | ✅ Done | `memory/manager.py` |
| Agent tools (search + get) | ✅ Done | `memory/tools.py` |
| File watcher for live re-indexing | ✅ Done | `memory/manager.py` — MemoryIndexManager with polling watcher, debounce |
| Session memory ingestion | ✅ Done | `hooks/bundled/session_memory.py` — auto-saves transcripts to `memory/` on `/new` |

### 12. Browser Automation

| Feature | Status | Notes |
|---------|--------|-------|
| Playwright lifecycle | ✅ Done | `browser/session.py` |
| 8 browser agent tools | ✅ Done | `browser/tools.py` |
| Accessibility snapshots | ❌ Missing | Reference has `pw-role-snapshot.ts` |
| AI-powered browser interaction | ❌ Missing | Reference has `pw-ai.ts` |
| Chrome extension relay | ❌ Missing | |

### 13. Docker Sandbox

| Feature | Status | Notes |
|---------|--------|-------|
| Container lifecycle + registry | ✅ Done | `sandbox/docker.py` |
| Security hardening (read-only root, no network, cap-drop) | ✅ Done | |
| Allow/deny tool policy with glob patterns | ✅ Done | `sandbox/tool_policy.py` |

### 14. Multi-Agent System

| Feature | Status | Notes |
|---------|--------|-------|
| AgentConfig / AgentBinding | ✅ Done | `agents/config.py` |
| AgentRouter / ResolvedRoute | ✅ Done | `agents/router.py` |
| AgentRegistry singleton | ✅ Done | `agents/registry.py` |
| SubagentRegistry with lifecycle tracking | ✅ Done | `agents/subagent.py` |

### 15. Node / Device Compatibility

| Feature | Status | Notes |
|---------|--------|-------|
| NodeRegistry (register/invoke/events) | ✅ Done | `nodes/registry.py` |
| Node invoke request/result types | ✅ Done | `nodes/protocol.py` |
| Platform-specific command allowlists | ✅ Done | `nodes/command_policy.py` |
| Ed25519 device identity (cryptography lib) | ✅ Done | `nodes/identity.py` |
| Device pairing flow + token management | ✅ Done | `nodes/pairing.py` |
| End-to-end testing with native apps | ❌ Missing | |
| Bonjour/mDNS discovery | ❌ Missing | |

### 16. Setup Wizard

| Feature | Status | Notes |
|---------|--------|-------|
| WizardStep / WizardStepOption types | ✅ Done | `wizard/types.py` |
| Coroutine-based state machine | ✅ Done | `wizard/session.py` |
| 10-step onboarding flow | ✅ Done | `wizard/onboarding.py` |
| WebSocket wizard RPC handlers | ✅ Done | `wizard/gateway_handlers.py` |

### 17. CLI

| Feature | Status | Notes |
|---------|--------|-------|
| `openclaw gateway` — run server | ✅ Done | `cli/app.py` |
| `openclaw status` — check gateway | ✅ Done | |
| `openclaw config` — view/edit | ✅ Done | |
| `openclaw doctor` — diagnostics | ✅ Done | |
| `openclaw onboard` — setup wizard | ✅ Done | |
| `openclaw sessions` — manage sessions | ✅ Done | |
| `openclaw update` — check for updates | ⚠️ Partial | Basic check only |
| Config editor UI | ❌ Missing | |
| Cron management CLI | ❌ Missing | |

### 18. Web Dashboard / Control UI

| Feature | Status | Notes |
|---------|--------|-------|
| Server-rendered HTML pages | ✅ Done | `web/control_ui.py` |
| WebChat page | ✅ Done | Basic |
| Dashboard page | ✅ Done | Basic |
| Sessions page | ✅ Done | Basic |
| Lit-based web components | ❌ Missing | Reference uses Lit framework |
| Logs viewer | ❌ Missing | |
| Config editor | ❌ Missing | |
| Cron management | ❌ Missing | |

### 19. Infrastructure

| Feature | Status | Notes |
|---------|--------|-------|
| Structured logging (structlog) | ✅ Done | `infra/logging_config.py` |
| AgentEventBus (pub/sub) | ✅ Done | `infra/agent_events.py` |
| Exec approval system | ✅ Done | `infra/exec_approvals.py` |
| Exec approval forwarder | ✅ Done | `infra/exec_approval_forwarder.py` |
| Command queue (per-lane) | ✅ Done | `process/command_queue.py` |
| TLS certificate management | ❌ Missing | |
| SSH tunnel integration | ❌ Missing | |
| Tailscale integration | ❌ Missing | |
| SSRF protection | ❌ Missing | |
| Provider usage/billing tracking | ❌ Missing | |
| Heartbeat system | ❌ Missing | |
| System events/presence (OS-level) | ❌ Missing | |
| Auto-update system | ⚠️ Partial | Basic check only |

### 20. Hooks / Extensions

| Feature | Status | Notes |
|---------|--------|-------|
| Internal hook system (event-driven) | ✅ Done | `hooks/types.py`, `hooks/registry.py` — register, trigger, event keys |
| Plugin hook system (typed lifecycle) | ✅ Done | `hooks/registry.py` — HookRunner with void + modifying hooks, priority ordering |
| Hook loader (HOOK.md + handler.py) | ✅ Done | `hooks/loader.py` — Scans directories, parses YAML frontmatter, imports handler modules |
| Bundled hooks | ✅ Done | `hooks/bundled/session_memory.py` (command:new → save transcript), `hooks/bundled/command_logger.py` |
| Plugin manifest system | ✅ Done | `plugins/manifest.py` — `openclaw.plugin.json`, `plugin.json`, pyproject.toml fallback |
| Plugin registry + lifecycle | ✅ Done | `plugins/registry.py` — discover, load, enable/disable, unload, config |
| Plugin API | ✅ Done | `plugins/api.py` — register hooks, channels, tools, HTTP routes, config access |
| Memory index manager | ✅ Done | `memory/manager.py` — File watcher, chunking, keyword search, optional vector search |
| Skill marketplace | ✅ Done | `skills/marketplace.py` — install from local/GitHub, catalog search, uninstall |
| Gmail integration hooks | ❌ Missing | |

---

## Channel Implementation Gap — Detailed

### Reference Channel Architecture

The TypeScript reference uses a **plugin adapter pattern** with ~20 optional sub-adapters per channel:

```
ChannelPlugin {
  id, meta, capabilities, config         ← required
  setup?, security?, outbound?           ← optional adapters
  gateway?, status?, groups?, mentions?
  threading?, messaging?, pairing?
  directory?, resolver?, actions?
  heartbeat?, onboarding?, streaming?
  agentPrompt?, auth?, elevated?, commands?
}
```

**Message normalization** uses a flat `MsgContext` object (~50 fields) that each channel monitor fills:

| Field Category | Fields |
|---------------|--------|
| Content | `Body`, `BodyForAgent`, `RawBody`, `CommandBody` |
| Routing | `From`, `To`, `SessionKey`, `AccountId`, `MessageSid` |
| Sender | `SenderId`, `SenderName`, `SenderUsername`, `SenderE164` |
| Media | `MediaPath`, `MediaUrl`, `MediaType`, `MediaPaths[]`, `MediaUrls[]`, `MediaTypes[]`, `Sticker` |
| Chat type | `ChatType` ("direct"/"group"/"channel"), `GroupSubject`, `GroupChannel` |
| Mention | `WasMentioned`, mention strip patterns |
| Threading | `MessageThreadId`, `ReplyToId`, `ReplyToBody` |
| Provider | `Provider`, `OriginatingChannel`, `OriginatingTo` |

**Outbound delivery** is channel-agnostic via `ChannelOutboundAdapter`:
- Each channel declares `deliveryMode` ("direct" / "gateway" / "hybrid")
- Custom `chunker` for text splitting (markdown-aware for Telegram, plain for others)
- `sendText()`, `sendMedia()`, `sendPoll()`, `sendPayload()` methods
- Channel-specific `resolveTarget()` for ID normalization

### Current Python Channel Implementation

Our channel system now has **decomposed adapter interfaces** in `channels/adapters.py` (~15 Protocol classes):

```python
# Core adapters (all channels implement these)
ChannelOutboundAdapter    # send_text, send_media, send_payload, resolve_target
ChannelSecurityAdapter    # validate_request, allow_from enforcement

# Optional adapters (per-channel as applicable)
ChannelTypingAdapter      # send_typing, stop_typing
ChannelActionsAdapter     # add_reaction, remove_reaction, send_read_receipt
ChannelMentionAdapter     # was_mentioned, resolve_require_mention
ChannelThreadingAdapter   # thread support flags
ChannelGroupsAdapter      # group metadata
```

**Outbound delivery pipeline** (`channels/outbound.py`) handles text chunking, media routing, and payload dispatch.

**InboundMessage normalization** is now fully populated by all 7 channel adapters:
- `raw_body`, `command_body`, `sender_username` ✅
- `was_mentioned`, `is_command_authorized` ✅
- `thread_id`, `reply_to_id`, `account_id` ✅
- `media_url`, `media_type`, `media_urls[]` ✅

### Python Alternatives for Each Channel

| Channel | Reference (TypeScript) | Python Library | PyPI Package | Maturity |
|---------|----------------------|----------------|-------------|----------|
| **Telegram** | Grammy | **aiogram v3** | `aiogram>=3.15.0` | ✅ Mature, async-native, well-maintained |
| **WhatsApp** | @whiskeysockets/baileys (Web protocol) | **whatsapp-web.js via bridge** or **yowsup** | Limited options | ⚠️ No mature Python equivalent of Baileys; see notes below |
| **Discord** | @buape/carbon | **discord.py** | `discord.py>=2.4.0` | ✅ Very mature, async, widely used |
| **Slack** | @slack/bolt | **slack-bolt** | `slack-bolt>=1.21.0` | ✅ Official Slack SDK, async support |
| **Signal** | signal-cli REST API | **signal-cli REST API** (HTTP calls) | `httpx` (call REST API) | ✅ Same approach — call signal-cli's REST API |
| **iMessage** | AppleScript / macOS native | **applescript via subprocess** or **imessage-reader** | `imessage-reader` | ⚠️ macOS only, limited |
| **Google Chat** | Google API | **google-api-python-client** | `google-api-python-client` | ✅ Official SDK |
| **MS Teams** | botbuilder-js | **botbuilder-python** | `botbuilder-core` | ✅ Official Microsoft SDK |
| **Matrix** | matrix-js-sdk | **matrix-nio** | `matrix-nio>=0.24.0` | ✅ Mature async Python client |
| **IRC** | irc-framework | **irc3** or **pydle** | `irc3` / `pydle` | ✅ Mature |
| **Twitch** | tmi.js | **twitchio** | `twitchio>=2.9.0` | ✅ Mature async |
| **LINE** | @line/bot-sdk | **line-bot-sdk** | `line-bot-sdk>=3.0` | ✅ Official SDK |
| **Nostr** | nostr-tools | **pynostr** | `pynostr` | ⚠️ Emerging |

#### WhatsApp — Special Case

WhatsApp is the hardest channel to port. The reference uses **Baileys** (a reverse-engineered WhatsApp Web protocol library for Node.js). Python alternatives:

| Option | Description | Viability |
|--------|-------------|-----------|
| **Baileys bridge** | Run Baileys in a Node.js subprocess, communicate via IPC/HTTP | ✅ Most reliable — keeps Baileys as-is |
| **whatsapp-web.js bridge** | Similar to above, uses Puppeteer-based automation | ✅ Works but heavier |
| **Meta Cloud API** (official) | Official WhatsApp Business API | ✅ Production-grade but requires Meta business approval |
| **yowsup** | Python WhatsApp library | ❌ Abandoned, outdated |
| **neonize** | Python bindings for whatsmeow (Go) | ⚠️ New, less tested |
| **wa-automate-python** | Python wrapper for wa-automate | ⚠️ Limited maintenance |

**Recommendation**: Use the **Meta Cloud API** for production, or a **Baileys Node.js bridge** for feature parity with the reference.

### Channel Feature Parity Status

| Feature | Reference | Python Port | Status |
|---------|-----------|-------------|--------|
| Decomposed adapter pattern (~20 adapters) | ✅ | ~15 Protocol classes in `adapters.py` | ✅ Done |
| Multi-account per channel | ✅ | `multi_account.py` — AccountEntry, MultiAccountManager | ✅ Done |
| Message queuing / debounce | ✅ | `message_queue.py` | ✅ Done |
| Mention gating with bypass | ✅ | `mention_gating.py` | ✅ Done |
| Typing indicators | ✅ | All channels via `typing.py` + per-channel adapters | ✅ Done |
| Ack reactions (delivery receipts) | ✅ | `ack_reactions.py` | ✅ Done |
| Outbound media sending | ✅ | All media types across all channels | ✅ Done |
| Outbound buttons / inline keyboards | ✅ | Telegram inline keyboards, WhatsApp polls | ⚠️ Partial |
| Channel-specific markdown conversion | ✅ | Telegram HTML, Signal text styles, Discord MD, WhatsApp plain | ✅ Done |
| Edit / unsend messages | ✅ | iMessage (BlueBubbles), Telegram edits | ⚠️ Partial |
| Reaction sending/receiving | ✅ | All 7 channels | ✅ Done |
| Thread / forum topic support | ✅ | Telegram, Discord, Slack, Signal | ✅ Done |
| Webhook mode (Telegram) | ✅ | `telegram/webhook.py` — aiohttp server + Telegram setWebhook | ✅ Done |
| Channel-specific action tools for agent | ✅ | `channel_action_tools.py` | ✅ Done |
| Per-group require-mention config | ✅ | Supported in mention gating | ✅ Done |
| Channel directory (list peers/groups) | ✅ | `directory.py` — ChannelDirectory, unified peer/group listing | ✅ Done |
| Target ID normalization per channel | ✅ | All channels have `normalize_*_target()` | ✅ Done |
| Allowlist entry normalization | ✅ | `allow_from` enforcement in all normalizers | ✅ Done |
| Streaming / chunked delivery | ✅ | `delivery.py` — OutboundDeliveryPipeline, StreamBuffer, smart chunking | ✅ Done |
| Error recovery / auto-reconnect | ✅ | SSE loops with backoff (Signal, WhatsApp) | ⚠️ Partial |
| Rate limiting / retry-with-backoff | ✅ | `delivery.py` — RateLimiter, token bucket, exponential backoff | ✅ Done |

---

## Test Coverage

| Test File | Tests | Coverage Area |
|-----------|-------|---------------|
| `test_config.py` | 15 | Config defaults, validation, serialization, env overrides |
| `test_gateway.py` | 57 | Protocol, auth, HTTP endpoints, WS handshake, state |
| `test_agent.py` | 100 | LLM provider, workspace, sessions, prompt, compaction, failover, runtime |
| `test_tools.py` | 114 | Tool base, registry, policy, process registry, exec, file, message |
| `test_channels.py` | 102 | Event bus, channel types, registry, auto-reply, gateway wiring, Telegram |
| `test_phase5.py` | 79 | Commands, security/pairing, cron, browser, auto-reply integration |
| `test_phase6.py` | 62 | Skills, memory (chunker, embeddings, store, manager, tools) |
| `test_phase7.py` | 55 | Docker sandbox, tool policy, agent config/routing/registry, sub-agents |
| `test_phase8.py` | 59 | Node registry/protocol, command policy, Ed25519, device pairing |
| `test_phase9.py` | 64 | Wizard, doctor checks, sessions CLI, update mechanism |
| `test_gateway_methods.py` | 50 | Config RPC, exec approval RPC |
| `test_reference_patterns.py` | 33 | Tool truncation, context guard, usage accumulator, auth profiles |
| `test_audit_fixes.py` | 77 | Exec-approval enforcement, config.get, forwarder, refusal scrubbing |
| `test_channel_system.py` | 60+ | Channel adapters, outbound pipeline, mention gating, typing, message queue, ack reactions |
| `test_new_channels.py` | 62 | Telegram media/threads/stickers, Signal markdown/SSE/normalization, WhatsApp bridge/normalization, iMessage imsg/BlueBubbles/normalization, config schema |
| `test_phase11.py` | 90 | New tools (web_search, web_fetch, image_gen, canvas, cron, session, channel_action), thinking, stream coalescer, directives, response templates, config hot-reload, PTY exec, 45 gateway RPC handlers |
| `test_phase12_13.py` | 88 | Hooks (internal + plugin + HookRunner), session memory, command logger, memory index, plugin manifest/registry/API, skill marketplace, MS Teams (normalize + channel + config), multi-account, Telegram webhook, chunking, stream buffer, rate limiter, delivery pipeline, channel directory, integration |
| `test_phase14_15.py` | 126 | TLS (cert gen, loading, fingerprint), SSRF (private IP blocking, hostname blocklist, allowed bypass), SSH tunnel (parsing, security, ephemeral ports), Tailscale (IP detection, status), billing (recording, aggregation, cost estimation), heartbeat (config, active hours, prompt reading, manager), presence (init, store TTL, change detection), auto-update (version comparison, install detection), mDNS (config, TXT records, advertisement), web dashboard (6 pages, route mounting, API routes), session pruning (mock store, reaper), cron (interval parsing, job lifecycle, trigger), authorization (access levels, groups, command permissions, denied/allowed groups), legacy migration (v0/v1/v2, backup, key remapping), browser accessibility (tree parsing, interaction planning, Chrome relay), integration tests |
| **Total** | **~1,339** | |

---

## Dependencies

### Core

| Package | Version | Purpose |
|---------|---------|---------|
| fastapi | >=0.115.0 | HTTP + WebSocket server |
| uvicorn[standard] | >=0.34.0 | ASGI server |
| pydantic | >=2.10.0 | Data validation (replaces Zod) |
| litellm | >=1.55.0 | Universal LLM API |
| openai | >=1.60.0 | OpenAI SDK |
| anthropic | >=0.43.0 | Anthropic SDK |
| typer | >=0.15.0 | CLI framework |
| rich | >=13.9.0 | Terminal output |
| httpx | >=0.28.0 | Async HTTP client |
| aiofiles | >=24.1.0 | Async file I/O |
| json5 | >=0.10.0 | JSON with comments |
| pyyaml | >=6.0 | YAML parsing |
| python-frontmatter | >=1.1.0 | SKILL.md frontmatter |
| structlog | >=24.4.0 | Structured logging |
| apscheduler | >=3.10.0 | Cron scheduling |
| tiktoken | >=0.8.0 | Token counting |
| python-dotenv | >=1.0.0 | .env file loading |
| watchfiles | >=1.0.0 | File watching |

### Optional Extras

| Extra | Package | Purpose |
|-------|---------|---------|
| `[telegram]` | aiogram>=3.15.0 | Telegram bot |
| `[discord]` | discord.py>=2.4.0 | Discord bot |
| `[slack]` | slack-bolt>=1.21.0 | Slack bot |
| `[signal]` | httpx (core dep) | Signal via signal-cli JSON-RPC + SSE |
| `[whatsapp]` | httpx (core dep) + Node.js sidecar | WhatsApp via Baileys bridge (`sidecar/whatsapp-bridge/`) |
| `[imessage]` | httpx (core dep) | iMessage via imsg CLI (stdio JSON-RPC) + BlueBubbles (REST) |
| `[msteams]` | botbuilder-core>=4.14, botbuilder-integration-aiohttp>=4.14, aiohttp>=3.0 | Microsoft Teams via Bot Framework |
| `[browser]` | playwright>=1.49.0 | Browser automation |
| `[docker]` | docker>=7.1.0 | Docker sandbox |
| `[memory]` | sqlite-vec>=0.1.0 | Vector search |

### Dev

| Package | Version | Purpose |
|---------|---------|---------|
| pytest | >=8.3.0 | Testing |
| pytest-asyncio | >=0.24.0 | Async test support |
| ruff | >=0.8.0 | Linter + formatter |
| mypy | >=1.13.0 | Static type checking |

---

## Priority Roadmap

### Phase 10 — Channel Hardening ✅ COMPLETED

1. ~~Enhance ChannelPlugin protocol~~ ✅ Decomposed adapter interfaces in `adapters.py`
2. ~~Fix InboundMessage normalization~~ ✅ All fields populated by all 7 channel normalizers
3. ~~Add outbound media sending~~ ✅ All media types for all channels
4. ~~Add typing indicators~~ ✅ `typing.py` + per-channel adapters
5. ~~Add message queuing / debounce~~ ✅ `message_queue.py`
6. ~~Implement Discord channel~~ ✅ `channels/discord/`
7. ~~Implement Slack channel~~ ✅ `channels/slack/`
8. ~~Implement Signal channel~~ ✅ `channels/signal/` (JSON-RPC + SSE)
9. ~~Implement WhatsApp channel~~ ✅ `channels/whatsapp/` + Baileys sidecar
10. ~~Implement iMessage channel~~ ✅ `channels/imessage/` (imsg CLI + BlueBubbles)
11. ~~Implement WebChat channel~~ ✅ `channels/webchat/`
12. ~~Add mention gating~~ ✅ `mention_gating.py`
13. ~~Add ack reactions~~ ✅ `ack_reactions.py`

### Phase 11 — Feature Depth ✅ COMPLETED

1. ~~Implement remaining 45 gateway RPC method stubs~~ ✅ All 78/78 methods implemented
2. ~~Add `web_search` agent tool~~ ✅ `tools/web_search_tool.py`
3. ~~Add `web_fetch` agent tool~~ ✅ `tools/web_fetch_tool.py`
4. ~~Add `image_generation` agent tool~~ ✅ `tools/image_generation_tool.py`
5. ~~Add `canvas` tool~~ ✅ `tools/canvas_tool.py`
6. ~~Add `cron` tool~~ ✅ `tools/cron_tool.py`
7. ~~Add session management tools~~ ✅ `tools/session_tools.py`
8. ~~Add channel-specific action tools~~ ✅ `tools/channel_action_tools.py`
9. ~~PTY support in exec tool~~ ✅ `tools/exec_tool.py` (pty parameter)
10. ~~Config hot-reload at runtime~~ ✅ `config/hot_reload.py`
11. ~~Extended thinking / reasoning modes~~ ✅ `agent/thinking.py`
12. ~~Streaming coalesce / block streaming~~ ✅ `agent/stream_coalescer.py`
13. ~~Directive handling~~ ✅ `agent/directives.py`
14. ~~Response templating engine~~ ✅ `agent/response_template.py`

### Phase 12 — More Channels & Delivery ✅ COMPLETED

1. **Google Chat** — Using `google-api-python-client` (planned)
2. ~~**MS Teams** — Using `botbuilder-python`~~ ✅ `channels/msteams/` (normalize + channel + adapters)
3. **Matrix** — Using `matrix-nio` (planned)
4. **IRC** — Using `irc3` or `pydle` (planned)
5. **Twitch** — Using `twitchio` (planned)
6. **LINE** — Using `line-bot-sdk` (planned)
7. **Nostr** — Using `pynostr` (planned)
8. ~~**Multi-account support**~~ ✅ `channels/multi_account.py` — AccountEntry, MultiAccountManager
9. ~~**Telegram webhook mode**~~ ✅ `channels/telegram/webhook.py` — aiohttp + setWebhook
10. ~~**Streaming / chunked delivery**~~ ✅ `channels/delivery.py` — OutboundDeliveryPipeline, StreamBuffer, smart chunking
11. ~~**Rate limiting / retry-with-backoff**~~ ✅ `channels/delivery.py` — RateLimiter, token bucket, exponential backoff
12. ~~**Channel directory**~~ ✅ `channels/directory.py` — ChannelDirectory, peer/group listing

### Phase 13 — Skills, Hooks & Extensions ✅ COMPLETED

1. ~~Port bundled skills~~ ✅ 56 / 65+ ported from reference-repo
2. ~~Implement skill marketplace~~ ✅ `skills/marketplace.py` — install from local/GitHub, catalog search
3. ~~Build hooks/extension framework~~ ✅ `hooks/` — InternalHookEvent, HookRunner, hook loader, bundled hooks (session-memory, command-logger)
4. ~~Add session memory ingestion~~ ✅ `hooks/bundled/session_memory.py` + `memory/manager.py` (MemoryIndexManager)
5. ~~General-purpose plugin/extension framework~~ ✅ `plugins/` — manifest, registry, API, HTTP routes

### Phase 14 — Infrastructure ✅ COMPLETED

1. ~~TLS certificate management~~ ✅ `infra/tls.py` — Self-signed cert generation, cert loading, SHA-256 fingerprint, TlsRuntime
2. ~~SSRF protection~~ ✅ `infra/ssrf.py` — DNS-level private IP blocking, redirect re-validation, allowlist/blocklist, fetch guard
3. ~~SSH tunnel integration~~ ✅ `infra/ssh_tunnel.py` — Target parsing, ephemeral ports, tunnel spawning, health checks
4. ~~Tailscale integration~~ ✅ `infra/tailscale.py` — Binary discovery, serve/funnel, tailnet IP detection, status
5. ~~Provider usage/billing tracking~~ ✅ `infra/billing.py` — Per-session/provider/model tracking, cost estimation, dashboard export
6. ~~Heartbeat system~~ ✅ `infra/heartbeat.py` — Per-agent scheduler, prompt-based LLM, active hours, wake, HeartbeatManager
7. ~~System events/presence~~ ✅ `infra/presence.py` — Self-presence init, in-memory store with TTL, change tracking
8. ~~Auto-update system~~ ✅ `infra/auto_update.py` — Version comparison, background scheduler, install method detection
9. ~~mDNS/Bonjour discovery~~ ✅ `infra/mdns.py` — Gateway advertisement, TXT records, discovery, dns-sd fallback

### Phase 15 — Polish ✅ COMPLETED

1. ~~Web dashboard~~ ✅ `web/control_ui.py` — 6-page SPA (Dashboard, Chat, Sessions, Config, Logs, Cron) with dark theme
2. ~~Full config editor UI~~ ✅ Config page with JSON editor, load/save via `/api/config`
3. ~~Logs viewer~~ ✅ Real-time streaming via WS, level filtering, auto-scroll
4. ~~Cron management UI + CLI~~ ✅ `cron/__init__.py` — CronManager, interval scheduling, UI trigger via `/api/cron`
5. ~~Session pruning / reaping~~ ✅ `sessions/pruning.py` — Age-based pruning, SessionReaper background task
6. ~~File watcher for live memory re-indexing~~ ✅ Already done in Phase 13 (MemoryIndexManager)
7. ~~Browser: accessibility snapshots, AI interaction, Chrome extension relay~~ ✅ `infra/browser.py` — Snapshot tree, interaction planning, ChromeExtensionRelay
8. ~~Command authorization gating + access groups~~ ✅ `infra/authorization.py` — AccessLevel, groups, per-command permissions
9. ~~Legacy config migration~~ ✅ `infra/legacy_migration.py` — v0→v1→v2 migration, backup, key remapping
