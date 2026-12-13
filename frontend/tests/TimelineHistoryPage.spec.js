import TimelineHistoryPage from '../src/components/TimelineHistoryPage.vue'
import { flushPromises, mount } from './testUtils'

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

const summary = {
  id: 's1', status: 'completed', started_at: '2026-12-05T00:00:00+00:00',
  ended_at: '2026-12-05T00:01:00+00:00', behaviors: [{ id: 'b1', name: '写作业' }],
  observations: [{ status: 'success' }, { status: 'missing' }], events: [], evidence: [], unknown_intervals: [],
}
const detail = {
  ...summary,
  behaviors: [{ id: 'b1', name: '写作业', kind: 'continuous' }],
  observations: [{ window_id: 'w0', status: 'error', error_detail: '模型失败', assessments: {} }],
  events: [{
    event_id: 'event-1', behavior_id: 'b1', record_type: 'event', state: 'final',
    start_offset: 0, end_offset: 30, start_at: '2026-12-05T00:00:00+00:00',
    end_at: '2026-12-05T00:00:30+00:00', coverage_seconds: 30, effective_seconds: 30,
    evidence_summary: '孩子正在书写', confidence_summary: { high: 1, medium: 0, low: 0 },
    has_unknown_gap: false,
  }],
}

function clickButton(root, text) {
  const button = Array.from(root.querySelectorAll('button')).find((item) => item.textContent.trim() === text)
  expect(button, `找不到按钮：${text}`).toBeTruthy()
  button.click()
}

describe('TimelineHistoryPage', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('历史显示正常/中断状态和未知比例，打开详情并提供三种导出地址', async () => {
    const fetchMock = vi.fn().mockImplementation((url) => {
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({
        items: [summary, { ...summary, id: 's2', status: 'interrupted', observations: [] }],
        total: 2, page: 1, page_size: 20,
      }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      if (url === '/timeline/sessions/s1') return Promise.resolve(response(detail))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineHistoryPage)
    await flushPromises()

    const toolbar = wrapper.element.querySelector('.history-toolbar')
    expect(toolbar).not.toBeNull()
    expect(toolbar.querySelector('.history-query-field #history-date')).not.toBeNull()
    const query = [...toolbar.querySelectorAll('button')].find((button) => button.textContent.trim() === '查询')
    expect(query.classList.contains('ui-button', 'ui-button-primary')).toBe(true)
    expect(wrapper.element.querySelector('.history-results-heading')).not.toBeNull()
    expect(wrapper.element.querySelector('.retention-intro')).not.toBeNull()
    const clear = wrapper.element.querySelector('.history-danger-zone button')
    expect(clear.classList.contains('ui-button', 'ui-button-danger')).toBe(true)
    expect(toolbar.textContent).not.toContain('清空全部历史')
    expect(wrapper.element.querySelector('.history-danger-zone').textContent).toContain('清空全部历史')
    const table = wrapper.element.querySelector('.history-table')
    expect(table).not.toBeNull()
    const rows = table.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toContain('2026')
    const startedAt = rows[0].querySelector('time')
    expect(startedAt.getAttribute('datetime')).toBe(summary.started_at)
    expect(startedAt.textContent).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/)
    expect(rows[0].textContent).toContain('写作业')
    expect(rows[0].textContent).toContain('正常完成')
    expect(rows[0].textContent).toContain('未知 50%')
    expect(rows[1].textContent).toContain('异常中断')
    expect(rows[0].querySelector('.history-status').classList.contains('status-pill', 'is-success')).toBe(true)
    expect(rows[1].querySelector('.history-status').classList.contains('status-pill', 'is-danger')).toBe(true)
    expect(rows[0].querySelector('.history-unknown')).not.toBeNull()
    for (const action of ['查看', '删除']) {
      const button = [...rows[0].querySelectorAll('button')].find((item) => item.textContent.trim() === action)
      expect(button.classList.contains('ui-button', action === '删除' ? 'ui-button-danger' : 'ui-button-secondary')).toBe(true)
    }
    clickButton(rows[0], '查看')
    await flushPromises()
    expect(wrapper.element.textContent).toContain('模型失败')
    expect(wrapper.element.querySelector('.history-detail .review-table')).not.toBeNull()
    const content = wrapper.element.querySelector('.history-page-content')
    const page = wrapper.element.querySelector('.timeline-history-page')
    expect(content, '历史内容需要独立滚动容器，避免长列表撑高整页').not.toBeNull()
    expect(content.parentElement).toBe(page)
    expect(wrapper.element.querySelector('.page-intro').parentElement).toBe(page)
    for (const selector of ['.history-panel', '.retention-panel', '.history-danger-zone', '.history-detail']) {
      expect(content.querySelector(selector), `历史滚动容器应包含 ${selector}`).not.toBeNull()
    }
    for (const format of ['json', 'csv', 'zip']) {
      const link = wrapper.element.querySelector(`a[data-export="${format}"]`)
      expect(link.getAttribute('href')).toBe(`/timeline/sessions/s1/export?format=${format}`)
      expect(link.getAttribute('download')).not.toBeNull()
      expect(link.classList.contains('ui-button', 'ui-button-secondary', 'ui-button-small')).toBe(true)
    }
    wrapper.unmount()
  })

  it('按查询日期展示每个行为的事件次数、有效时长和未知时长', async () => {
    const fetchMock = vi.fn().mockImplementation((url) => {
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({ items: [summary], total: 1, page: 1, page_size: 20 }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      if (url.startsWith('/timeline/daily?')) return Promise.resolve(response({
        b1: { event_count: 2, effective_seconds: 90, unknown_seconds: 15 },
      }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineHistoryPage)
    await flushPromises()
    const date = wrapper.element.querySelector('#history-date')
    date.value = '2026-12-05'
    date.dispatchEvent(new Event('input', { bubbles: true }))
    clickButton(wrapper.element, '查询')
    await flushPromises()

    const dailyCall = fetchMock.mock.calls.find(([url]) => url.startsWith('/timeline/daily?'))
    expect(dailyCall[0]).toContain('date=2026-12-05')
    const daily = wrapper.element.querySelector('.daily-summary')
    expect(daily).not.toBeNull()
    expect(daily.textContent).toContain('写作业')
    expect(daily.textContent).toContain('2 次')
    expect(daily.textContent).toContain('有效 90 秒')
    expect(daily.textContent).toContain('未知 15 秒')
    wrapper.unmount()
  })

  it('家庭与全天 RTSP 会话都标注 RTSP 摄像头来源', async () => {
    const sessions = [
      { ...summary, id: 'family-rtsp', source: 'rtsp_camera' },
      { ...summary, id: 'daily-rtsp', source: 'daily_rtsp_camera' },
      { ...summary, id: 'browser', source: 'browser_camera' },
    ]
    const fetchMock = vi.fn().mockImplementation((url) => {
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({
        items: sessions, total: 3, page: 1, page_size: 20,
      }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineHistoryPage)
    await flushPromises()

    const rows = wrapper.element.querySelectorAll('.history-table tbody tr')
    expect(rows[0].querySelector('[data-label="来源"]').textContent).toContain('RTSP 摄像头')
    expect(rows[1].querySelector('[data-label="来源"]').textContent).toContain('RTSP 摄像头')
    expect(rows[2].querySelector('[data-label="来源"]').textContent).not.toContain('RTSP 摄像头')
    expect(rows[0].querySelector('.history-source').classList.contains('status-pill')).toBe(true)
    wrapper.unmount()
  })

  it('删除会话需要确认，有待清理文件时显示告警而不是全部删除完成', async () => {
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({ items: [summary], total: 1, page: 1, page_size: 20 }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      if (url === '/timeline/sessions/s1' && options.method === 'DELETE') {
        return Promise.resolve(response({ deleted_sessions: 1, pending_file_deletions: 2 }))
      }
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('confirm', vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true))
    const wrapper = mount(TimelineHistoryPage)
    await flushPromises()
    clickButton(wrapper.element, '删除')
    await flushPromises()
    expect(fetchMock.mock.calls.some(([, options]) => options.method === 'DELETE')).toBe(false)

    clickButton(wrapper.element, '删除')
    await flushPromises()
    expect(wrapper.element.textContent).toContain('2 个文件待清理')
    expect(wrapper.element.textContent).not.toContain('全部删除完成')
    wrapper.unmount()
  })

  it('保存保留期并按要求确认清空全部历史', async () => {
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      if (url === '/timeline/sessions' && options.method === 'DELETE') return Promise.resolve(response({ deleted_sessions: 0, pending_file_deletions: 0 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const wrapper = mount(TimelineHistoryPage)
    await flushPromises()
    expect(wrapper.element.querySelector('.history-empty')).not.toBeNull()

    const retention = wrapper.element.querySelector('#retention-days')
    retention.value = '7'
    retention.dispatchEvent(new Event('change', { bubbles: true }))
    clickButton(wrapper.element, '保存保留设置')
    await flushPromises()
    const preferenceCall = calls.find(([url, options]) => url === '/timeline/preferences' && options.method === 'PUT')
    expect(JSON.parse(preferenceCall[1].body)).toEqual({ retention_days: 7, evidence_limit_gib: 2 })

    clickButton(wrapper.element, '清空全部历史')
    await flushPromises()
    expect(calls.some(([url, options]) => url === '/timeline/sessions?confirm=delete_all' && options.method === 'DELETE')).toBe(true)
    expect(wrapper.element.textContent).toContain('历史记录已清空')
    wrapper.unmount()
  })
})
