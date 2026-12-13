import { onBeforeUnmount, reactive, ref } from 'vue'

function cameraError(error) {
  const name = error?.name
  if (name === 'NotAllowedError' || name === 'SecurityError') {
    return '摄像头权限被拒绝。请在浏览器网站设置中允许摄像头权限，然后重试。'
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
    return '未找到可用摄像头，请连接设备后重试。'
  }
  if (name === 'NotReadableError' || name === 'AbortError') {
    return '摄像头无法读取，可能正被其他程序占用，请关闭占用程序后重试。'
  }
  return `无法启动摄像头：${error?.message || '未知错误'}`
}

export function useCameraCapture({
  getConfig, beforeCapture, submitWindow, recordSkipped,
  stopSession, finishSession, onStatus, onError, onWindowResult,
}) {
  const videoElement = ref(null)
  const status = reactive({
    starting: false, running: false, stopping: false, pending: 0, completed: 0, skipped: 0, captured: 0,
    lastAllocatedEnd: 0,
  })
  let mediaStream = null
  let captureTimer = null
  let captureCanvas = null
  let current = null
  let pendingStart = null
  let sequence = 0
  let destroyed = false

  function clock() {
    return globalThis.performance?.now() ?? Date.now()
  }

  function sync(session = current) {
    if (session && session !== current) return
    status.starting = session ? session.starting : status.starting
    status.running = Boolean(session?.running)
    status.stopping = session ? Boolean(session.stopping) : status.stopping
    status.pending = session?.pending ?? 0
    status.completed = session?.completed ?? 0
    status.skipped = session?.skipped ?? 0
    status.captured = session?.captured ?? 0
    status.lastAllocatedEnd = session?.currentWindow?.end ?? status.lastAllocatedEnd
    onStatus?.({ ...status })
  }

  function stopStream(stream = mediaStream) {
    stream?.getTracks().forEach((track) => track.stop())
    if (stream === mediaStream) mediaStream = null
  }

  function skip(session, window, reasonType, reason) {
    if (session !== current) return
    session.skipped += 1
    sync(session)
    const request = Promise.resolve(recordSkipped?.({
      ...window, captureId: session.id, context: session.context, signal: session.controller.signal,
    }, reasonType, reason)).then((response) => {
      onWindowResult?.(session, response)
    }).catch((error) => {
      if (session === current && error?.name !== 'AbortError') onError?.(error)
    }).finally(() => session.requests.delete(request))
    session.requests.add(request)
  }

  function finalize(session, window) {
    if (!window.frames.length) {
      skip(session, window, 'no_frames', '该时间窗口未采集到有效画面，未进行模型分析。')
      return
    }
    if (session.pending >= session.workers) {
      skip(session, window, 'queue_full', '分析队列已满，该时间窗口已跳过，未进行模型分析。')
      return
    }
    session.pending += 1
    const request = Promise.resolve(submitWindow?.({
      ...window, captureId: session.id, context: session.context, signal: session.controller.signal,
    })).then((response) => {
      onWindowResult?.(session, response)
      session.completed += 1
    }).catch((error) => {
      if (session === current && error?.name !== 'AbortError') onError?.(error)
    }).finally(() => {
      session.pending -= 1
      session.requests.delete(request)
      sync(session)
    })
    session.requests.add(request)
    sync(session)
  }

  function closeElapsed(session, elapsed) {
    while (session.currentWindow && elapsed >= session.currentWindow.end) {
      const completed = session.currentWindow
      finalize(session, completed)
      session.currentWindow = {
        id: `window-${String(session.nextWindow++).padStart(9, '0')}`,
        start: completed.end, end: completed.end + session.segment, frames: [],
      }
    }
  }

  async function captureFrame() {
    const video = videoElement.value
    if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return null
    const scale = Math.min(1, 640 / Math.max(video.videoWidth, video.videoHeight))
    captureCanvas ??= document.createElement('canvas')
    captureCanvas.width = Math.max(1, Math.round(video.videoWidth * scale))
    captureCanvas.height = Math.max(1, Math.round(video.videoHeight * scale))
    const context = captureCanvas.getContext('2d')
    if (!context) throw new Error('浏览器无法创建 Canvas 2D 上下文')
    context.drawImage(video, 0, 0, captureCanvas.width, captureCanvas.height)
    return new Promise((resolve, reject) => {
      captureCanvas.toBlob(
        (blob) => blob ? resolve(blob) : reject(new Error('浏览器未能生成 JPEG 帧')),
        'image/jpeg', 0.82,
      )
    })
  }

  async function captureTick() {
    const session = current
    if (!session?.running || session.captureBusy) return
    session.captureBusy = true
    try {
      const elapsed = Math.max(0, (clock() - session.startedAt) / 1000)
      closeElapsed(session, elapsed)
      const target = session.currentWindow
      const blob = await captureFrame()
      if (session !== current || !session.running || target !== session.currentWindow) return
      if (blob) {
        const offset = Math.max(target.start, Math.min(
          target.end - 0.000001, (clock() - session.startedAt) / 1000,
        ))
        const previous = target.frames.at(-1)?.offset ?? -Infinity
        target.frames.push({ blob, offset: Math.max(offset, previous + 0.000001) })
        session.captured += 1
        sync(session)
      }
    } finally {
      session.captureBusy = false
    }
  }

  function scheduleNextTick(session = current) {
    if (destroyed) return
    if (session !== current || !session?.running) return
    const interval = 1000 / (session.fps || 1)
    const now = clock()
    // 绝对节拍：目标时刻 = 上一拍 + 间隔，抽帧耗时不再叠加进周期，
    // 实际帧率贴近配置 fps；落后超过一拍时对齐当前时刻，避免补帧风暴。
    let target = (session.lastTickAt ?? now) + interval
    if (target < now - interval) target = now
    session.lastTickAt = target
    captureTimer = window.setTimeout(() => {
      captureTimer = null
      void captureTick().catch((error) => {
        onError?.(error)
        void stop()
      }).finally(() => {
        scheduleNextTick(session)
      })
    }, Math.max(0, target - now))
  }

  function clearCancelledStart() {
    if (destroyed || current) return
    Object.assign(status, { starting: false, running: false, stopping: false, pending: 0 })
    sync(null)
  }

  async function cleanupDetachedContext(context) {
    let succeeded = true
    try {
      await stopSession?.(context, { endOffset: 0, lastAllocatedEnd: 0 })
    } catch {
      succeeded = false
    }
    try {
      await finishSession?.(context)
    } catch {
      succeeded = false
    }
    return succeeded
  }

  function runSessionStop(session) {
    if (session.stopPromise) return session.stopPromise
    session.stopping = true
    sync(session)
    session.stopPromise = (async () => {
      let succeeded = false
      try {
        if (!session.stopSucceeded) {
          try {
            await stopSession?.(session.context, session.stopOffsets)
            session.stopSucceeded = true
          } catch (error) {
            if (!session.finishOnStopFailure && typeof finishSession !== 'function') throw error
          }
        }
        await Promise.allSettled([...session.requests])
        if (session === current || destroyed) await finishSession?.(session.context)
        succeeded = true
        return true
      } catch (error) {
        if (session === current && error?.name !== 'AbortError') onError?.(error)
        return false
      } finally {
        session.stopPromise = null
        session.stopping = !succeeded
        sync(session)
      }
    })()
    return session.stopPromise
  }

  async function start() {
    if (status.starting || status.running || status.stopping) return
    if (!navigator.mediaDevices?.getUserMedia) {
      onError?.(new Error('当前浏览器无法调用摄像头。请使用支持摄像头的现代浏览器，并通过 localhost 或 HTTPS 访问。'))
      return
    }
    const id = ++sequence
    if (current) {
      current.running = false
      current.controller.abort()
    }
    current = null
    const startup = {
      id, controller: null, cleanupSucceeded: true, stopPromise: null,
    }
    startup.done = new Promise((resolve) => { startup.resolveDone = resolve })
    pendingStart = startup
    Object.assign(status, { starting: true, running: false, stopping: false, pending: 0, completed: 0, skipped: 0, captured: 0 })
    sync(null)

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false })
      if (destroyed || id !== sequence) {
        stopStream(stream)
        clearCancelledStart()
        return
      }
      mediaStream = stream
      videoElement.value.srcObject = stream
      await videoElement.value.play()
      const config = getConfig()
      const controller = new AbortController()
      startup.controller = controller
      const context = await beforeCapture?.({ id, signal: controller.signal })
      if (destroyed || id !== sequence) {
        stopStream(stream)
        if (context) {
          if (destroyed) {
            startup.cleanupSucceeded = await cleanupDetachedContext(context)
          } else {
            current = {
              id, context, ...config, startedAt: clock(), controller,
              starting: false, running: false, stopping: true, pending: 0, completed: 0, skipped: 0, captured: 0,
              captureBusy: false, nextWindow: 1, requests: new Set(), currentWindow: null,
              stopOffsets: { endOffset: 0, lastAllocatedEnd: 0 }, stopSucceeded: false, stopPromise: null,
              finishOnStopFailure: true,
            }
            startup.cleanupSucceeded = await runSessionStop(current)
          }
        } else {
          clearCancelledStart()
        }
        return
      }
      const startedAt = clock()
      current = {
        id, context, ...config, startedAt, controller,
        starting: false, running: true, stopping: false, pending: 0, completed: 0, skipped: 0, captured: 0,
        captureBusy: false, nextWindow: 1, requests: new Set(),
        currentWindow: { id: 'window-000000000', start: 0, end: config.segment, frames: [] },
        stopOffsets: null, stopSucceeded: false, stopPromise: null, finishOnStopFailure: false,
      }
      stream.getVideoTracks().forEach((track) => {
        track.addEventListener?.('ended', () => {
          if (current?.id === id && current.running) {
            onError?.(new Error('摄像头连接已中断，检测已停止。'))
            void stop()
          }
        })
      })
      sync()
      void captureTick().catch((error) => {
        onError?.(error)
        void stop()
      })
      scheduleNextTick()
    } catch (error) {
      stopStream()
      if (id !== sequence || destroyed) {
        clearCancelledStart()
        return
      }
      Object.assign(status, { starting: false, running: false, stopping: false, pending: 0 })
      sync(null)
      onError?.(cameraError(error))
    } finally {
      if (pendingStart === startup) pendingStart = null
      startup.resolveDone(startup.cleanupSucceeded)
    }
  }

  function stop() {
    const session = current
    if (session?.stopPromise) return session.stopPromise
    if (!session && pendingStart?.stopPromise) return pendingStart.stopPromise

    window.clearTimeout(captureTimer)
    captureTimer = null
    if (!session && pendingStart) {
      const startup = pendingStart
      sequence += 1
      startup.controller?.abort()
      status.starting = false
      status.stopping = true
      stopStream()
      if (videoElement.value) videoElement.value.srcObject = null
      sync(null)
      startup.stopPromise = startup.done
      return startup.stopPromise
    }

    if (session) {
      if (!session.stopOffsets) {
        const stoppedElapsed = Math.max(0, (clock() - session.startedAt) / 1000)
        if (session.running) {
          closeElapsed(session, stoppedElapsed)
          const finalWindow = session.currentWindow
          if (finalWindow) {
            // 尾窗无论有无帧都走统一归档：零帧尾窗按 no_frames 跳过，
            // 与会话中途空窗一致，不能留给收尾补记成 missing 而错报原因。
            const actualEnd = Math.max(finalWindow.start + 0.001, Math.min(stoppedElapsed, finalWindow.end))
            finalize(session, { ...finalWindow, end: actualEnd })
          }
        }
        const allocatedEnd = session.currentWindow?.end ?? stoppedElapsed
        session.running = false
        session.currentWindow = null
        session.stopOffsets = {
          endOffset: stoppedElapsed,
          lastAllocatedEnd: Math.min(allocatedEnd, stoppedElapsed),
        }
      }
      stopStream()
      if (videoElement.value) videoElement.value.srcObject = null
      return runSessionStop(session)
    }

    sequence += status.starting ? 1 : 0
    status.starting = false
    status.stopping = false
    stopStream()
    if (videoElement.value) videoElement.value.srcObject = null
    sync(null)
    return Promise.resolve(true)
  }

  onBeforeUnmount(() => {
    destroyed = true
    sequence += 1
    window.clearTimeout(captureTimer)
    pendingStart?.controller?.abort()
    const session = current
    current = null
    session?.controller.abort()
    if (session) session.running = false
    stopStream()
  })

  return { videoElement, status, start, stop }
}
