const REASON_LABELS = {
  blocked_no_mirror: "VOD bloquée sans miroir actif",
  mirror_expired: "Lien Transfer.it / Gofile expiré",
  missing_chat: "Archive chat manquante",
  other: "Autre problème",
}

const VIDEO_ID_RE = /^[A-Za-z0-9_-]{6,64}$/

async function sha256Hex(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text))
  return Array.from(new Uint8Array(buf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("")
}

function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  })
}

function sanitizeDiscordText(text, maxLen = 300) {
  return String(text || "")
    .replace(/[\x00-\x1f\x7f]+/g, " ")
    .replace(/```/g, "'''")
    .replace(/\[/g, "(")
    .replace(/\]/g, ")")
    .replace(/</g, "‹")
    .replace(/>/g, "›")
    .replace(/@/g, "@\u200b")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLen)
}

export async function onRequestPost(context) {
  const { request, env } = context
  const webhookUrl = String(env.DISCORD_WEBHOOK_URL || "").trim()
  const userId = String(env.DISCORD_USER_ID || "").trim()

  if (!webhookUrl) {
    return jsonResponse({ detail: "Service de demande non configuré." }, 503)
  }

  const contentType = (request.headers.get("Content-Type") || "").toLowerCase()
  if (!contentType.includes("application/json")) {
    return jsonResponse({ detail: "Content-Type application/json requis." }, 415)
  }

  const reqUrl = new URL(request.url)
  const sfs = (request.headers.get("Sec-Fetch-Site") || "").trim().toLowerCase()
  if (sfs && sfs !== "same-origin") {
    return jsonResponse({ detail: "Requête cross-origin bloquée." }, 403)
  }
  const origin = (request.headers.get("Origin") || "").trim()
  if (origin) {
    try {
      if (new URL(origin).origin !== reqUrl.origin) {
        return jsonResponse({ detail: "Requête cross-origin bloquée." }, 403)
      }
    } catch {
      return jsonResponse({ detail: "Requête cross-origin bloquée." }, 403)
    }
  }

  let body
  try {
    body = await request.json()
  } catch {
    return jsonResponse({ detail: "Requête JSON invalide." }, 400)
  }

  const videoId = String(body.yt_video_id || "").trim()
  if (!VIDEO_ID_RE.test(videoId)) {
    return jsonResponse({ detail: "Identifiant vidéo invalide." }, 400)
  }

  // Verify video exists in the authoritative catalog.json (ignores client streamer/title)
  let vod = null
  try {
    const catRes = await env.ASSETS.fetch(new Request(new URL("/catalog.json", request.url)))
    if (!catRes.ok) {
      return jsonResponse({ detail: "Catalogue temporairement indisponible." }, 503)
    }
    const catalog = await catRes.json()
    const vods = Array.isArray(catalog?.vods) ? catalog.vods : []
    vod = vods.find((v) => v && v.yt_video_id === videoId) || null
  } catch {
    return jsonResponse({ detail: "Catalogue temporairement indisponible." }, 503)
  }

  if (!vod) {
    return jsonResponse({ detail: "VOD introuvable." }, 404)
  }

  const streamer = sanitizeDiscordText(vod.streamer || "Inconnu", 48)
  const title = sanitizeDiscordText(vod.title || "VOD", 200)
  const reasonKey = String(body.reason || "blocked_no_mirror").trim()
  const reasonLabel = REASON_LABELS[reasonKey] || REASON_LABELS.other
  const message = sanitizeDiscordText(body.message || "", 300)

  const cache = caches.default
  const dedupKey = new Request(`https://cache.local/vod-req/vid/${videoId}`)
  const existingVid = await cache.match(dedupKey)
  if (existingVid) {
    return jsonResponse({
      status: "already_requested",
      message: "Une demande est déjà en cours pour cette VOD.",
    })
  }

  const rawIp = request.headers.get("CF-Connecting-IP") || "unknown"
  const salt = String(env.PUBLIC_REQUEST_SALT || "vod-archive-req").trim()
  const ipHash = (await sha256Hex(`${salt}:${rawIp}`)).slice(0, 24)
  const ipKey = new Request(`https://cache.local/vod-req/ip/${ipHash}`)
  let ipCount = 0
  const ipHit = await cache.match(ipKey)
  if (ipHit) {
    ipCount = parseInt((await ipHit.text()) || "0", 10) || 0
    if (ipCount >= 3) {
      return jsonResponse(
        { detail: "Trop de demandes récentes. Merci de patienter avant de réessayer." },
        429
      )
    }
  }

  const prefix = userId ? `<@${userId}> ` : ""
  const isMirrorOnly = Boolean(vod.is_mirror_only) || videoId.startsWith("mirror_")
  const lines = [
    `${prefix}[${streamer}] Nouvelle demande pour « ${title} »`,
    `**Motif** : ${reasonLabel}`,
  ]
  if (!isMirrorOnly) {
    lines.push(`**YouTube** : https://youtu.be/${videoId}`)
  }
  if (message) {
    lines.push(`**Message** : ${message.replace(/```/g, "'''")}`)
  }

  const payload = {
    content: lines.join("\n").slice(0, 1900),
    allowed_mentions: userId ? { users: [userId] } : { parse: [] },
  }

  const discordRes = await fetch(webhookUrl, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "User-Agent": "TwitchDVR-Bot/1.0",
    },
    body: JSON.stringify(payload),
  })

  if (!discordRes.ok) {
    return jsonResponse({ detail: "Échec de l'envoi de la demande." }, 502)
  }

  await cache.put(
    dedupKey,
    new Response("1", { headers: { "Cache-Control": "max-age=21600" } })
  )
  await cache.put(
    ipKey,
    new Response(String(ipCount + 1), { headers: { "Cache-Control": "max-age=3600" } })
  )

  return jsonResponse({
    status: "ok",
    message: "Demande envoyée ! Merci pour le signalement.",
  })
}
