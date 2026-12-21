<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Button from '@/components/ui/button/Button.vue'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useHandleError } from '@/shared/composables/useHandleError'
import type { Site, SiteUpdate } from '../types'
import { siteToForm, toNullableMeta, toNullableString, toNullableTags } from '../composables/useSiteForm'
import { monitorService } from '../services/monitorService'
import SiteFormFields from './SiteFormFields.vue'
import SiteStoredTokenReveal from './SiteStoredTokenReveal.vue'

const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ site: Site }>()
const emit = defineEmits<{ updated: [site: Site] }>()

const { t } = useI18n()
const { handleError } = useHandleError()

const saving = ref(false)
const form = ref(siteToForm(props.site))

watch(open, (isOpen) => {
  if (isOpen) {
    form.value = siteToForm(props.site)
  }
})

async function submit() {
  if (!form.value.name) return
  saving.value = true
  try {
    const nextToken = toNullableString(form.value.token)
    const payload: SiteUpdate = {
      name: form.value.name.trim(),
      enabled: form.value.enabled,
      pollingHealth: form.value.pollingHealth,
      pollingSystem: form.value.pollingSystem,
      verifySSL: form.value.verifySSL,
      internetFacing: form.value.internetFacing,
      serverLabel: toNullableString(form.value.serverLabel),
      environment: toNullableString(form.value.environment),
      ip: toNullableString(form.value.ip),
      tags: toNullableTags(form.value.tags),
      healthUrl: toNullableString(form.value.healthUrl),
      systemUrl: toNullableString(form.value.systemUrl),
      sslCheckUrl: toNullableString(form.value.sslCheckUrl),
      expectedMeta: toNullableMeta(form.value.expectedMeta),
    }
    // Empty input = keep the stored token (the field is never pre-filled with it).
    if (nextToken !== null) payload.token = nextToken
    const updated = await monitorService.updateSite(props.site.id, payload)
    emit('updated', updated)
    open.value = false
  } catch (error) {
    handleError(error, { fallbackMessage: t('monitor.updateError', 'Failed to update site') })
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="max-h-[90vh] overflow-y-auto sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>{{ t('monitor.editSite', 'Edit site') }}</DialogTitle>
      </DialogHeader>

      <form class="space-y-4" @submit.prevent="submit">
        <SiteFormFields
          v-model:form="form"
          id-prefix="edit"
          :token-placeholder="site.hasToken ? t('monitor.fields.tokenNewPlaceholder', 'New token (optional)') : undefined"
        >
          <template v-if="site.hasToken" #token-extra>
            <SiteStoredTokenReveal :site-id="site.id" />
          </template>
        </SiteFormFields>

        <DialogFooter>
          <Button type="button" variant="outline" @click="open = false">
            {{ t('common.cancel', 'Cancel') }}
          </Button>
          <Button type="submit" :disabled="saving || !form.name">
            {{ saving ? t('common.saving', 'Saving…') : t('common.save', 'Save') }}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
</template>
