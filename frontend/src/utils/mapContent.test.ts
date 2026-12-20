/** @vitest-environment jsdom */

import { describe, expect, it } from 'vitest'

import {
  createMapInfoWindowContent,
  createMapMarkerContent,
} from './mapContent'

const maliciousPlaceName = '<img src=x onerror="globalThis.__xss = true">危险地点'

describe('map content', () => {
  it('将 Marker 地点名作为纯文本渲染', () => {
    const content = createMapMarkerContent(document, {
      placeName: maliciousPlaceName,
      order: 1,
      color: '#4f46e5',
    })

    expect(content.textContent).toContain(maliciousPlaceName)
    expect(content.querySelector('img')).toBeNull()
  })

  it('将 InfoWindow 地点名作为纯文本渲染', () => {
    const content = createMapInfoWindowContent(document, {
      placeName: maliciousPlaceName,
      order: 2,
      icon: '📍',
      typeLabel: '其他',
      showReferenceWarning: true,
    })

    expect(content.textContent).toContain(maliciousPlaceName)
    expect(content.textContent).toContain('地图位置仅供参考')
    expect(content.querySelector('img')).toBeNull()
  })
})
