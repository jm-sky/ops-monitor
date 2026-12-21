import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createI18n } from 'vue-i18n'
import type { AlertChannelSecretField, AlertChannelSecrets } from '../types/alerts'
import ChannelStoredSecretReveal from './ChannelStoredSecretReveal.vue'

const { getSecrets, handleError } = vi.hoisted(() => ({
  getSecrets: vi.fn<(id: string) => Promise<AlertChannelSecrets>>(),
  handleError: vi.fn(),
}))

vi.mock('../services/alertChannelService', () => ({
  alertChannelService: { getSecrets },
}))

vi.mock('@/shared/composables/useHandleError', () => ({
  useHandleError: () => ({ handleError }),
}))

const MASK = '••••••••••••'

function secrets(channelId: string, values: Partial<AlertChannelSecrets> = {}): AlertChannelSecrets {
  return { channelId, webhookUrl: null, botToken: null, ...values }
}

function mountReveal(channelId = 'ch-1', field: AlertChannelSecretField = 'webhookUrl') {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false })
  return mount(ChannelStoredSecretReveal, {
    props: { channelId, field },
    global: { plugins: [i18n] },
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

describe('ChannelStoredSecretReveal', () => {
  beforeEach(() => {
    getSecrets.mockReset()
    handleError.mockReset()
  })

  it('shows only a mask and does not fetch the secret on mount', () => {
    const wrapper = mountReveal()

    expect(getSecrets).not.toHaveBeenCalled()
    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').text()).toBe('Show')
  })

  it('fetches the requested field only after clicking Show, and hides it again', async () => {
    getSecrets.mockResolvedValue(secrets('ch-1', { botToken: '123:bot-token' }))
    const wrapper = mountReveal('ch-1', 'botToken')

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(getSecrets).toHaveBeenCalledExactlyOnceWith('ch-1')
    expect(wrapper.find('input').element.value).toBe('123:bot-token')
    expect(wrapper.find('button').text()).toBe('Hide')

    await wrapper.find('button').trigger('click')

    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').text()).toBe('Show')
  })

  it('fetches again on every Show (no cache)', async () => {
    getSecrets.mockResolvedValue(secrets('ch-1', { webhookUrl: 'https://hook' }))
    const wrapper = mountReveal()

    await wrapper.find('button').trigger('click')
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(getSecrets).toHaveBeenCalledTimes(2)
  })

  it('drops a late response when the channel changed while the request was in flight', async () => {
    const pending = deferred<AlertChannelSecrets>()
    getSecrets.mockReturnValue(pending.promise)
    const wrapper = mountReveal('ch-1')

    await wrapper.find('button').trigger('click')
    await wrapper.setProps({ channelId: 'ch-2' })
    pending.resolve(secrets('ch-1', { webhookUrl: 'https://hook-of-ch-1' }))
    await flushPromises()

    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').attributes('disabled')).toBeUndefined()
  })

  it('reports a failed fetch and keeps the mask', async () => {
    const error = new Error('forbidden')
    getSecrets.mockRejectedValue(error)
    const wrapper = mountReveal()

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(handleError).toHaveBeenCalledWith(error, expect.objectContaining({ fallbackMessage: expect.any(String) }))
    expect(wrapper.find('input').element.value).toBe(MASK)
  })
})
