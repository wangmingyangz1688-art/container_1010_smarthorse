/** @vitest-environment jsdom */
import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import RecommendationFeedback from './RecommendationFeedback.vue'
it('只展示两个独立态度入口，不把打开入口说成已收到文字反馈', async () => {
  const w=mount(RecommendationFeedback)
  expect(w.findAll('button')).toHaveLength(2)
  expect(w.text()).not.toContain('反馈已收到')
  expect(w.text()).not.toContain('补充反馈')
  expect(w.emitted('choose')).toBeUndefined()
  await w.get('[aria-label="喜欢这个推荐"]').trigger('click')
  await w.get('[aria-label="不太合适"]').trigger('click')
  expect(w.emitted('choose')).toEqual([['like'],['dislike']])
  w.unmount()
})
