export interface StreamerInfo {
  name: string
  text_color: string
  playlist_url: string
  vod_count: number
  default_visible?: boolean
}

export interface TitleHistoryEntry {
  time: string
  seconds: number
  title: string
  category?: string
}

export interface VodEntry {
  yt_video_id: string
  streamer: string
  title: string
  date_str: string
  published_at: number
  duration_seconds: number
  thumbnail_url: string
  is_blocked: boolean
  is_mirror_only?: boolean
  block_reason: string
  transferit_url?: string
  buzzheavier_url?: string
  gofile_url: string
  mirrored_at: number | null
  chat_gh_url: string
  categories?: string[]
  title_history?: TitleHistoryEntry[]
}

export interface CatalogData {
  generated_at: string
  announcement?: string
  general_playlist_url: string
  chat_repo_url: string
  streamers: StreamerInfo[]
  vods: VodEntry[]
  open_request_ids?: string[]
}

export type StatusFilter = "all" | "available" | "blocked" | "with_chat"
export type SortMode = "newest" | "oldest" | "longest"
export type RequestReason = "blocked_no_mirror" | "mirror_expired" | "missing_chat" | "other"
