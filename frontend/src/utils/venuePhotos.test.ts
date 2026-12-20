import { describe, it, expect, vi } from 'vitest'
import { createVenuePhotos } from './venuePhotos'

const place = { activity_type: 'play', poi_id: 'poi-1', venue_name: '展馆', venue_address: '一号路' }
const response = (...urls: string[]) => ({ success: true, data: { photo_urls: urls } })
describe('场所图片生命周期', () => {
  it('共享同一在途请求，方案换版本不清空同一地点', async () => {
    let resolve!: (v: any) => void
    const fetch = vi.fn(() => new Promise(r => { resolve = r }))
    const store = createVenuePhotos(fetch)
    const a = store.loadPlan({ city: '南京', timeline: [place] })
    const b = store.loadPlan({ city: '南京', plan_id: '新版', timeline: [place] })
    resolve(response('https://photos.test/a.jpg')); await Promise.all([a, b])
    await store.loadPlan({ city: '南京', timeline: [place] })
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(store.photos[store.key(place, '南京')]).toHaveLength(1)
  })
  it('第一站慢不会阻塞其他站，晚到的响应不会串到另一座城市', async () => {
    let resolve!: (v: any) => void
    const fetch = vi.fn((name: string, city?: string) => city === '上海' ? Promise.resolve(response('https://photos.test/sh.jpg')) : name === '展馆' ? new Promise(r => { resolve = r }) : Promise.resolve(response('https://photos.test/b.jpg')))
    const store = createVenuePhotos(fetch)
    const job = store.loadPlan({ city: '南京', timeline: [place, { ...place, poi_id: 'poi-2', venue_name: '餐厅' }] })
    await store.load(place, '上海')
    resolve(response('https://photos.test/nj.jpg')); await job
    expect(fetch).toHaveBeenCalledTimes(3)
    expect(store.photos[store.key(place, '上海')]).toEqual(['https://photos.test/sh.jpg'])
    expect(store.photos[store.key(place, '南京')]).toEqual(['https://photos.test/nj.jpg'])
  })
  it('坏图自动换下一张，全坏时显示错误且可手动重试', async () => {
    const fetch = vi.fn().mockResolvedValue(response('https://photos.test/a.jpg', 'https://photos.test/b.jpg'))
    const store = createVenuePhotos(fetch); const id = store.key(place, '南京')
    await store.load(place, '南京')
    store.reject(id, 'https://photos.test/a.jpg')
    expect(store.photos[id]).toEqual(['https://photos.test/b.jpg'])
    store.reject(id, 'https://photos.test/b.jpg')
    expect(store.status[id]).toBe('error')
    await store.load(place, '南京')
    expect(fetch).toHaveBeenCalledTimes(1)
    await store.load(place, '南京', true)
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(store.status[id]).toBe('ready')
  })
  it('空结果和接口失败分开呈现，不自动无限重试', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(response()).mockRejectedValueOnce(new Error('offline'))
    const store = createVenuePhotos(fetch); const id = store.key(place)
    await store.load(place); expect(store.status[id]).toBe('empty')
    await store.load(place, '', true); expect(store.status[id]).toBe('error')
    await store.load(place); expect(fetch).toHaveBeenCalledTimes(2)
  })
})
