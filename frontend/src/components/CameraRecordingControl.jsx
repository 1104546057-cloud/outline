import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { authFetch } from '../utils/authFetch'

const formatDuration = seconds => {
  const total = Math.max(0, Math.floor(seconds || 0))
  return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}

export default function CameraRecordingControl({ deviceId, canRecord }) {
  const [session, setSession] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [now, setNow] = useState(Date.now())
  const mounted = useRef(true)
  const actionVersion = useRef(0)
  const actionPending = useRef(false)

  useEffect(() => {
    mounted.current = true
    const controller = new AbortController()
    let timer
    const refresh = async () => {
      const version = actionVersion.current
      try {
        const response = await authFetch(`/api/devices/${deviceId}/camera/record/status`, { signal: controller.signal, cache: 'no-store' })
        const data = await response.json()
        if (!response.ok) throw new Error(data.detail || '录像状态读取失败')
        if (!controller.signal.aborted && version === actionVersion.current && !actionPending.current) {
          setSession({ ...data, receivedAt: Date.now() })
          setError(data.error || '')
        }
      } catch (requestError) {
        if (!controller.signal.aborted && version === actionVersion.current && !actionPending.current) setError(requestError.message)
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 2500)
      }
    }
    if (deviceId) refresh()
    return () => {
      mounted.current = false
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [deviceId])

  useEffect(() => {
    if (!session?.recording) return undefined
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [session?.recording])

  const otherView = session?.recording && session.view !== 'gun'
  const duration = session?.recording
    ? (session.duration || 0) + Math.max(0, now - session.receivedAt) / 1000
    : session?.duration || 0

  const toggle = async () => {
    if (actionPending.current) return
    actionPending.current = true
    actionVersion.current += 1
    setBusy(true)
    setError('')
    const stopping = Boolean(session?.recording)
    try {
      const endpoint = stopping ? 'stop' : 'start?view=gun'
      const response = await authFetch(`/api/devices/${deviceId}/camera/record/${endpoint}`, { method: 'POST' })
      const data = await response.json()
      if (!response.ok) throw new Error(data.detail || '录像操作失败')
      if (mounted.current) {
        setSession({ ...data, recording: !stopping, saved: stopping, view: 'gun', duration: data.duration || 0, receivedAt: Date.now() })
        setNow(Date.now())
      }
    } catch (requestError) {
      if (mounted.current) setError(requestError.message)
    } finally {
      actionPending.current = false
      actionVersion.current += 1
      if (mounted.current) setBusy(false)
    }
  }

  const resultUrl = `/patrol/results?type=video${session?.saved && session.filename ? `&file=${encodeURIComponent(session.filename)}` : ''}`
  return (
    <div className="va-recording-control" aria-label="枪机视频录制">
      <div className="va-recording-actions">
        <span className={session?.recording ? 'va-recording-indicator active' : 'va-recording-indicator'}>
          {session?.recording ? `● REC ${formatDuration(duration)}` : '巡检录像'}
        </span>
        <button type="button" className={`va-inference-toggle ${session?.recording ? 'va-recording-stop' : ''}`}
          disabled={busy || !session || otherView || (!session.recording && !canRecord)} onClick={toggle}>
          {busy ? '处理中…' : otherView ? '其他通道录制中' : session?.recording ? '停止并保存' : '开始录制'}
        </button>
        <Link to={resultUrl}>查看巡检成果</Link>
      </div>
      <small aria-live="polite">
        {error || session?.warning || (session?.saved ? `已保存：${session.filename}（${formatDuration(session.duration)}）` : session?.finalizing ? '视频正在保存中…' : session?.recording ? '后台录制中，切换页面不会停止；点击停止后保存。' : '保存到巡检成果的视频分类，有进行中的巡检任务时自动关联。')}
      </small>
    </div>
  )
}
