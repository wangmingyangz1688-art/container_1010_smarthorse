import { describe, expect, it } from 'vitest'
import { explicitGroupSize } from './explicitGroupSize'

describe('explicit total headcount', () => {
  it.each([
    ['目前是4个男性朋友，打算打麻将和一起吃个饭', 4],
    ['我们一共四人，去吃饭', 4], ['总共十二人', 12],
    ['一个人想去看展', 1], ['我们2位朋友看电影', 2],
  ])('extracts %s', (text, expected) => expect(explicitGroupSize(text)).toBe(expected))
  it.each(['我和4个朋友', '4个孩子2个大人', '我们大概4人', '不是4人',
    '我们4到6人', '4人桌', '预算人均100元', '带4个孩子', '情侣约会', '独自带孩子出门'])('%s stays unresolved', text => {
    expect(explicitGroupSize(text)).toBe('')
  })
})
