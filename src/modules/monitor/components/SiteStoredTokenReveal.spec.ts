import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createI18n } from 'vue-i18n'
import type { SiteSecrets } from '../types'
import SiteStoredTokenReveal from './SiteStoredTokenReveal.vue'

const { getSiteSecrets, handleError } = vi.hoisted(() => ({
  getSiteSecrets: vi.fn<(id: string) => Promise<SiteSecrets>>(),
  handleError: vi.fn(),
}))

vi.mock('../services/monitorService', () => ({
  monitorService: { getSiteSecrets },
}))

vi.mock('@/shared/composables/useHandleError', () => ({
  useHandleError: () => ({ handleError }),
}))

const MASK = '••••••••••••'

function secrets(siteId: string, token: string | null): SiteSecrets {
  return { siteId, token, teamsWebhookUrl: null }
}

function mountReveal(siteId = 'site-1') {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false })
  return mount(SiteStoredTokenReveal, {
    props: { siteId },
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

describe('SiteStoredTokenReveal', () => {
  beforeEach(() => {
    getSiteSecrets.mockReset()
    handleError.mockReset()
  })

  it('shows only a mask and does not fetch the secret on mount', () => {
    const wrapper = mountReveal()

    expect(getSiteSecrets).not.toHaveBeenCalled()
    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').text()).toBe('Show')
  })

  it('fetches and shows the token only after clicking Show, and hides it again', async () => {
    getSiteSecrets.mockResolvedValue(secrets('site-1', 'polling-token'))
    const wrapper = mountReveal()

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(getSiteSecrets).toHaveBeenCalledExactlyOnceWith('site-1')
    expect(wrapper.find('input').element.value).toBe('polling-token')
    expect(wrapper.find('button').text()).toBe('Hide')

    await wrapper.find('button').trigger('click')

    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').text()).toBe('Show')
  })

  it('drops a late response when the site changed while the request was in flight', async () => {
    const pending = deferred<SiteSecrets>()
    getSiteSecrets.mockReturnValue(pending.promise)
    const wrapper = mountReveal('site-1')

    await wrapper.find('button').trigger('click')
    await wrapper.setProps({ siteId: 'site-2' })
    pending.resolve(secrets('site-1', 'token-of-site-1'))
    await flushPromises()

    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').attributes('disabled')).toBeUndefined()
  })

  it('reports a failed fetch and keeps the mask', async () => {
    const error = new Error('forbidden')
    getSiteSecrets.mockRejectedValue(error)
    const wrapper = mountReveal()

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(handleError).toHaveBeenCalledWith(error, expect.objectContaining({ fallbackMessage: expect.any(String) }))
    expect(wrapper.find('input').element.value).toBe(MASK)
    expect(wrapper.find('button').text()).toBe('Show')
  })
})
