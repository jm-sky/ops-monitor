import { apiClient } from '@/shared/services/apiClient'
import type {
  MonitorRuntimeConfig,
  PackageUpdatesPage,
  Site,
  SiteCreate,
  SiteSecrets,
  SiteSnapshot,
  SiteStatus,
  SiteUpdate,
  SnapshotType,
} from '@/modules/monitor/types'

interface PaginatedResponse<T> {
  items: T[]
  total: number
}

class MonitorService {
  async listSites(): Promise<Site[]> {
    const response = await apiClient.get<Site[]>('/monitor/sites')
    return response.data
  }

  async listSiteStatuses(): Promise<SiteStatus[]> {
    const response = await apiClient.get<SiteStatus[]>('/monitor/site-statuses')
    return response.data
  }

  async getConfig(): Promise<MonitorRuntimeConfig> {
    const response = await apiClient.get<MonitorRuntimeConfig>('/monitor/config')
    return response.data
  }

  async getSite(id: string): Promise<SiteStatus> {
    const response = await apiClient.get<SiteStatus>(`/monitor/sites/${id}`)
    return response.data
  }

  /** Reveal polling secrets on explicit user action only — do not cache (no TanStack Query). */
  async getSiteSecrets(id: string): Promise<SiteSecrets> {
    const response = await apiClient.get<SiteSecrets>(`/monitor/sites/${id}/secrets`)
    return response.data
  }

  async createSite(data: SiteCreate): Promise<Site> {
    const response = await apiClient.post<Site>('/monitor/sites', data)
    return response.data
  }

  async updateSite(id: string, data: SiteUpdate): Promise<Site> {
    const response = await apiClient.put<Site>(`/monitor/sites/${id}`, data)
    return response.data
  }

  async deleteSite(id: string): Promise<void> {
    await apiClient.delete(`/monitor/sites/${id}`)
  }

  async getSnapshots(siteId: string, type: SnapshotType, limit = 100): Promise<SiteSnapshot[]> {
    const response = await apiClient.get<SiteSnapshot[]>(
      `/monitor/sites/${siteId}/snapshots/${type}`,
      { params: { limit } },
    )
    return response.data
  }

  async getSnapshotsPage(
    siteId: string,
    type: SnapshotType,
    params: { limit: number, offset: number },
  ): Promise<PaginatedResponse<SiteSnapshot>> {
    const response = await apiClient.get<PaginatedResponse<SiteSnapshot>>(
      `/monitor/sites/${siteId}/snapshots/${type}/page`,
      { params },
    )
    return response.data
  }

  async getPackageUpdates(
    siteId: string,
    params: { includeAutomatic: boolean, limit: number, offset: number },
  ): Promise<PackageUpdatesPage> {
    const response = await apiClient.get<PackageUpdatesPage>(
      `/monitor/sites/${siteId}/package-updates`,
      {
        params: {
          include_automatic: params.includeAutomatic,
          limit: params.limit,
          offset: params.offset,
        },
      },
    )
    return response.data
  }

  async pollNow(siteId: string): Promise<void> {
    await apiClient.post(`/monitor/sites/${siteId}/poll`)
  }
}

export const monitorService = new MonitorService()
