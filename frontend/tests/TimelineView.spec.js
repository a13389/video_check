import TimelineView from '../src/components/TimelineView.vue'
import { flushPromises, mount } from './testUtils'

const report = {
  id: 'session-1', status: 'completed',
  started_at: '2026-12-04T16:00:00+00:00', ended_at: '2026-12-04T16:02:00+00:00',
  behaviors: [
    { id: 'homework', name: '写作业', kind: 'continuous' },
    { id: 'delivery', name: '疑似物品送达', kind: 'instant' },
  ],
  observations: [],
  events: [
    {
      event_id: 'event-1', behavior_id: 'homework', record_type: 'event', state: 'final',
      start_offset: 0, end_offset: 90, start_at: '2026-12-04T16:00:00+00:00',
      end_at: '2026-12-04T16:01:30+00:00', coverage_seconds: 90, effective_seconds: 60,
      evidence_summary: '孩子正在书写', confidence_summary: { high: 2, medium: 0, low: 0 },
      has_unknown_gap: true, source_window_ids: ['w0', 'w1'],
    },
    {
      event_id: 'candidate-1', behavior_id: 'delivery', record_type: 'candidate', state: 'final',
      start_offset: 90, end_offset: 105, start_at: '2026-12-04T16:01:30+00:00',
      end_at: '2026-12-04T16:01:45+00:00', coverage_seconds: 15, effective_seconds: 15,
      evidence_summary: '有人放下物品，需人工确认', confidence_summary: { high: 0, medium: 0, low: 1 },
      has_unknown_gap: false, source_window_ids: ['w2'],
    },
    {
      event_id: 'event-2', behavior_id: 'delivery', record_type: 'event', state: 'final',
      start_offset: 30, end_offset: 45, start_at: '2026-12-04T16:00:30+00:00',
      end_at: '2026-12-04T16:00:45+00:00', coverage_seconds: 15, effective_seconds: 15,
      evidence_summary: '有人将物品放在门口', confidence_summary: { high: 1, medium: 0, low: 0 },
      has_unknown_gap: false, source_window_ids: ['w1'],
    },
  ],
  unknown_intervals: [{ behavior_id: 'homework', start_offset: 105, end_offset: 120, error_detail: '网络失败' }],
  evidence: [
    {
      id: 'evidence-1', event_id: 'event-1', behavior_id: 'homework',
      captured_offset: 15, time_precision: 'captured', evidence_status: 'ready',
    },
  ],
}

describe('TimelineView', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('将不同行为的事件和未知区间按开始时间排成统一审核表格', () => {
    const wrapper = mount(TimelineView, { report })
    const table = wrapper.element.querySelector('.review-table')
    expect(table).not.toBeNull()
    expect(wrapper.element.querySelector('.timeline-review-heading')?.textContent || '').toContain('4 条记录')
    expect(wrapper.element.querySelector('.timeline-track')).toBeNull()
    const rows = [...table.querySelectorAll('tbody tr')]
    expect(rows.map((row) => row.getAttribute('data-review-id'))).toEqual([
      'event-1', 'event-2', 'candidate-1', 'unknown-homework-105',
    ])
    expect(rows[0].textContent).toContain('写作业')
    expect(rows[0].textContent).toContain('正式事件')
    expect(rows[0].textContent).toContain('覆盖 90 秒')
    expect(rows[0].textContent).toContain('有效 60 秒')
    expect(rows[0].textContent).toContain('存在未知缺口')
    expect(rows[1].textContent).toContain('疑似物品送达')
    expect(rows[2].textContent).toContain('待确认')
    expect(rows[3].classList.contains('review-unknown')).toBe(true)
    expect(rows[3].textContent).toContain('结果未知')
    expect(rows[3].textContent).toContain('网络失败')
    expect(rows[0].querySelector('.review-status').classList.contains('is-success')).toBe(true)
    expect(rows[2].querySelector('.review-status').classList.contains('is-warning')).toBe(true)
    expect(rows[3].querySelector('.review-status').classList.contains('is-muted')).toBe(true)
    expect(wrapper.element.querySelector('.review-event').getAttribute('data-texture')).toBe('solid')
    expect(wrapper.element.querySelector('.review-candidate').getAttribute('data-texture')).toBe('striped')
    wrapper.unmount()
  })

  it('未知区间的浮点秒数使用易读精度', () => {
    const localReport = JSON.parse(JSON.stringify(report))
    localReport.unknown_intervals = [{ behavior_id: 'homework', start_offset: 105.126, end_offset: 120.678, error_detail: '网络失败' }]
    const wrapper = mount(TimelineView, { report: localReport })
    const row = wrapper.element.querySelector('.review-unknown')
    expect(row.textContent).toContain('105.13～120.68')
    expect(row.textContent).not.toContain('105.126')
    wrapper.unmount()
  })

  it('以查询时区显示跨午夜本地时间，并保留事件选择详情', async () => {
    const selected = vi.fn()
    const wrapper = mount(TimelineView, { report, timezone: 'Asia/Shanghai', onSelectEvent: selected })
    expect(wrapper.element.textContent).toContain('2026-12-05')
    expect(wrapper.element.textContent).toContain('00:00')
    const button = wrapper.element.querySelector('button[data-event-id="event-1"]')
    button.click()
    await flushPromises()
    expect(selected).toHaveBeenCalledWith(expect.objectContaining({ event_id: 'event-1' }))
    expect(wrapper.element.textContent).toContain('孩子正在书写')
    expect(wrapper.element.querySelector('.event-detail-layout')).not.toBeNull()
    const close = wrapper.element.querySelector('.event-detail-header button')
    expect(close.classList.contains('ui-button', 'ui-button-ghost', 'ui-button-small')).toBe(true)
    const remove = wrapper.element.querySelector('.event-detail > .danger-button')
    expect(remove.classList.contains('ui-button', 'ui-button-danger')).toBe(true)
    wrapper.unmount()
  })

  it('已打开详情使用同 ID 的最新事件摘要，ID 消失后关闭', async () => {
    const Host = {
      components: { TimelineView },
      data: () => ({ currentReport: JSON.parse(JSON.stringify(report)) }),
      template: '<TimelineView :report="currentReport" />',
    }
    const wrapper = mount(Host)
    wrapper.element.querySelector('button[data-event-id="event-1"]').click()
    await flushPromises()
    expect(wrapper.element.textContent).toContain('孩子正在书写')

    const updated = JSON.parse(JSON.stringify(wrapper.vm.currentReport))
    updated.events[0] = {
      ...updated.events[0], end_offset: 150, coverage_seconds: 150,
      effective_seconds: 120, evidence_summary: '最新摘要：仍在持续书写',
    }
    wrapper.vm.currentReport = updated
    await flushPromises()
    expect(wrapper.element.querySelector('.event-detail').textContent).toContain('最新摘要：仍在持续书写')
    expect(wrapper.element.querySelector('.event-detail').textContent).toContain('有效 120 秒')
    expect(wrapper.element.querySelector('.event-detail').textContent).not.toContain('孩子正在书写')

    const removed = JSON.parse(JSON.stringify(updated))
    removed.events = removed.events.filter((event) => event.event_id !== 'event-1')
    wrapper.vm.currentReport = removed
    await flushPromises()
    expect(wrapper.element.querySelector('.event-detail')).toBeNull()
    wrapper.unmount()
  })

  it('详情展示证据地址、真实帧时间和原始证据，并可键盘切换截图', async () => {
    const localReport = JSON.parse(JSON.stringify(report))
    localReport.evidence.push({
      id: 'evidence-2', event_id: 'event-1', behavior_id: 'homework',
      captured_offset: 30.5, time_precision: 'estimated', evidence_status: 'ready',
    })
    const wrapper = mount(TimelineView, { report: localReport })
    wrapper.element.querySelector('button[data-event-id="event-1"]').click()
    await flushPromises()

    const image = wrapper.element.querySelector('.event-detail img')
    for (const control of wrapper.element.querySelectorAll('.evidence-controls button')) {
      expect(control.classList.contains('ui-button', 'ui-button-secondary', 'ui-button-small')).toBe(true)
    }
    expect(image.getAttribute('src')).toBe('/evidence/evidence-1')
    expect(wrapper.element.textContent).toContain('真实采集时间')
    expect(wrapper.element.textContent).toContain('孩子正在书写')
    image.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flushPromises()
    expect(wrapper.element.querySelector('.event-detail img').getAttribute('src')).toBe('/evidence/evidence-2')
    expect(wrapper.element.textContent).toContain('估算时间')
    wrapper.unmount()
  })

  it('失败观察不会被描述为确认未发生，缺图给出原因', async () => {
    const failed = {
      ...report, behaviors: [report.behaviors[0]], events: [], evidence: [],
      observations: [
        { window_id: 'w0', status: 'error', error_detail: '网络失败', assessments: {} },
        { window_id: 'w1', status: 'missing', error_detail: '窗口已分配但未返回结果', assessments: {} },
      ],
    }
    const wrapper = mount(TimelineView, { report: failed })
    expect(wrapper.element.textContent).not.toContain('确认未发生')
    expect(wrapper.element.textContent).toContain('网络失败')
    expect(wrapper.element.textContent).toContain('窗口已分配但未返回结果')
    expect(wrapper.element.textContent).toContain('有 2 个窗口失败、跳过或未返回')
    wrapper.unmount()

    const noImage = mount(TimelineView, { report: { ...report, evidence: [] } })
    noImage.element.querySelector('button[data-event-id="event-1"]').click()
    await flushPromises()
    expect(noImage.element.textContent).toContain('没有可用截图')
    noImage.unmount()
  })
})
