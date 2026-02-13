/**
 * OpenClaw WhatsApp Bridge — Baileys Sidecar
 * ============================================
 *
 * A lightweight Node.js server that wraps @whiskeysockets/baileys
 * and exposes a REST + SSE API for the Python OpenClaw gateway.
 *
 * API:
 *   POST /api/send           — Send text/media/poll/reaction
 *   POST /api/typing         — Send composing presence
 *   POST /api/read           — Mark messages as read
 *   GET  /api/events         — SSE stream of inbound messages
 *   GET  /api/qr             — Get current QR code for linking
 *   GET  /api/status         — Connection status
 *   POST /api/logout         — Logout and clear auth
 *
 * Reference:
 *   reference-repo/src/web/ (Baileys integration)
 *   reference-repo/src/web/inbound/monitor.ts
 *   reference-repo/src/web/outbound.ts
 */

import { default as makeWASocket, useMultiFileAuthState, fetchLatestBaileysVersion, makeCacheableSignalKeyStore, DisconnectReason } from "@whiskeysockets/baileys";
import express from "express";
import pino from "pino";
import { readFileSync, existsSync, mkdirSync, rmSync } from "fs";
import { join } from "path";
import qrcode from "qrcode-terminal";

const PORT = parseInt(process.env.PORT || "3001", 10);
const AUTH_DIR = process.env.AUTH_DIR || join(process.cwd(), "auth");
const LOG_LEVEL = process.env.LOG_LEVEL || "warn";

const logger = pino({ level: LOG_LEVEL });
const app = express();
app.use(express.json({ limit: "50mb" }));

// ── State ────────────────────────────────────────────────────────────────

let sock = null;
let currentQr = null;
let connectionStatus = "disconnected"; // "disconnected" | "connecting" | "connected"
let selfJid = null;
let selfE164 = null;
const sseClients = new Set();

// ── Helpers ──────────────────────────────────────────────────────────────

function jidToE164(jid) {
  if (!jid) return "";
  const num = jid.split("@")[0].split(":")[0];
  return num.startsWith("+") ? num : `+${num}`;
}

function isGroupJid(jid) {
  return jid?.endsWith("@g.us") === true;
}

function broadcastSse(event, data) {
  const payload = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const client of sseClients) {
    client.write(payload);
  }
}

function extractTextFromMessage(msg) {
  const m = msg.message;
  if (!m) return "";
  if (m.conversation) return m.conversation;
  if (m.extendedTextMessage?.text) return m.extendedTextMessage.text;
  if (m.imageMessage?.caption) return m.imageMessage.caption;
  if (m.videoMessage?.caption) return m.videoMessage.caption;
  if (m.documentMessage?.caption) return m.documentMessage.caption;
  // Contact card
  if (m.contactMessage) {
    const name = m.contactMessage.displayName || "Unknown";
    return `<contact: ${name}>`;
  }
  // Media placeholders
  if (m.imageMessage) return "<media:image>";
  if (m.videoMessage) return "<media:video>";
  if (m.audioMessage) return "<media:audio>";
  if (m.documentMessage) return "<media:document>";
  if (m.stickerMessage) return "<media:sticker>";
  return "";
}

function extractQuote(msg) {
  const ctx = msg.message?.extendedTextMessage?.contextInfo;
  if (!ctx?.quotedMessage) return null;
  const text = ctx.quotedMessage.conversation
    || ctx.quotedMessage.extendedTextMessage?.text
    || ctx.quotedMessage.imageMessage?.caption
    || "";
  return {
    stanzaId: ctx.stanzaId || "",
    body: text,
    participant: ctx.participant || "",
  };
}

function extractMentions(msg) {
  const ctx = msg.message?.extendedTextMessage?.contextInfo;
  return ctx?.mentionedJid || [];
}

// ── Baileys Connection ──────────────────────────────────────────────────

async function connectWhatsApp() {
  if (!existsSync(AUTH_DIR)) mkdirSync(AUTH_DIR, { recursive: true });

  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();

  connectionStatus = "connecting";

  sock = makeWASocket({
    auth: {
      creds: state.creds,
      keys: makeCacheableSignalKeyStore(state.keys, logger),
    },
    version,
    logger,
    printQRInTerminal: false,
    browser: ["OpenClaw", "Bridge", "1.0"],
    syncFullHistory: false,
    markOnlineOnConnect: false,
  });

  // Credential persistence
  sock.ev.on("creds.update", saveCreds);

  // Connection updates (QR, open, close)
  sock.ev.on("connection.update", async (update) => {
    const { qr, connection, lastDisconnect } = update;

    if (qr) {
      currentQr = qr;
      qrcode.generate(qr, { small: true });
      broadcastSse("qr", { qr });
      logger.info("QR code generated — scan with WhatsApp");
    }

    if (connection === "open") {
      connectionStatus = "connected";
      currentQr = null;
      selfJid = sock.user?.id || null;
      selfE164 = selfJid ? jidToE164(selfJid) : null;
      logger.info({ selfJid, selfE164 }, "WhatsApp connected");
      broadcastSse("connection", { status: "connected", selfJid, selfE164 });

      // Send presence
      try { await sock.sendPresenceUpdate("available"); } catch {}
    }

    if (connection === "close") {
      connectionStatus = "disconnected";
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const loggedOut = statusCode === DisconnectReason.loggedOut;

      broadcastSse("connection", { status: "disconnected", statusCode, loggedOut });

      if (loggedOut) {
        logger.warn("Logged out — clearing auth and waiting for re-scan");
        try { rmSync(AUTH_DIR, { recursive: true, force: true }); } catch {}
      }

      // Auto-reconnect (unless logged out, then wait for explicit reconnect)
      if (!loggedOut) {
        logger.info("Reconnecting in 3s...");
        setTimeout(connectWhatsApp, 3000);
      }
    }
  });

  // Inbound messages
  sock.ev.on("messages.upsert", async (upsert) => {
    if (upsert.type !== "notify") return;

    for (const msg of upsert.messages || []) {
      const key = msg.key;
      if (!key || !key.remoteJid) continue;
      if (key.fromMe) continue;

      const remoteJid = key.remoteJid;
      if (remoteJid === "status@broadcast") continue;

      const body = extractTextFromMessage(msg);
      const isGroup = isGroupJid(remoteJid);
      const senderJid = isGroup ? key.participant : remoteJid;
      const pushName = msg.pushName || "";

      // Group metadata (cached)
      let groupSubject = "";
      let groupParticipants = [];
      if (isGroup) {
        try {
          const meta = await sock.groupMetadata(remoteJid);
          groupSubject = meta.subject || "";
          groupParticipants = (meta.participants || []).map(p => jidToE164(p.id));
        } catch {}
      }

      const quote = extractQuote(msg);
      const mentionedJids = extractMentions(msg);

      // Download media if present
      let mediaBuffer = null;
      let mediaType = null;
      let mediaFileName = null;
      const m = msg.message;
      const mediaMsg = m?.imageMessage || m?.videoMessage || m?.audioMessage
        || m?.documentMessage || m?.stickerMessage;
      if (mediaMsg) {
        mediaType = mediaMsg.mimetype || "application/octet-stream";
        mediaFileName = mediaMsg.fileName || null;
        try {
          const { downloadMediaMessage } = await import("@whiskeysockets/baileys");
          const buffer = await downloadMediaMessage(msg, "buffer", {}, {
            reuploadRequest: sock.updateMediaMessage,
            logger,
          });
          mediaBuffer = buffer.toString("base64");
        } catch (err) {
          logger.warn({ err: err.message }, "Failed to download media");
        }
      }

      // Read receipt
      try {
        await sock.readMessages([{
          remoteJid,
          id: key.id,
          participant: key.participant,
          fromMe: false,
        }]);
      } catch {}

      const event = {
        id: key.id,
        from: isGroup ? remoteJid : jidToE164(remoteJid),
        chatType: isGroup ? "group" : "direct",
        chatId: remoteJid,
        senderJid: senderJid || "",
        senderE164: senderJid ? jidToE164(senderJid) : "",
        senderName: pushName,
        body,
        timestamp: (msg.messageTimestamp || 0) * 1000,
        groupSubject,
        groupParticipants,
        mentionedJids,
        selfJid: selfJid || "",
        selfE164: selfE164 || "",
        replyTo: quote ? { id: quote.stanzaId, body: quote.body, sender: quote.participant } : null,
        media: mediaBuffer ? { data: mediaBuffer, type: mediaType, fileName: mediaFileName } : null,
      };

      broadcastSse("message", event);
    }
  });
}

// ── REST API ──────────────────────────────────────────────────────────────

// Send message (text, media, poll, reaction)
app.post("/api/send", async (req, res) => {
  if (!sock || connectionStatus !== "connected") {
    return res.status(503).json({ error: "Not connected" });
  }

  try {
    const { to, text, media, poll, reaction } = req.body;
    if (!to) return res.status(400).json({ error: "Missing 'to' field" });

    // Reaction
    if (reaction) {
      const result = await sock.sendMessage(to, {
        react: {
          text: reaction.emoji || "",
          key: {
            remoteJid: to,
            id: reaction.messageId,
            fromMe: reaction.fromMe || false,
            participant: reaction.participant,
          },
        },
      });
      return res.json({ ok: true, id: result?.key?.id });
    }

    // Poll
    if (poll) {
      const result = await sock.sendMessage(to, {
        poll: {
          name: poll.question,
          values: poll.options,
          selectableCount: poll.maxSelections || 1,
        },
      });
      return res.json({ ok: true, id: result?.key?.id });
    }

    // Composing presence before send
    try { await sock.sendPresenceUpdate("composing", to); } catch {}

    // Media
    if (media?.data) {
      const buffer = Buffer.from(media.data, "base64");
      const mimetype = media.type || "application/octet-stream";
      let content;

      if (mimetype.startsWith("image/")) {
        content = { image: buffer, caption: text || undefined, mimetype };
      } else if (mimetype.startsWith("video/")) {
        content = { video: buffer, caption: text || undefined, mimetype, gifPlayback: media.gifPlayback || false };
      } else if (mimetype.startsWith("audio/")) {
        content = { audio: buffer, ptt: media.ptt || true, mimetype };
      } else {
        content = { document: buffer, fileName: media.fileName || "file", caption: text || undefined, mimetype };
      }

      const result = await sock.sendMessage(to, content);
      return res.json({ ok: true, id: result?.key?.id });
    }

    // Plain text
    if (text) {
      const result = await sock.sendMessage(to, { text });
      return res.json({ ok: true, id: result?.key?.id });
    }

    return res.status(400).json({ error: "Nothing to send" });
  } catch (err) {
    logger.error({ err: err.message }, "Send error");
    return res.status(500).json({ error: err.message });
  }
});

// Typing presence
app.post("/api/typing", async (req, res) => {
  if (!sock || connectionStatus !== "connected") {
    return res.status(503).json({ error: "Not connected" });
  }
  try {
    const { to, stop } = req.body;
    await sock.sendPresenceUpdate(stop ? "paused" : "composing", to);
    res.json({ ok: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// Read receipt
app.post("/api/read", async (req, res) => {
  if (!sock || connectionStatus !== "connected") {
    return res.status(503).json({ error: "Not connected" });
  }
  try {
    const { jid, id, participant } = req.body;
    await sock.readMessages([{ remoteJid: jid, id, participant, fromMe: false }]);
    res.json({ ok: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// SSE event stream
app.get("/api/events", (req, res) => {
  res.writeHead(200, {
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-cache",
    Connection: "keep-alive",
  });

  // Send current status
  res.write(`event: connection\ndata: ${JSON.stringify({ status: connectionStatus, selfJid, selfE164 })}\n\n`);

  sseClients.add(res);
  req.on("close", () => sseClients.delete(res));
});

// QR code
app.get("/api/qr", (req, res) => {
  if (connectionStatus === "connected") {
    return res.json({ status: "connected", qr: null });
  }
  res.json({ status: connectionStatus, qr: currentQr });
});

// Status
app.get("/api/status", (req, res) => {
  res.json({
    status: connectionStatus,
    selfJid,
    selfE164,
    hasQr: !!currentQr,
  });
});

// Logout
app.post("/api/logout", async (req, res) => {
  try {
    if (sock) {
      await sock.logout();
    }
    try { rmSync(AUTH_DIR, { recursive: true, force: true }); } catch {}
    connectionStatus = "disconnected";
    res.json({ ok: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// Reconnect
app.post("/api/reconnect", async (req, res) => {
  try {
    if (sock) {
      try { sock.ws?.close(); } catch {}
    }
    await connectWhatsApp();
    res.json({ ok: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// Group metadata
app.get("/api/groups/:jid", async (req, res) => {
  if (!sock || connectionStatus !== "connected") {
    return res.status(503).json({ error: "Not connected" });
  }
  try {
    const meta = await sock.groupMetadata(req.params.jid);
    res.json(meta);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ── Start ─────────────────────────────────────────────────────────────────

app.listen(PORT, () => {
  logger.info({ port: PORT, authDir: AUTH_DIR }, "WhatsApp Bridge listening");
  connectWhatsApp().catch((err) => {
    logger.error({ err: err.message }, "Failed to connect");
  });
});
