<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Button from '@/components/ui/button/Button.vue'
import Input from '@/components/ui/input/Input.vue'
import { useHandleError } from '@/shared/composables/useHandleError'
import { monitorService } from '../services/monitorService'

const { t } = useI18n()
const { handleError } = useHandleError()

const { siteId } = defineProps<{ siteId: string }>()

const revealed = ref<string | null>(null)
const loading = ref(false)

// Never keep a secret for a different site than the one shown.
watch(() => siteId, () => {
  revealed.value = null
  loading.value = false
})

async function reveal() {
  const requestedSiteId = siteId
  loading.value = true
  try {
    const secrets = await monitorService.getSiteSecrets(requestedSiteId)
    // Drop a late response if the shown site changed while the request was in flight.
    if (requestedSiteId === siteId) revealed.value = secrets.token ?? ''
  } catch (error) {
    handleError(error, { fallbackMessage: t('monitor.fields.tokenRevealError', 'Failed to load the token') })
  } finally {
    if (requestedSiteId === siteId) loading.value = false
  }
}

function hide() {
  revealed.value = null
}
</script>

<template>
  <div class="space-y-1.5" data-testid="stored-token">
    <div class="flex items-center gap-2">
      <Input
        :model-value="revealed ?? '••••••••••••'"
        :aria-label="t('monitor.fields.tokenStored', 'A token is stored')"
        class="font-mono text-xs"
        readonly
      />
      <Button
        v-if="revealed === null"
        type="button"
        variant="outline"
        size="sm"
        :disabled="loading"
        @click="reveal"
      >
        {{ t('monitor.fields.tokenShow', 'Show') }}
      </Button>
      <Button
        v-else
        type="button"
        variant="outline"
        size="sm"
        @click="hide"
      >
        {{ t('monitor.fields.tokenHide', 'Hide') }}
      </Button>
    </div>
    <p class="text-xs text-muted-foreground">
      {{ t('monitor.fields.tokenKeepHint', 'Leave blank to keep the current token.') }}
    </p>
  </div>
</template>
