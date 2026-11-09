<script setup lang="ts">
defineProps<{ message: string; details: string[] }>();
const emit = defineEmits<{ close: [] }>();
</script>
<template>
  <a-alert
    v-if="message"
    type="error"
    show-icon
    closable
    :message="message"
    @close="emit('close')"
  >
    <template v-if="details.length" #description>
      <div class="error-details">
        <strong>校验详情</strong>
        <ul>
          <li v-for="(line, index) in details" :key="index">{{ line }}</li>
        </ul>
      </div>
    </template>
  </a-alert>
</template>
<style scoped>
.error-details ul {
  margin: 6px 0 0;
  padding-left: 20px;
}
</style>
