import { useCallback, useEffect, useRef, useState } from 'react'
import { authFetch } from '../utils/authFetch'

export default function CameraPtzControl({ deviceId, connected }) {
  const [available, setAvailable] = useState(false)
  const [active, setActive] = useState('')
  const [error, setError] = useState('')
  const mounted = useRef(true)
  const held = useRef(null)
  const timer = useRef(null)
  const sequence = useRef(0)
  const controlId = useRef(`ptz-${Date.now()}-${Math.random().toString(36).slice(2)}`)

  const request = useCallback(async (action, continuous = false, signal) => {
    const response = await authFetch(`/api/devices/${deviceId}/camera/ptz`, {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, continuous, control_id: controlId.current, sequence: ++sequence.current }),
    })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || '云台控制失败')
    return data
  }, [deviceId])

  const release = useCallback((force = false) => {
    if (!held.current && !force) return
    held.current = null
    clearTimeout(timer.current)
    if (mounted.current) setActive('')
    // Send release immediately, including while a renewal response is pending.
    // The vehicle rejects older sequence numbers arriving after this stop.
    request('stop').catch(requestError => {
      if (mounted.current) setError(requestError.message)
    })
  }, [request])

  useEffect(() => {
    mounted.current = true
    setAvailable(false)
    const controller = new AbortController()
    if (connected) {
      request('status', false, controller.signal).then(() => {
        if (!controller.signal.aborted) { setAvailable(true); setError('') }
      }).catch(requestError => {
        if (!controller.signal.aborted) setError(requestError.message)
      })
    }
    const stop = () => release()
    const visibility = () => { if (document.hidden) release() }
    window.addEventListener('pointerup', stop)
    window.addEventListener('pointercancel', stop)
    window.addEventListener('blur', stop)
    document.addEventListener('visibilitychange', visibility)
    return () => {
      release()
      mounted.current = false
      controller.abort()
      window.removeEventListener('pointerup', stop)
      window.removeEventListener('pointercancel', stop)
      window.removeEventListener('blur', stop)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [connected, request, release])

  const start = action => {
    if (!connected || !available || held.current) return
    const hold = { action }
    held.current = hold
    setActive(action)
    setError('')
    const renew = async () => {
      if (held.current !== hold) return
      try {
        await request(action, true)
        if (held.current === hold) timer.current = setTimeout(renew, 500)
      } catch (requestError) {
        if (held.current === hold) {
          release()
          if (mounted.current) setError(requestError.message)
        }
      }
    }
    renew()
  }

  return (
    <div className="va-camera-ptz" aria-label="摄像头云台控制">
      <strong>摄像头云台</strong>
      {[['left', '← 左转'], ['up', '↑ 上仰'], ['down', '↓ 下俯'], ['right', '右转 →']].map(([action, label]) => (
        <button type="button" className="va-inference-toggle" key={action}
          style={{ touchAction: 'none', userSelect: 'none' }} aria-pressed={active === action}
          disabled={!connected || !available || Boolean(active && active !== action)}
          onPointerDown={event => {
            if (event.button !== 0) return
            event.preventDefault()
            event.currentTarget.setPointerCapture(event.pointerId)
            start(action)
          }}
          onPointerUp={() => release()} onPointerCancel={() => release()}
          onLostPointerCapture={() => release()} onPointerLeave={() => release()}
          onPointerMove={event => {
            if (!held.current) return
            const rect = event.currentTarget.getBoundingClientRect()
            if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) release()
          }}
          onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); if (!event.repeat) start(action) } }}
          onKeyUp={event => { if (event.key === 'Enter') { event.preventDefault(); release() } }}
          onBlur={() => release()} onContextMenu={event => event.preventDefault()}>{label}</button>
      ))}
      <button type="button" className="va-inference-toggle" disabled={!connected || !available}
        onClick={() => release(true)}>停止转动</button>
      <small aria-live="polite">{error || (active ? '持续转动中，松开停止…' : '按住持续转动，松开停止；只控制摄像头。')}</small>
    </div>
  )
}
