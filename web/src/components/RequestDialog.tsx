import { useState, useEffect, type FormEvent } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import type { RequestReason, VodEntry } from "@/types"

interface RequestDialogProps {
  vod: VodEntry | null
  open: boolean
  onOpenChange: (open: boolean) => void
  onSubmitted: (videoId: string, message: string) => void
  onError: (message: string) => void
}

const REASON_OPTIONS: { value: RequestReason; label: string }[] = [
  { value: "blocked_no_mirror", label: "VOD bloquée sans miroir actif" },
  { value: "mirror_expired", label: "Lien Transfer.it / Gofile expiré" },
  { value: "missing_chat", label: "Archive chat manquante" },
  { value: "other", label: "Autre problème" },
]

function defaultReasonFor(vod: VodEntry | null): RequestReason {
  if (!vod) return "blocked_no_mirror"
  if (vod.is_blocked || vod.is_mirror_only) {
    return vod.transferit_url || vod.gofile_url || vod.buzzheavier_url ? "mirror_expired" : "blocked_no_mirror"
  }
  return "other"
}

export function RequestDialog({
  vod,
  open,
  onOpenChange,
  onSubmitted,
  onError,
}: RequestDialogProps) {
  const [reason, setReason] = useState<RequestReason>("blocked_no_mirror")
  const [message, setMessage] = useState("")
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    if (open && vod) {
      setReason(defaultReasonFor(vod))
      setMessage("")
    }
  }, [open, vod])

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (!vod) return
    setSubmitting(true)
    try {
      const res = await fetch("/api/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          yt_video_id: vod.yt_video_id,
          streamer: vod.streamer,
          title: vod.title,
          reason,
          message: message.trim(),
        }),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        throw new Error(data.detail || data.message || `Erreur ${res.status}`)
      }
      onOpenChange(false)
      onSubmitted(vod.yt_video_id, data.message || "Demande envoyée.")
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Impossible d'envoyer la demande."
      onError(msg)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Demander une VOD</DialogTitle>
          <DialogDescription className="truncate pr-6">
            {vod ? `${vod.streamer} · ${vod.title}` : ""}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3.5">
          <div className="space-y-1.5">
            <label htmlFor="req-reason" className="text-xs font-medium text-muted-foreground">
              Motif
            </label>
            <select
              id="req-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value as RequestReason)}
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              {REASON_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="req-message" className="text-xs font-medium text-muted-foreground">
              Message (optionnel)
            </label>
            <Textarea
              id="req-message"
              rows={3}
              maxLength={300}
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              placeholder="Précise si besoin (lien expiré, souci de lecture...)"
            />
          </div>

          <div className="flex justify-end gap-2 pt-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-8"
              onClick={() => onOpenChange(false)}
            >
              Annuler
            </Button>
            <Button type="submit" size="sm" className="h-8" disabled={submitting}>
              {submitting ? "Envoi..." : "Envoyer"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
