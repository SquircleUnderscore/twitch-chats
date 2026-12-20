const REASON_LABELS = {
  blocked_no_mirror: "VOD bloquée sans miroir actif",
  mirror_expired: "Lien Buzzheavier / Gofile expiré",
  missing_chat: "Archive chat manquante",
  other: "Autre problème",
}

const VIDEO_ID_RE = /^[A-Za-z0-9_-]{6,20}$/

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

export async function onRequestPost(context) {
  const { request, env } = context
  const webhookUrl = String(env.DISCORD_WEBHOOK_URL || "").trim()
  const userId = String(env.DISCORD_USER_ID || "").trim()

  if (!webhookUrl) {
    return jsonResponse({ detail: "Service de demande non configuré." }, 503)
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

  const streamer = String(body.streamer || "Inconnu").trim().slice(0, 48)
  const title = String(body.title || "VOD").trim().slice(0, 200)
  const reasonKey = String(body.reason || "blocked_no_mirror").trim()
  const reasonLabel = REASON_LABELS[reasonKey] || REASON_LABELS.other
  const message = String(body.message || "").trim().slice(0, 300)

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
  const lines = [
    `${prefix}[${streamer}] Nouvelle demande pour « ${title} »`,
    `**Motif** : ${reasonLabel}`,
    `**YouTube** : https://youtu.be/${videoId}`,
  ]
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
