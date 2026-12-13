import DetectionResult from '../src/components/DetectionResult.vue'
import { mount } from './testUtils'

const report = {
  video: 'fall.mp4',
  behavior: '有人摔倒',
  provider: 'dashscope',
  model: 'qwen3-vl-plus',
  total_segments: 2,
  hits: [{ start: 0, end: 15, found: true, confidence: 'high', evidence: '有人倒地' }],
  hit_time_ranges: ['0-15s'],
  all_segments: [
    { start: 0, end: 15, found: true, confidence: 'high', evidence: '有人倒地' },
    { start: 15, end: 30, found: false, confidence: 'error', evidence: '调用失败: timeout' },
  ],
}

describe('DetectionResult', () => {
  it('展示摘要、命中证据和失败分段详情', () => {
    const wrapper = mount(DetectionResult, { report })
    const text = wrapper.element.textContent

    expect(text).toContain('检出 1 个相关片段')
    expect(text).toContain('00:00 – 00:15')
    expect(text).toContain('有人倒地')
    expect(text).toContain('分析失败')
    expect(text).toContain('调用失败: timeout')
    expect(text).toContain('1 个分段分析失败')
    wrapper.unmount()
  })

  it('保留可展开的原始 JSON 报告', () => {
    const wrapper = mount(DetectionResult, { report })

    expect(wrapper.element.querySelector('details')).not.toBeNull()
    expect(wrapper.element.querySelector('pre').textContent).toContain('"behavior": "有人摔倒"')
    wrapper.unmount()
  })

  it('全部分段失败时显示无法判断，而不是未检出', () => {
    const failedReport = {
      ...report,
      total_segments: 2,
      hits: [],
      hit_time_ranges: [],
      all_segments: [
        { start: 0, end: 15, found: false, confidence: 'error', evidence: '调用失败: timeout' },
        { start: 15, end: 30, found: false, confidence: 'error', evidence: '调用失败: timeout' },
      ],
    }
    const wrapper = mount(DetectionResult, { report: failedReport })
    const text = wrapper.element.textContent

    expect(wrapper.element.querySelector('.conclusion h3').textContent).toContain('全部分段分析失败')
    expect(wrapper.element.querySelector('.conclusion h3').textContent).not.toContain('未检出目标行为')
    expect(text).toContain('无法判断是否检出目标行为')
    wrapper.unmount()
  })

  it('字符串 false 不会在逐段结果中显示为检出', () => {
    const invalidReport = {
      ...report,
      total_segments: 1,
      hits: [],
      hit_time_ranges: [],
      all_segments: [
        { start: 0, end: 15, found: 'false', confidence: 'low', evidence: '未见目标行为' },
      ],
    }
    const wrapper = mount(DetectionResult, { report: invalidReport })

    expect(wrapper.element.querySelector('.segment-status').textContent).toContain('未检出')
    expect(wrapper.element.querySelector('.segment-status').textContent).not.toContain('检出行为')
    wrapper.unmount()
  })
})
