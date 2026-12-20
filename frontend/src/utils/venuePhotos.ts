import { reactive } from 'vue'

/** Page-local cache: plan revisions must not reset images for unchanged POIs. */
export function createVenuePhotos(fetchPhotos: (name: string, city?: string) => Promise<any>) {
  const photos = reactive<Record<string, string[]>>({})
  const status = reactive<Record<string, 'loading' | 'ready' | 'empty' | 'error'>>({})
  const index = reactive<Record<string, number>>({})
  const inFlight = new Map<string, Promise<void>>()
  const rejected = new Map<string, Set<string>>()
  const key = (item: any, city = '') => JSON.stringify([city, item.poi_id || '', item.venue_name || '', item.venue_address || ''])
  async function load(item: any, city = '', retry = false): Promise<void> {
    if (!item.venue_name || item.activity_type === 'transport') return
    const id = key(item, city)
    if (inFlight.has(id)) return inFlight.get(id)!
    if (!retry && status[id]) return
    status[id] = 'loading'
    if (retry) rejected.delete(id)
    const task = (async () => {
      try {
        const response = await fetchPhotos(item.venue_name, city || undefined)
        if (!response?.success) throw new Error('图片查询未成功')
        const urls = response.data?.photo_urls?.length ? response.data.photo_urls : [response.data?.photo_url]
        photos[id] = [...new Set<string>(urls.filter((url: unknown) => typeof url === 'string' && /^https?:\/\//.test(url)))].filter(url => !rejected.get(id)?.has(url))
        index[id] = Math.min(index[id] || 0, Math.max(0, photos[id].length - 1))
        status[id] = photos[id].length ? 'ready' : 'empty'
      } catch { status[id] = 'error' }
      finally { inFlight.delete(id) }
    })()
    inFlight.set(id, task)
    return task
  }
  async function loadPlan(plan: any) {
    const items = (plan?.timeline || []).filter((i: any) => i.activity_type !== 'transport' && i.venue_name)
    // A slow first venue must not block every image below it.
    let cursor = 0
    await Promise.all(Array.from({ length: Math.min(3, items.length) }, async () => {
      while (cursor < items.length) await load(items[cursor++], plan.city || '')
    }))
  }
  function reject(id: string, url: string) {
    if (!url) return
    const failed = rejected.get(id) || new Set<string>()
    failed.add(url); rejected.set(id, failed)
    photos[id] = (photos[id] || []).filter(candidate => !failed.has(candidate))
    index[id] = 0
    status[id] = photos[id].length ? 'ready' : 'error'
  }
  return { photos, status, index, key, load, loadPlan, reject }
}
