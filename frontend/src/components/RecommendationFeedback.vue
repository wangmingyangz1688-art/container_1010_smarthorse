<template>
  <section class="recommendation-feedback" aria-label="评价这条推荐">
    <p class="feedback-caption">这条推荐，合你心意吗？<span>原因可选填</span></p>
    <div class="feedback-entry-grid">
      <button type="button" class="feedback-entry feedback-entry-like" aria-label="喜欢这个推荐" @click="emit('choose', 'like')">
        <span class="feedback-entry-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M20.8 4.6a5.4 5.4 0 0 0-7.6 0L12 5.8l-1.2-1.2a5.4 5.4 0 0 0-7.6 7.6L12 21l8.8-8.8a5.4 5.4 0 0 0 0-7.6Z" /></svg></span>
        <span class="feedback-entry-copy"><strong>喜欢这个推荐</strong><small>告诉小马，哪里打动你</small></span>
        <span class="feedback-entry-arrow" aria-hidden="true">↗</span>
      </button>
      <button type="button" class="feedback-entry feedback-entry-dislike" aria-label="不太合适" @click="emit('choose', 'dislike')">
        <span class="feedback-entry-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="12" cy="12" r="9" /><path d="M8 15.5c2.5-2 5.5-2 8 0M8.5 9h.01M15.5 9h.01" /></svg></span>
        <span class="feedback-entry-copy"><strong>不太合适</strong><small>说说顾虑，让小马了解你</small></span>
        <span class="feedback-entry-arrow" aria-hidden="true">↗</span>
      </button>
    </div>
  </section>
</template>

<script setup lang="ts">
const emit = defineEmits<{ (e: 'choose', attitude: 'like' | 'dislike'): void }>()
</script>

<style scoped>
.recommendation-feedback{margin-top:24px;max-width:530px;color:#536071}
.feedback-caption{display:flex;align-items:center;gap:12px;margin:0 0 10px;font-size:12px;line-height:1.5;color:#647084}
.feedback-caption span{font-size:11px;color:#969da8}
.feedback-entry-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.feedback-entry{display:flex;align-items:center;gap:10px;min-height:76px;min-width:0;padding:14px;text-align:left;border:1px solid #e1e5eb;border-radius:14px;background:#fff;color:#536071;font:inherit;cursor:pointer;transition:border-color .18s,background .18s,box-shadow .18s,transform .18s}
.feedback-entry-like{background:#fffaf5;border-color:#f0ddca;color:#ad642d}
.feedback-entry-icon{display:grid;place-items:center;width:32px;height:32px;flex-shrink:0;border-radius:10px;background:#f1f4f7}
.feedback-entry-like .feedback-entry-icon{background:#ffecd9}
.feedback-entry-icon svg{width:19px;height:19px}
.feedback-entry-copy{display:flex;flex-direction:column;gap:5px;min-width:0}
.feedback-entry-copy strong{font-size:13px;font-weight:650;line-height:1.45}
.feedback-entry-copy small{font-size:11px;font-weight:400;line-height:1.55;color:#85909d}
.feedback-entry-like .feedback-entry-copy small{color:#ad8a6a}
.feedback-entry-arrow{margin-left:auto;align-self:flex-start;font-size:15px;opacity:.6}
.feedback-entry:hover{border-color:#bbc5d2;background:#f8fafc;box-shadow:0 4px 14px #25364a08;transform:translateY(-1px)}
.feedback-entry-like:hover{border-color:#ecba8c;background:#fff4e8}
.feedback-entry:focus-visible{outline:2px solid #df853f;outline-offset:3px}
.feedback-entry:active{transform:translateY(0)}
@media(max-width:600px){.recommendation-feedback{margin-top:20px}.feedback-entry-grid{gap:8px}.feedback-entry{padding:12px 10px;gap:8px;align-items:flex-start}.feedback-entry-arrow{display:none}.feedback-entry-icon{width:26px;height:28px}.feedback-entry-icon svg{width:17px;height:17px}.feedback-entry-copy strong{font-size:12px}.feedback-entry-copy small{font-size:10px}}
@media(prefers-reduced-motion:reduce){.feedback-entry{transition:none}.feedback-entry:hover{transform:none}}
</style>
