import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import type { AlertChannel } from '../types/alerts'
import { DEFAULT_FILTERS } from '../types/alerts'
import AlertChannelsPage from './AlertChannelsPage.vue'

const isAdmin = ref(false)

vi.mock('@/shared/composables/usePermissions', () => ({
  usePermissions: () => ({ isAdmin: computed(() => isAdmin.value) }),
}))

vi.mock('@/shared/composables/useHandleError', () => ({
  useHandleError: () => ({ handleError: vi.fn() }),
}))

const channel: AlertChannel = {
  id: 'ch-1',
  name: 'ops-teams',
  type: 'teams',
  enabled: true,
  config: { hasWebhookUrl: true },
  filters: { ...DEFAULT_FILTERS, quiet_hours: { ...DEFAULT_FILTERS.quiet_hours } },
  createdAt: '2026-12-21T00:00:00Z',
  updatedAt: '2026-12-21T00:00:00Z',
}

vi.mock('../services/alertChannelService', () => ({
  alertChannelService: {
    list: vi.fn(async () => [channel]),
    getAlertEvents: vi.fn(async () => []),
  },
}))

const passthrough = { template: '<div><slot /><slot name="actions" /></div>' }

async function mountPage() {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false })
  const wrapper = mount(AlertChannelsPage, {
    global: {
      plugins: [i18n],
      stubs: {
        AddChannelDialog: true,
        AuthenticatedLayout: passthrough,
        ChannelFiltersSummary: true,
        CommonPageHeader: passthrough,
        ConfirmDialog: true,
        EditChannelDialog: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

function buttonTexts(wrapper: Awaited<ReturnType<typeof mountPage>>) {
  return wrapper.findAll('button').map(b => b.text())
}

describe('AlertChannelsPage permissions', () => {
  beforeEach(() => {
    isAdmin.value = false
  })

  it('shows channels read-only to a non-admin (no add/edit/test/toggle/delete)', async () => {
    const wrapper = await mountPage()

    expect(wrapper.text()).toContain('ops-teams')
    expect(wrapper.findAll('button')).toHaveLength(0)
    expect(wrapper.findComponent({ name: 'AddChannelDialog' }).exists()).toBe(false)
  })

  it('shows management actions to an admin', async () => {
    isAdmin.value = true
    const wrapper = await mountPage()

    expect(buttonTexts(wrapper)).toEqual(expect.arrayContaining(['Add channel', 'Test', 'Edit', 'Disable']))
    expect(wrapper.findComponent({ name: 'AddChannelDialog' }).exists()).toBe(true)
  })
})
