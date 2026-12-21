import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createI18n } from 'vue-i18n'
import type { AlertChannel, AlertChannelUpdate } from '../types/alerts'
import { DEFAULT_FILTERS } from '../types/alerts'
import EditChannelDialog from './EditChannelDialog.vue'

const { update, getSecrets } = vi.hoisted(() => ({
  update: vi.fn<(id: string, data: AlertChannelUpdate) => Promise<AlertChannel>>(),
  getSecrets: vi.fn(),
}))

vi.mock('../services/alertChannelService', () => ({
  alertChannelService: { update, getSecrets },
}))

vi.mock('@/shared/composables/useHandleError', () => ({
  useHandleError: () => ({ handleError: vi.fn() }),
}))

const passthrough = { template: '<div><slot /></div>' }

function channel(overrides: Partial<AlertChannel>): AlertChannel {
  return {
    id: 'ch-1',
    name: 'channel',
    type: 'teams',
    enabled: true,
    config: {},
    filters: { ...DEFAULT_FILTERS, quiet_hours: { ...DEFAULT_FILTERS.quiet_hours } },
    createdAt: '2026-12-21T00:00:00Z',
    updatedAt: '2026-12-21T00:00:00Z',
    ...overrides,
  }
}

function mountDialog(ch: AlertChannel) {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false })
  return mount(EditChannelDialog, {
    props: { open: true, channel: ch },
    global: {
      plugins: [i18n],
      stubs: {
        ChannelFiltersForm: true,
        Dialog: passthrough,
        DialogContent: passthrough,
        DialogFooter: passthrough,
        DialogHeader: passthrough,
        DialogTitle: passthrough,
      },
    },
  })
}

describe('EditChannelDialog secrets', () => {
  beforeEach(() => {
    update.mockReset()
    getSecrets.mockReset()
    update.mockImplementation(async (_id, data) => channel({ name: data.name }))
  })

  it('shows a masked stored webhook, never fetches it on open, and omits it from PUT when left blank', async () => {
    const wrapper = mountDialog(channel({ type: 'teams', config: { hasWebhookUrl: true } }))

    expect(wrapper.find('[data-testid="stored-channel-secret"]').exists()).toBe(true)
    expect((wrapper.find('#edit-teams-webhook').element as HTMLInputElement).value).toBe('')
    expect(getSecrets).not.toHaveBeenCalled()

    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(update).toHaveBeenCalledOnce()
    expect(update.mock.calls[0]![1].config).toEqual({})
  })

  it('sends a new webhook only when one was typed', async () => {
    const wrapper = mountDialog(channel({ type: 'teams', config: { hasWebhookUrl: true } }))

    await wrapper.find('#edit-teams-webhook').setValue('https://new-hook')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(update.mock.calls[0]![1].config).toEqual({ webhook_url: 'https://new-hook' })
  })

  it('keeps the Telegram bot token by omitting it while still sending chat_id', async () => {
    const wrapper = mountDialog(channel({ type: 'telegram', config: { hasBotToken: true, chat_id: '-100' } }))

    expect((wrapper.find('#edit-tg-chat').element as HTMLInputElement).value).toBe('-100')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(update.mock.calls[0]![1].config).toEqual({ chat_id: '-100' })
  })

  it('requires a webhook when none is stored', async () => {
    const wrapper = mountDialog(channel({ type: 'teams', config: { hasWebhookUrl: false } }))

    expect(wrapper.find('[data-testid="stored-channel-secret"]').exists()).toBe(false)
    expect(wrapper.find('button[type="submit"]').attributes('disabled')).toBeDefined()
  })
})
