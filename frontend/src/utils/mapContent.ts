export interface MapContentOptions {
  placeName: string
  order: number
  color: string
  icon: string
  typeLabel: string
  showReferenceWarning: boolean
}

function createStyledElement<K extends keyof HTMLElementTagNameMap>(
  documentRef: Document,
  tagName: K,
  cssText: string,
  text?: string
): HTMLElementTagNameMap[K] {
  const element = documentRef.createElement(tagName)
  element.style.cssText = cssText
  if (text !== undefined) {
    element.textContent = text
  }
  return element
}

/**
 * 创建高德 Marker 内容。
 *
 * 地点名只能通过 textContent 进入 DOM，不能被浏览器解释为 HTML。
 */
export function createMapMarkerContent(
  documentRef: Document,
  options: Pick<MapContentOptions, 'placeName' | 'order' | 'color'>
): HTMLDivElement {
  const root = createStyledElement(documentRef, 'div', 'cursor:pointer;')
  const orderBadge = createStyledElement(
    documentRef,
    'div',
    `
      background: ${options.color};
      color: white;
      border-radius: 50%;
      width: 34px;
      height: 34px;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 15px;
      font-weight: bold;
      box-shadow: 0 2px 8px rgba(0,0,0,0.35);
      border: 2.5px solid white;
      position: relative;
    `,
    String(options.order)
  )
  const placeLabel = createStyledElement(
    documentRef,
    'div',
    `
      font-size: 11px;
      color: #333;
      background: rgba(255,255,255,0.92);
      padding: 2px 6px;
      border-radius: 4px;
      white-space: nowrap;
      text-align: center;
      margin-top: 2px;
      box-shadow: 0 1px 3px rgba(0,0,0,0.15);
      max-width: 120px;
      overflow: hidden;
      text-overflow: ellipsis;
    `,
    options.placeName
  )

  root.append(orderBadge, placeLabel)
  return root
}

/**
 * 创建高德 InfoWindow 内容。
 *
 * 高德 JSAPI 支持 HTMLElement，因此无需拼接包含外部地点名的 HTML 字符串。
 */
export function createMapInfoWindowContent(
  documentRef: Document,
  options: Pick<
    MapContentOptions,
    'placeName' | 'order' | 'icon' | 'typeLabel' | 'showReferenceWarning'
  >
): HTMLDivElement {
  const root = createStyledElement(
    documentRef,
    'div',
    'padding:10px 14px;min-width:160px;'
  )
  const title = documentRef.createElement('strong')
  title.textContent = `${options.icon} ${options.placeName}`
  const detail = createStyledElement(
    documentRef,
    'div',
    'color:#666;font-size:12px;margin-top:4px;',
    `第 ${options.order} 站 · ${options.typeLabel}`
  )

  root.append(title, detail)

  if (options.showReferenceWarning) {
    root.append(
      createStyledElement(
        documentRef,
        'div',
        'color:#f59e0b;font-size:11px;margin-top:4px;',
        '📍 地图位置仅供参考'
      )
    )
  }

  return root
}
