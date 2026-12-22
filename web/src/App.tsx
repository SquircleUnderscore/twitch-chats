import { useEffect, useMemo, useRef, useState } from "react"
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Download,
  ExternalLink,
  Flag,
  Info,
  Moon,
  MoreHorizontal,
  Search,
  SlidersHorizontal,
  Sun,
  X,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Separator } from "@/components/ui/separator"
import { RequestDialog } from "@/components/RequestDialog"
import { cn } from "@/lib/utils"
import type { CatalogData, SortMode, StatusFilter, TitleHistoryEntry, VodEntry } from "@/types"

const PER_PAGE_OPTIONS = [15, 30, 50, 100] as const
const STORAGE_PER_PAGE_KEY = "vod_per_page"
const STORAGE_DISMISSED_ANNOUNCEMENT_KEY = "vod_dismissed_announcement"
const STORAGE_REQUESTS_KEY = "vod_requested_ids"
const STORAGE_THEME_KEY = "vod_theme"
const TRANSFERIT_RETENTION_DAYS = 90
const BUZZHEAVIER_RETENTION_DAYS = 60
const GOFILE_RETENTION_DAYS = 10

function formatDuration(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0))
  if (!s) return ""
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`
  return `${m}:${String(r).padStart(2, "0")}`
}

function mirrorCountdown(mirroredAt: number | null, retentionDays: number): string {
  if (!mirroredAt) return ""
  const expiresAt = mirroredAt + retentionDays * 86400
  const remSec = expiresAt - Date.now() / 1000
  if (remSec <= 0) return "expiré ?"
  if (remSec >= 86400) return `~${Math.ceil(remSec / 86400)}j`
  return `~${Math.max(1, Math.ceil(remSec / 3600))}h`
}

function safeHttpsUrl(raw?: string | null): string {
  const val = String(raw || "").trim()
  if (!val) return ""
  try {
    const parsed = new URL(val)
    return parsed.protocol === "https:" ? parsed.href : ""
  } catch {
    return ""
  }
}

function extractYear(vod: VodEntry): string {
  const ds = (vod.date_str || "").trim()
  if (ds.length >= 10 && /^\d{4}$/.test(ds.slice(-4))) return ds.slice(-4)
  if (vod.published_at > 0) {
    return String(new Date(vod.published_at * 1000).getUTCFullYear())
  }
  return ""
}

function TitleHistoryBadge({
  history,
  ytVideoId,
  isMirrorOnly,
}: {
  history: TitleHistoryEntry[]
  ytVideoId: string
  isMirrorOnly: boolean
}) {
  const [open, setOpen] = useState(false)
  const leaveTimer = useRef<number | null>(null)

  function cancelClose() {
    if (leaveTimer.current) {
      window.clearTimeout(leaveTimer.current)
      leaveTimer.current = null
    }
  }

  function scheduleClose() {
    cancelClose()
    leaveTimer.current = window.setTimeout(() => setOpen(false), 120)
  }

  useEffect(() => {
    return () => cancelClose()
  }, [])

  if (history.length <= 1) return null

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          onMouseEnter={() => {
            cancelClose()
            setOpen(true)
          }}
          onMouseLeave={scheduleClose}
          onClick={(e) => {
            e.stopPropagation()
            setOpen((prev) => !prev)
          }}
          aria-label={`Historique des titres (${history.length})`}
          className="inline-flex shrink-0 items-center rounded border border-border bg-muted/60 px-1.5 py-0.5 text-[10px] font-medium leading-none tabular-nums text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          1/{history.length}
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        sideOffset={6}
        onMouseEnter={cancelClose}
        onMouseLeave={scheduleClose}
        className="w-80 p-2.5 sm:w-96"
      >
        <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">
          Historique des titres ({history.length})
        </div>
        <div className="space-y-1.5">
          {history.map((entry, idx) => {
            const catLabel =
              entry.category && entry.category.trim().toLowerCase() !== "just chatting"
                ? entry.category.trim()
                : ""
            const tsHref =
              !isMirrorOnly && ytVideoId
                ? `https://youtu.be/${encodeURIComponent(ytVideoId)}?t=${Math.max(0, Math.floor(entry.seconds || 0))}`
                : ""
            return (
              <div
                key={`${entry.seconds}-${idx}`}
                className="flex items-start gap-2 rounded-sm px-1.5 py-1 text-xs hover:bg-muted/50"
              >
                <span className="mt-0.5 shrink-0 font-mono text-[10px] tabular-nums text-muted-foreground">
                  {idx + 1}/{history.length}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
                    {tsHref ? (
                      <a
                        href={tsHref}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="font-mono text-[11px] tabular-nums text-muted-foreground hover:text-foreground hover:underline"
                      >
                        {entry.time}
                      </a>
                    ) : (
                      <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                        {entry.time}
                      </span>
                    )}
                    {catLabel && (
                      <span className="truncate text-[10px] text-muted-foreground/80">
                        · {catLabel}
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 leading-snug text-foreground">{entry.title}</div>
                </div>
              </div>
            )
          })}
        </div>
      </PopoverContent>
    </Popover>
  )
}

export default function App() {
  const [dark, setDark] = useState(() => {
    const saved = localStorage.getItem(STORAGE_THEME_KEY)
    if (saved) return saved === "dark"
    return true
  })

  const [catalog, setCatalog] = useState<CatalogData | null>(null)
  const [loadError, setLoadError] = useState("")

  const [query, setQuery] = useState("")
  const [streamer, setStreamer] = useState("")
  const [status, setStatus] = useState<StatusFilter>("all")
  const [category, setCategory] = useState("")
  const [year, setYear] = useState("")
  const [sort, setSort] = useState<SortMode>("newest")
  const [page, setPage] = useState(1)
  const [perPage, setPerPage] = useState<number>(() => {
    try {
      const saved = parseInt(localStorage.getItem(STORAGE_PER_PAGE_KEY) || "", 10)
      if ((PER_PAGE_OPTIONS as readonly number[]).includes(saved)) return saved
    } catch {
      // ignore storage errors
    }
    return 30
  })
  const [dismissedAnnouncement, setDismissedAnnouncement] = useState<string>(() => {
    try {
      return localStorage.getItem(STORAGE_DISMISSED_ANNOUNCEMENT_KEY) || ""
    } catch {
      return ""
    }
  })

  const [streamerOpen, setStreamerOpen] = useState(false)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [reqVod, setReqVod] = useState<VodEntry | null>(null)
  const [sessionRequested, setSessionRequested] = useState<Set<string>>(() => new Set())
  const [toast, setToast] = useState<{ text: string; error?: boolean } | null>(null)

  const searchRef = useRef<HTMLInputElement>(null)
  const toastTimer = useRef<number | null>(null)

  function showToast(text: string, error = false) {
    setToast({ text, error })
    if (toastTimer.current) window.clearTimeout(toastTimer.current)
    toastTimer.current = window.setTimeout(() => setToast(null), 3500)
  }

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark)
    localStorage.setItem(STORAGE_THEME_KEY, dark ? "dark" : "light")
  }, [dark])

  function fetchCatalog() {
    fetch("/catalog.json", { cache: "no-cache" })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json() as Promise<CatalogData>
      })
      .then((data) => {
        setCatalog(data)
        setLoadError("")
      })
      .catch(() => setLoadError("Impossible de charger le catalogue."))
  }

  useEffect(() => {
    try {
      localStorage.removeItem(STORAGE_REQUESTS_KEY)
    } catch {
      // ignore storage errors
    }
    fetchCatalog()
    const onFocus = () => fetchCatalog()
    window.addEventListener("focus", onFocus)
    return () => window.removeEventListener("focus", onFocus)
  }, [])

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const tag = (document.activeElement?.tagName || "").toUpperCase()
      if (e.key === "/" && tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
        e.preventDefault()
        searchRef.current?.focus()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  const defaultStreamers = useMemo(
    () => (catalog?.streamers || []).filter((s) => s.default_visible !== false),
    [catalog]
  )

  const optInStreamers = useMemo(
    () => (catalog?.streamers || []).filter((s) => s.default_visible === false),
    [catalog]
  )

  const defaultVisibleSet = useMemo(() => {
    const set = new Set<string>()
    for (const s of defaultStreamers) set.add(s.name.toLowerCase())
    return set
  }, [defaultStreamers])

  const defaultVodCount = useMemo(() => {
    const source = catalog?.vods || []
    if (defaultVisibleSet.size === 0) return source.length
    return source.filter((v) => defaultVisibleSet.has(v.streamer.toLowerCase())).length
  }, [catalog, defaultVisibleSet])

  const scopedVods = useMemo(() => {
    const source = catalog?.vods || []
    if (streamer) {
      return source.filter((v) => v.streamer.toLowerCase() === streamer.toLowerCase())
    }
    if (defaultVisibleSet.size > 0) {
      return source.filter((v) => defaultVisibleSet.has(v.streamer.toLowerCase()))
    }
    return source
  }, [catalog, streamer, defaultVisibleSet])

  const availableYears = useMemo(() => {
    const yrs = new Set<string>()
    for (const v of scopedVods) {
      const y = extractYear(v)
      if (y) yrs.add(y)
    }
    return Array.from(yrs).sort((a, b) => b.localeCompare(a))
  }, [scopedVods])

  const availableCategories = useMemo(() => {
    const counts = new Map<string, { label: string; count: number }>()
    for (const v of scopedVods) {
      for (const c of v.categories || []) {
        const clean = String(c || "").trim()
        if (!clean) continue
        const key = clean.toLowerCase()
        const prev = counts.get(key)
        if (prev) prev.count += 1
        else counts.set(key, { label: clean, count: 1 })
      }
    }
    return Array.from(counts.values())
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
      .map((x) => x.label)
  }, [scopedVods])

  const filteredVods = useMemo(() => {
    const tokens = query
      .trim()
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean)

    const out = scopedVods.filter((v) => {
      if (status === "available" && v.is_blocked) return false
      if (status === "blocked" && !v.is_blocked) return false
      if (status === "with_chat" && !v.chat_gh_url) return false
      if (category) {
        const target = category.toLowerCase()
        if (!(v.categories || []).some((c) => c.toLowerCase() === target)) return false
      }
      if (year && extractYear(v) !== year) return false
      if (tokens.length > 0) {
        const catsText = (v.categories || []).join(" ")
        const histText = (v.title_history || []).map((h) => h.title).join(" ")
        const hay = `${v.title} ${histText} ${v.streamer} ${v.date_str} ${catsText}`.toLowerCase()
        for (const tok of tokens) {
          if (!hay.includes(tok)) return false
        }
      }
      return true
    })

    if (sort === "oldest") {
      return [...out].sort((a, b) => a.published_at - b.published_at)
    }
    if (sort === "longest") {
      return [...out].sort((a, b) => b.duration_seconds - a.duration_seconds || b.published_at - a.published_at)
    }
    return [...out].sort((a, b) => b.published_at - a.published_at)
  }, [scopedVods, query, status, category, year, sort])

  const totalPages = Math.max(1, Math.ceil(filteredVods.length / perPage))
  const safePage = Math.min(page, totalPages)
  const pageItems = useMemo(() => {
    const start = (safePage - 1) * perPage
    return filteredVods.slice(start, start + perPage)
  }, [filteredVods, safePage, perPage])

  const activeFilterCount =
    (status !== "all" ? 1 : 0) +
    (category !== "" ? 1 : 0) +
    (year !== "" ? 1 : 0) +
    (sort !== "newest" ? 1 : 0)
  const hasAnyFilter = Boolean(query.trim() || streamer || activeFilterCount > 0)

  function resetAll() {
    setQuery("")
    setStreamer("")
    setStatus("all")
    setCategory("")
    setYear("")
    setSort("newest")
    setPage(1)
  }

  const openRequestedIds = useMemo(() => {
    if (Array.isArray(catalog?.open_request_ids)) {
      return new Set(catalog.open_request_ids)
    }
    return sessionRequested
  }, [catalog, sessionRequested])

  function markRequested(videoId: string) {
    if (Array.isArray(catalog?.open_request_ids)) {
      fetchCatalog()
      return
    }
    setSessionRequested((prev) => {
      const next = new Set(prev)
      next.add(videoId)
      return next
    })
  }

  const announcementText = (catalog?.announcement || "").trim()
  const announcementLines = announcementText ? announcementText.split(/\r?\n/) : []
  const announcementFirstLine = announcementLines[0] || ""
  const announcementRest = announcementLines.slice(1).join("\n").trim()
  const showAnnouncement = Boolean(
    announcementText && dismissedAnnouncement !== announcementText
  )

  function dismissAnnouncement() {
    setDismissedAnnouncement(announcementText)
    try {
      localStorage.setItem(STORAGE_DISMISSED_ANNOUNCEMENT_KEY, announcementText)
    } catch {
      // ignore storage errors
    }
  }

  return (
    <div className="min-h-screen bg-background text-foreground">
      {/* Slim header */}
      <header className="sticky top-0 z-40 border-b border-border bg-background/90 backdrop-blur">
        <div className="mx-auto flex h-12 max-w-5xl items-center justify-between px-4">
          <button
            type="button"
            onClick={resetAll}
            className="text-sm font-semibold tracking-tight text-foreground transition-opacity hover:opacity-80"
          >
            VOD Archive
          </button>

          <nav className="flex items-center gap-1">
            {safeHttpsUrl(catalog?.general_playlist_url) && (
              <a
                href={safeHttpsUrl(catalog?.general_playlist_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="px-2.5 py-1.5 text-xs text-muted-foreground transition-colors hover:text-foreground"
              >
                Playlist
              </a>
            )}
            {safeHttpsUrl(catalog?.chat_repo_url) && (
              <a
                href={safeHttpsUrl(catalog?.chat_repo_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="px-2.5 py-1.5 text-xs text-muted-foreground transition-colors hover:text-foreground"
              >
                Script Chat
              </a>
            )}
            <Button
              variant="ghost"
              size="icon"
              onClick={() => setDark((d) => !d)}
              aria-label="Basculer thème"
              title={dark ? "Mode clair" : "Mode sombre"}
              className="ml-1 text-muted-foreground hover:text-foreground"
            >
              {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </Button>
          </nav>
        </div>
      </header>

      {/* Main */}
      <main className="mx-auto max-w-5xl px-4 py-5">
        {showAnnouncement && (
          <div className="mb-3 flex items-start justify-between gap-3 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            <div className="flex min-w-0 items-start gap-2">
              <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-orange-500 dark:text-orange-400" />
              <div className="min-w-0 leading-relaxed">
                <div className="font-medium text-orange-500 dark:text-orange-400">
                  {announcementFirstLine}
                </div>
                {announcementRest && (
                  <div className="mt-0.5 whitespace-pre-line text-muted-foreground">
                    {announcementRest}
                  </div>
                )}
              </div>
            </div>
            <button
              type="button"
              onClick={dismissAnnouncement}
              aria-label="Fermer l'annonce"
              title="Ne plus afficher"
              className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Single unified search bar with inline filters */}
        <div className="mb-4 flex h-10 items-center gap-1.5 rounded-md border border-input bg-background px-2.5 focus-within:ring-1 focus-within:ring-ring">
          <Search className="h-4 w-4 shrink-0 text-muted-foreground" />
          <input
            ref={searchRef}
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value)
              setPage(1)
            }}
            placeholder="Rechercher un titre, un streamer, une date..."
            className="h-full min-w-0 flex-1 bg-transparent text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
          />

          {hasAnyFilter && (
            <button
              type="button"
              onClick={resetAll}
              aria-label="Effacer les filtres"
              title="Tout effacer"
              className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}

          <Separator orientation="vertical" className="mx-0.5 h-5" />

          {/* Inline Streamer Popover */}
          <Popover open={streamerOpen} onOpenChange={setStreamerOpen}>
            <PopoverTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className={cn(
                  "h-7 gap-1 px-2 text-xs font-normal",
                  streamer ? "text-foreground" : "text-muted-foreground"
                )}
              >
                <span className="max-w-[116px] truncate">{streamer || "Zawa Général"}</span>
                <ChevronDown className="h-3.5 w-3.5 opacity-60" />
              </Button>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-56 p-1">
              <button
                type="button"
                onClick={() => {
                  setStreamer("")
                  setCategory("")
                  setPage(1)
                  setStreamerOpen(false)
                }}
                className={cn(
                  "flex w-full items-center justify-between rounded-sm px-2 py-1.5 text-xs hover:bg-accent",
                  streamer === "" && "bg-accent font-medium"
                )}
              >
                <span className="flex items-center gap-2">
                  <Check className={cn("h-3.5 w-3.5", streamer === "" ? "opacity-100" : "opacity-0")} />
                  Zawa Général
                </span>
                <span className="tabular-nums text-muted-foreground">
                  {defaultVodCount}
                </span>
              </button>
              {defaultStreamers.map((s) => (
                <button
                  key={s.name}
                  type="button"
                  onClick={() => {
                    setStreamer(s.name)
                    setCategory("")
                    setPage(1)
                    setStreamerOpen(false)
                  }}
                  className={cn(
                    "flex w-full items-center justify-between rounded-sm px-2 py-1.5 text-xs hover:bg-accent",
                    streamer === s.name && "bg-accent font-medium"
                  )}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <Check
                      className={cn(
                        "h-3.5 w-3.5 shrink-0",
                        streamer === s.name ? "opacity-100" : "opacity-0"
                      )}
                    />
                    <span className="truncate">{s.name}</span>
                  </span>
                  <span className="ml-2 tabular-nums text-muted-foreground">{s.vod_count}</span>
                </button>
              ))}
              {optInStreamers.length > 0 && (
                <>
                  <Separator className="my-1" />
                  <div className="px-2 py-1 text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                    Autres
                  </div>
                  {optInStreamers.map((s) => (
                    <button
                      key={s.name}
                      type="button"
                      onClick={() => {
                        setStreamer(s.name)
                        setCategory("")
                        setPage(1)
                        setStreamerOpen(false)
                      }}
                      className={cn(
                        "flex w-full items-center justify-between rounded-sm px-2 py-1.5 text-xs hover:bg-accent",
                        streamer === s.name && "bg-accent font-medium"
                      )}
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <Check
                          className={cn(
                            "h-3.5 w-3.5 shrink-0",
                            streamer === s.name ? "opacity-100" : "opacity-0"
                          )}
                        />
                        <span className="truncate">{s.name}</span>
                      </span>
                      <span className="ml-2 tabular-nums text-muted-foreground">{s.vod_count}</span>
                    </button>
                  ))}
                </>
              )}
            </PopoverContent>
          </Popover>

          {/* Inline Filters Popover */}
          <Popover open={filtersOpen} onOpenChange={setFiltersOpen}>
            <PopoverTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className={cn(
                  "h-7 gap-1 px-2 text-xs font-normal",
                  activeFilterCount > 0 ? "text-foreground" : "text-muted-foreground"
                )}
              >
                <SlidersHorizontal className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Filtres</span>
                {activeFilterCount > 0 && (
                  <span className="inline-flex h-4 min-w-[16px] items-center justify-center rounded-sm bg-secondary px-1 text-[10px] font-medium tabular-nums text-secondary-foreground">
                    {activeFilterCount}
                  </span>
                )}
              </Button>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-64 space-y-3 p-3">
              <div className="space-y-1.5">
                <span className="text-[11px] font-medium text-muted-foreground">Statut</span>
                <div className="grid grid-cols-2 gap-1">
                  {(
                    [
                      ["all", "Toutes"],
                      ["available", "Disponibles"],
                      ["blocked", "Bloquées"],
                      ["with_chat", "Avec chat"],
                    ] as const
                  ).map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      onClick={() => {
                        setStatus(val)
                        setPage(1)
                      }}
                      className={cn(
                        "rounded-md border px-2 py-1 text-left text-xs transition-colors",
                        status === val
                          ? "border-primary bg-secondary font-medium text-foreground"
                          : "border-border text-muted-foreground hover:bg-accent hover:text-foreground"
                      )}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              {availableCategories.length > 0 && (
                <div className="space-y-1.5">
                  <label htmlFor="flt-category" className="text-[11px] font-medium text-muted-foreground">
                    Catégorie
                  </label>
                  <select
                    id="flt-category"
                    value={category}
                    onChange={(e) => {
                      setCategory(e.target.value)
                      setPage(1)
                    }}
                    className="flex h-8 w-full rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  >
                    <option value="">Toutes</option>
                    {availableCategories.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {availableYears.length > 0 && (
                <div className="space-y-1.5">
                  <label htmlFor="flt-year" className="text-[11px] font-medium text-muted-foreground">
                    Année
                  </label>
                  <select
                    id="flt-year"
                    value={year}
                    onChange={(e) => {
                      setYear(e.target.value)
                      setPage(1)
                    }}
                    className="flex h-8 w-full rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  >
                    <option value="">Toutes</option>
                    {availableYears.map((y) => (
                      <option key={y} value={y}>
                        {y}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="space-y-1.5">
                <label htmlFor="flt-sort" className="text-[11px] font-medium text-muted-foreground">
                  Tri
                </label>
                <select
                  id="flt-sort"
                  value={sort}
                  onChange={(e) => {
                    setSort(e.target.value as SortMode)
                    setPage(1)
                  }}
                  className="flex h-8 w-full rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <option value="newest">Plus récentes</option>
                  <option value="oldest">Plus anciennes</option>
                  <option value="longest">Plus longues</option>
                </select>
              </div>

              {activeFilterCount > 0 && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="w-full justify-center text-xs text-muted-foreground"
                  onClick={() => {
                    setStatus("all")
                    setCategory("")
                    setYear("")
                    setSort("newest")
                    setPage(1)
                  }}
                >
                  Réinitialiser les filtres
                </Button>
              )}
            </PopoverContent>
          </Popover>
        </div>

        {/* List-only compact data table */}
        {loadError ? (
          <div className="rounded-lg border border-border px-4 py-12 text-center text-sm text-muted-foreground">
            {loadError}
          </div>
        ) : !catalog ? (
          <div className="divide-y divide-border rounded-lg border border-border bg-card">
            {Array.from({ length: 8 }).map((_, i) => (
              <div key={i} className="flex items-center gap-3.5 px-3.5 py-2.5">
                <div className="aspect-video w-28 shrink-0 animate-pulse rounded bg-muted sm:w-32" />
                <div className="flex-1 space-y-2">
                  <div className="h-3.5 w-3/4 animate-pulse rounded bg-muted" />
                  <div className="h-3 w-1/3 animate-pulse rounded bg-muted" />
                </div>
              </div>
            ))}
          </div>
        ) : pageItems.length === 0 ? (
          <div className="rounded-lg border border-border px-4 py-12 text-center">
            <p className="text-sm text-muted-foreground">Aucune VOD ne correspond à ta recherche.</p>
            {hasAnyFilter && (
              <Button variant="outline" size="sm" className="mt-3" onClick={resetAll}>
                Réinitialiser
              </Button>
            )}
          </div>
        ) : (
          <div className="divide-y divide-border rounded-lg border border-border bg-card">
            {pageItems.map((vod) => {
              const isMirrorOnly = Boolean(vod.is_mirror_only) || vod.yt_video_id.startsWith("mirror_")
              const ytUrl = isMirrorOnly ? "" : `https://youtu.be/${encodeURIComponent(vod.yt_video_id)}`
              const primaryHref = ytUrl || safeHttpsUrl(vod.transferit_url) || safeHttpsUrl(vod.gofile_url) || "#"
              const thumbUrl = safeHttpsUrl(vod.thumbnail_url)
              const tiUrl = safeHttpsUrl(vod.transferit_url)
              const bhUrl = safeHttpsUrl(vod.buzzheavier_url)
              const gfUrl = safeHttpsUrl(vod.gofile_url)
              const chatUrl = safeHttpsUrl(vod.chat_gh_url)
              const displayCats = (vod.categories || []).filter(
                (c) => c.trim().toLowerCase() !== "just chatting"
              )
              const catText = displayCats.slice(0, 2).join(", ")
              const titleHistory = vod.title_history || []
              const dur = formatDuration(vod.duration_seconds)
              const tiCd = tiUrl
                ? mirrorCountdown(vod.mirrored_at, TRANSFERIT_RETENTION_DAYS)
                : ""
              const bhCd = bhUrl
                ? mirrorCountdown(vod.mirrored_at, BUZZHEAVIER_RETENTION_DAYS)
                : ""
              const gfCd = gfUrl
                ? mirrorCountdown(vod.mirrored_at, GOFILE_RETENTION_DAYS)
                : ""
              const isRequested = openRequestedIds.has(vod.yt_video_id)

              return (
                <div
                  key={vod.yt_video_id}
                  className="flex flex-col gap-2.5 px-3.5 py-2.5 transition-colors hover:bg-muted/40 sm:flex-row sm:items-center sm:gap-4"
                >
                  <div className="flex min-w-0 flex-1 items-center gap-3.5">
                    <a
                      href={primaryHref}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="relative aspect-video w-28 shrink-0 overflow-hidden rounded border border-border/60 bg-muted sm:w-32"
                    >
                      {thumbUrl && (
                        <img
                          src={thumbUrl}
                          alt=""
                          loading="lazy"
                          decoding="async"
                          className="h-full w-full object-cover"
                        />
                      )}
                      {dur && (
                        <span className="absolute bottom-1 right-1 rounded bg-black/80 px-1 py-0.5 text-[10px] font-medium leading-none tabular-nums text-zinc-100">
                          {dur}
                        </span>
                      )}
                    </a>

                    <div className="min-w-0 flex-1">
                      <div className="flex min-w-0 items-center gap-1.5">
                        <a
                          href={primaryHref}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="min-w-0 line-clamp-2 text-sm font-medium leading-snug text-foreground hover:underline sm:line-clamp-1"
                          title={vod.title}
                        >
                          {vod.title}
                        </a>
                        {titleHistory.length > 1 && (
                          <TitleHistoryBadge
                            history={titleHistory}
                            ytVideoId={vod.yt_video_id}
                            isMirrorOnly={isMirrorOnly}
                          />
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
                        <span className="font-medium text-foreground/80">{vod.streamer}</span>
                        {vod.date_str && (
                          <>
                            <span aria-hidden="true">·</span>
                            <span className="tabular-nums">{vod.date_str}</span>
                          </>
                        )}
                        {catText && (
                          <>
                            <span aria-hidden="true">·</span>
                            <span className="truncate">{catText}</span>
                          </>
                        )}
                        {vod.is_blocked && !isMirrorOnly && (
                          <>
                            <span aria-hidden="true">·</span>
                            <span className="text-destructive">Bloqué</span>
                          </>
                        )}
                        {isMirrorOnly && (
                          <>
                            <span aria-hidden="true">·</span>
                            <span>Miroir uniquement</span>
                          </>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Uniform monochrome actions */}
                  <div className="flex shrink-0 flex-wrap items-center gap-1.5 sm:flex-nowrap">
                    {!vod.is_blocked && ytUrl && (
                      <Button variant="outline" size="sm" className="bg-zinc-200/75 font-normal hover:bg-zinc-200 dark:bg-zinc-800/90 dark:hover:bg-zinc-700/90" asChild>
                        <a href={ytUrl} target="_blank" rel="noopener noreferrer">
                          YouTube
                        </a>
                      </Button>
                    )}

                    {vod.is_blocked && tiUrl && (
                      <Button variant="outline" size="sm" className="bg-zinc-200/75 font-normal hover:bg-zinc-200 dark:bg-zinc-800/90 dark:hover:bg-zinc-700/90" asChild>
                        <a href={tiUrl} target="_blank" rel="noopener noreferrer">
                          Transfer.it
                          {tiCd && (
                            <span className="ml-0.5 tabular-nums text-muted-foreground">{tiCd}</span>
                          )}
                        </a>
                      </Button>
                    )}

                    {vod.is_blocked && bhUrl && (
                      <Button variant="outline" size="sm" className="bg-zinc-200/75 font-normal hover:bg-zinc-200 dark:bg-zinc-800/90 dark:hover:bg-zinc-700/90" asChild>
                        <a href={bhUrl} target="_blank" rel="noopener noreferrer">
                          Buzzheavier
                          {bhCd && (
                            <span className="ml-0.5 tabular-nums text-muted-foreground">{bhCd}</span>
                          )}
                        </a>
                      </Button>
                    )}

                    {vod.is_blocked && gfUrl && (
                      <Button variant="outline" size="sm" className="bg-zinc-200/75 font-normal hover:bg-zinc-200 dark:bg-zinc-800/90 dark:hover:bg-zinc-700/90" asChild>
                        <a href={gfUrl} target="_blank" rel="noopener noreferrer">
                          Gofile
                          {gfCd && (
                            <span className="ml-0.5 tabular-nums text-muted-foreground">{gfCd}</span>
                          )}
                        </a>
                      </Button>
                    )}

                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          aria-label="Plus d'options"
                          className="text-muted-foreground"
                        >
                          <MoreHorizontal className="h-4 w-4" />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        {ytUrl && (
                          <DropdownMenuItem asChild>
                            <a href={ytUrl} target="_blank" rel="noopener noreferrer">
                              <ExternalLink className="h-3.5 w-3.5" />
                              Ouvrir sur YouTube
                            </a>
                          </DropdownMenuItem>
                        )}
                        {chatUrl && (
                          <DropdownMenuItem asChild>
                            <a href={chatUrl} target="_blank" rel="noopener noreferrer">
                              <Download className="h-3.5 w-3.5" />
                              Télécharger le chat
                            </a>
                          </DropdownMenuItem>
                        )}
                        <DropdownMenuItem
                          disabled={isRequested}
                          onSelect={() => setReqVod(vod)}
                        >
                          <Flag className="h-3.5 w-3.5" />
                          {isRequested ? "Demande déjà envoyée" : "Request / Signaler"}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </div>
                </div>
              )
            })}
          </div>
        )}

        {/* Minimalist footer / pagination */}
        {catalog && filteredVods.length > 0 && (
          <footer className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
            <div className="flex items-center gap-3">
              <span className="tabular-nums">
                {filteredVods.length.toLocaleString("fr-FR")}{" "}
                {filteredVods.length > 1 ? "VODs" : "VOD"}
              </span>
              <select
                aria-label="Nombre de VODs par page"
                value={perPage}
                onChange={(e) => {
                  const next = parseInt(e.target.value, 10)
                  if ((PER_PAGE_OPTIONS as readonly number[]).includes(next)) {
                    setPerPage(next)
                    setPage(1)
                    try {
                      localStorage.setItem(STORAGE_PER_PAGE_KEY, String(next))
                    } catch {
                      // ignore storage errors
                    }
                  }
                }}
                className="h-7 rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                {PER_PAGE_OPTIONS.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt} / page
                  </option>
                ))}
              </select>
            </div>
            {totalPages > 1 && (
              <div className="flex items-center gap-2">
                <span className="tabular-nums">
                  Page {safePage} / {totalPages}
                </span>
                <Button
                  variant="outline"
                  size="icon-sm"
                  disabled={safePage <= 1}
                  onClick={() => {
                    setPage((p) => Math.max(1, p - 1))
                    window.scrollTo({ top: 0, behavior: "smooth" })
                  }}
                  aria-label="Page précédente"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                </Button>
                <Button
                  variant="outline"
                  size="icon-sm"
                  disabled={safePage >= totalPages}
                  onClick={() => {
                    setPage((p) => Math.min(totalPages, p + 1))
                    window.scrollTo({ top: 0, behavior: "smooth" })
                  }}
                  aria-label="Page suivante"
                >
                  <ChevronRight className="h-3.5 w-3.5" />
                </Button>
              </div>
            )}
          </footer>
        )}
      </main>

      <RequestDialog
        vod={reqVod}
        open={Boolean(reqVod)}
        onOpenChange={(open) => {
          if (!open) setReqVod(null)
        }}
        onSubmitted={(vid, msg) => {
          markRequested(vid)
          showToast(msg)
        }}
        onError={(msg) => showToast(msg, true)}
      />

      {toast && (
        <div
          className={cn(
            "fixed bottom-4 right-4 z-50 rounded-md border px-3.5 py-2 text-xs shadow-md",
            toast.error
              ? "border-destructive/40 bg-background text-destructive"
              : "border-border bg-background text-foreground"
          )}
        >
          {toast.text}
        </div>
      )}
    </div>
  )
}
