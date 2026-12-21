import type { TDateTime } from '@/shared/types/base.type'

export type MetaValue = string | number | boolean

export interface Site {
  id: string
  name: string
  description: string | null
  healthUrl: string | null
  systemUrl: string | null
  tags: string[] | null
  enabled: boolean
  pollingHealth: number
  pollingSystem: number
  pollingUpdates: number
  pollingReboot: number
  sslCheckUrl: string | null
  pollingSsl: number
  serverLabel: string | null
  environment: string | null
  ip: string | null
  verifySSL: boolean
  internetFacing: boolean
  expectedMeta: Record<string, MetaValue> | null
  /** Secrets are never sent with a site — only whether they are set. */
  hasToken: boolean
  hasTeamsWebhook: boolean
  createdAt: TDateTime
  updatedAt: TDateTime
}

/** GET /monitor/sites/{id}/secrets — admin/owner only, audit-logged server-side. */
export interface SiteSecrets {
  siteId: string
  token: string | null
  teamsWebhookUrl: string | null
}

export interface HealthComponent {
  reason?: string
  stale?: boolean
  status?: string
  since?: string
  checked_at?: string
  [key: string]: unknown
}

export interface HealthRawData {
  schema_version?: number
  components?: Record<string, HealthComponent>
  status?: string
  version?: string
  environment?: string
  last_activity?: string
  errors?: string[]
  meta?: Record<string, MetaValue>
  [key: string]: unknown
}

export interface SystemResourceData {
  percent?: number
  total_mb?: number
  used_mb?: number
}

export interface SystemDiskData {
  percent?: number
  total_gb?: number
  used_gb?: number
}

export interface SystemRawData {
  cpu_percent?: number
  disk?: SystemDiskData
  memory?: SystemResourceData
  reboot_detected_at?: string
  reboot_reason?: string
  reboot_required?: boolean
  security_updates?: number
  system_state?: string
  updates_available?: number
  uptime_seconds?: number
  [key: string]: unknown
}

export type SnapshotType = 'health' | 'system' | 'ssl'

export interface SslRawData {
  not_after?: string
  not_before?: string
  issuer?: string
  subject?: string
  days_remaining?: number
  hostname?: string
  port?: number
}

export type SslStatus = 'ok' | 'expiring_soon' | 'expired' | 'failed'

export interface SiteSnapshot<TRawData = Record<string, unknown>> {
  id: string
  siteId: string
  snapshotType: SnapshotType
  status: string | null
  rawData: TRawData | null
  metaMismatches: string[] | null
  error: string | null
  polledAt: TDateTime
}

export interface SiteStatus {
  site: Site
  healthSnapshot: SiteSnapshot<HealthRawData> | null
  systemSnapshot: SiteSnapshot<SystemRawData> | null
  sslSnapshot: SiteSnapshot<SslRawData> | null
}

export interface MonitorRuntimeConfig {
  checkIntervalSeconds: number
  livePollIntervalSeconds: number
  liveModeTtlSeconds: number
  uiBackgroundRefetchSeconds: number
  uiActiveRefetchSeconds: number
  heartbeatIntervalSeconds: number
}

export interface SiteCreate {
  name: string
  description?: string | null
  healthUrl?: string | null
  systemUrl?: string | null
  token?: string | null
  tags?: string[] | null
  enabled?: boolean
  pollingHealth?: number
  pollingSystem?: number
  pollingUpdates?: number
  pollingReboot?: number
  sslCheckUrl?: string | null
  pollingSsl?: number
  teamsWebhookUrl?: string | null
  serverLabel?: string | null
  environment?: string | null
  ip?: string | null
  verifySSL?: boolean
  internetFacing?: boolean
  expectedMeta?: Record<string, MetaValue> | null
}

export type SiteUpdate = Partial<SiteCreate>

export type AppStatus = 'ok' | 'degraded' | 'failed'
export type RebootStatus = 'ok' | 'reboot_required'
export type UpdateStatus = 'up_to_date' | 'outdated' | 'outdated_security'
export type CertOverallStatus = 'cert_expired'
export type MonitorOverallStatus =
  | AppStatus
  | RebootStatus
  | UpdateStatus
  | CertOverallStatus
  | 'unknown'

export type PackageAction = 'install' | 'upgrade' | 'remove' | 'purge'

export interface PackageChange {
  name: string
  arch: string | null
  from_version: string | null
  to_version: string | null
  auto_installed: boolean
}

export type PackageChanges = Partial<Record<PackageAction, PackageChange[]>>

export interface PackageUpdateEvent {
  id: string
  siteId: string
  siteName: string
  serverLabel: string | null
  host: string | null
  startedAt: TDateTime
  finishedAt: TDateTime | null
  durationSeconds: number | null
  commandline: string | null
  requestedBy: string | null
  automatic: boolean
  packages: PackageChanges
}

export interface PackageUpdatesPage {
  items: PackageUpdateEvent[]
  total: number
}
