<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Button from '@/components/ui/button/Button.vue'
import Input from '@/components/ui/input/Input.vue'
import { useHandleError } from '@/shared/composables/useHandleError'
import type { AlertChannelSecretField } from '../types/alerts'
import { alertChannelService } from '../services/alertChannelService'

const { t } = useI18n()
const { handleError } = useHandleError()

const { channelId, field } = defineProps<{ channelId: string, field: AlertChannelSecretField }>()

const revealed = ref<string | null>(null)
const loading = ref(false)

// Never keep a secret for a different channel/field than the one shown.
watch([() => channelId, () => field], () => {
  revealed.value = null
  loading.value = false
})

async function reveal() {
  const requestedChannelId = channelId
  const requestedField = field
  const isCurrent = () => requestedChannelId === channelId && requestedField === field
  loading.value = true
  try {
    // Fetched on demand only, never cached (audit-logged server-side).
    const secrets = await alertChannelService.getSecrets(requestedChannelId)
    // Drop a late response if the shown channel changed while the request was in flight.
    if (isCurrent()) revealed.value = secrets[requestedField] ?? ''
  } catch (error) {
    handleError(error, { fallbackMessage: t('monitor.alerts.secretRevealError', 'Failed to load the secret') })
  } finally {
    if (isCurrent()) loading.value = false
  }
}

function hide() {
  revealed.value = null
}
</script>

<template>
  <div class="space-y-1.5" data-testid="stored-channel-secret">
    <div class="flex items-center gap-2">
      <Input
        :model-value="revealed ?? '••••••••••••'"
        :aria-label="t('monitor.alerts.secretStored', 'A secret is stored')"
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
      {{ t('monitor.alerts.secretKeepHint', 'Leave the field below blank to keep the current value.') }}
    </p>
  </div>
</template>
