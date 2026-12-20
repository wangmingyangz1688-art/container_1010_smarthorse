<template>
  <aside class="assistant-dock" :class="{ 'is-open': modelValue, 'is-invited': invited, 'is-working': working }" aria-label="小马规划助手">
    <button v-if="!modelValue" ref="launcher" class="helper-launcher" aria-label="展开小马规划助手" :aria-expanded="false" @click="emit('update:modelValue', true)">
      <span class="dock-greeting">{{ notification || '想去哪儿？和我聊聊' }}</span>
      <span class="dock-avatar dock-avatar-idle" aria-hidden="true"><img src="/horse-companion.jpg" alt="" /><i>✦</i></span>
      <span class="dock-name">小马助手 <span>↗</span></span>
    </button>
    <Transition name="dock-slide">
      <section v-if="modelValue" class="dock-panel" aria-label="规划对话窗口">
        <header class="dock-header">
          <span class="dock-avatar" :class="{ 'dock-avatar-invite': invited }" aria-hidden="true"><img src="/horse-companion.jpg" alt="" /><i>✦</i></span>
          <div><small>YOUR PLANNING COMPANION</small><h2>小马 · 和你一起规划</h2><p>{{ subtitle }}</p></div>
          <button ref="closeButton" class="dock-close" aria-label="收起小马助手" @click="close">››</button>
        </header>
        <div ref="scroller" class="dock-scroll" tabindex="0" aria-label="对话记录与修改预览" @scroll="trackScroll">
          <slot />
          <button v-if="hasNew" class="dock-new" @click="toBottom">有新消息 ↓</button>
        </div>
        <footer class="dock-footer"><slot name="footer" /></footer>
      </section>
    </Transition>
  </aside>
</template>

<script setup lang="ts">
import { nextTick, ref, watch, onMounted, onUnmounted } from 'vue'
const props = withDefaults(defineProps<{ modelValue: boolean; subtitle?: string; notification?: string; invited?: boolean; activityKey?: string | number; working?: boolean }>(), {
  subtitle: '从一点想法，到一次尽兴出发', notification: '', invited: false, activityKey: '', working: false,
})
const emit = defineEmits<{ (e: 'update:modelValue', open: boolean): void }>()
const scroller = ref<HTMLElement>()
const launcher = ref<HTMLButtonElement>()
const closeButton = ref<HTMLButtonElement>()
const nearBottom = ref(true)
const hasNew = ref(false)
function trackScroll() {
  const el = scroller.value
  if (el) nearBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 90
  if (nearBottom.value) hasNew.value = false
}
function toBottom() {
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  nearBottom.value = true; hasNew.value = false
}
async function close() {
  emit('update:modelValue', false)
  await nextTick(); launcher.value?.focus()
}
function onEscape(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.modelValue) void close()
}
onMounted(() => document.addEventListener('keydown', onEscape))
onUnmounted(() => document.removeEventListener('keydown', onEscape))
watch(() => props.modelValue, async (open) => {
  sessionStorage.setItem('planningAssistantOpen', String(open))
  if (open) { await nextTick(); toBottom(); closeButton.value?.focus() }
})
watch(() => props.activityKey, async () => {
  await nextTick()
  if (nearBottom.value) toBottom()
  else hasNew.value = true
})
</script>

<style scoped>
.is-working .dock-avatar::after{content:'';position:absolute;inset:-5px;border:2px solid #ffddae;border-top-color:#ef8126;border-radius:50%;animation:dock-working 1.2s linear infinite}@keyframes dock-working{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.is-working .dock-avatar::after{animation:none}}

.dock-avatar img{width:100%;height:100%;object-fit:cover;border-radius:inherit}.is-invited .dock-panel{animation:panel-invite 1.5s ease-out}.is-invited .dock-header{background:#fff0d7}
@keyframes panel-invite{0%{transform:translateX(100%);box-shadow:-40px 0 100px #ff841f66}60%{transform:translateX(-12px)}100%{transform:translateX(0)}}
.assistant-dock{--dock-width:400px;position:fixed;right:0;top:0;height:100vh;height:100dvh;width:0;z-index:1100;color:#2f302d;font-size:14px}
.helper-launcher{position:absolute;right:22px;bottom:112px;display:flex;align-items:center;flex-direction:column;gap:8px;width:104px;background:transparent;border:0;color:#713d20;cursor:pointer}
.dock-greeting{position:absolute;bottom:128px;right:0;width:max-content;max-width:190px;padding:10px 14px;border:1px solid #f2dfca;border-radius:16px 16px 4px 16px;background:#fffaf2;box-shadow:0 5px 20px #96531a0d;font-size:12px}
.dock-avatar{position:relative;display:grid;place-items:center;flex-shrink:0;width:54px;height:58px;border-radius:22px;background:linear-gradient(140deg,#ffe9bf,#ffd49c);font-size:34px;box-shadow:inset 0 1px 0 #fff,0 7px 18px #c87b2515;transform:rotate(-6deg)}
.dock-avatar i{position:absolute;right:-5px;top:-7px;color:#ff8b27;font-size:21px;font-style:normal}.dock-avatar-idle{width:78px;height:84px;font-size:52px;animation:mascot-float 4s ease-in-out infinite}.dock-name{font-weight:700;font-size:12px;background:white;border:1px solid #f3e1cf;border-radius:30px;padding:5px 11px;white-space:nowrap}.dock-name span{color:#ef731b;margin-left:4px}
.dock-panel{position:absolute;inset:0 0 0 auto;width:var(--dock-width);max-width:100vw;display:flex;flex-direction:column;background:linear-gradient(160deg,#fff8eb 0,#fff 260px);border-left:1px solid #eee3d5;box-shadow:-8px 0 35px #53330d07;overflow:hidden}
.dock-header{display:flex;gap:13px;align-items:center;padding:25px 20px 22px;flex-shrink:0}.dock-header small{font-size:8px;letter-spacing:1.6px;color:#a0886c}.dock-header h2{font-size:17px;margin:4px 0;font-weight:750}.dock-header p{font-size:11px;color:#958571}.dock-close{margin-left:auto;align-self:flex-start;border:1px solid #ecddca;border-radius:50%;width:30px;height:30px;background:#fff9ef;color:#72573c;font-size:20px;flex-shrink:0;cursor:pointer}
.dock-scroll{position:relative;flex:1;min-height:0;overflow-y:auto;overscroll-behavior:contain;padding:8px 22px 24px;scrollbar-gutter:stable}.dock-footer{flex-shrink:0;padding:14px 20px max(18px,env(safe-area-inset-bottom));border-top:1px solid #f0e9df;background:#fffefb;max-height:48dvh;overflow:auto}.dock-new{position:sticky;bottom:0;display:block;margin:10px auto 0;background:#fff3df;border:1px solid #ffd59a;border-radius:20px;padding:8px 14px;color:#a15418;cursor:pointer}
.dock-avatar-invite{animation:mascot-invite 1.5s cubic-bezier(.2,.8,.25,1)}.dock-slide-enter-active,.dock-slide-leave-active{transition:transform .35s cubic-bezier(.2,.8,.25,1),opacity .25s}.dock-slide-enter-from,.dock-slide-leave-to{transform:translateX(100%);opacity:0}
@keyframes mascot-float{0%,100%{transform:translateY(0) rotate(-6deg)}50%{transform:translateY(-7px) rotate(2deg)}}@keyframes mascot-invite{0%{transform:translate(65px,85px) scale(.65) rotate(12deg);opacity:0}65%{transform:translate(-5px,-8px) scale(1.08) rotate(-8deg)}100%{transform:translate(0,0) scale(1) rotate(-6deg)}}
button:focus-visible,.dock-scroll:focus-visible{outline:2px solid #ed7b28;outline-offset:3px}
@media(max-width:600px){.dock-panel{width:100vw}.helper-launcher{right:12px;bottom:100px;width:78px}.dock-avatar-idle{width:58px;height:64px;font-size:39px}.dock-greeting{bottom:107px;max-width:160px}.dock-header{padding:17px}.dock-scroll{padding:8px 17px 18px}.dock-footer{padding:12px 16px max(12px,env(safe-area-inset-bottom))}}
@media(prefers-reduced-motion:reduce){.dock-avatar-idle,.dock-avatar-invite,.is-invited .dock-panel{animation:none}.dock-slide-enter-active,.dock-slide-leave-active{transition:none}}
</style>
