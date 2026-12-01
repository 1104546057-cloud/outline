/* eslint-disable react/prop-types */
import { useEffect, useRef, useState } from 'react'
import { authFetch } from '../utils/authFetch'
import '../styles/DeviceCockpit.css'

const JPEG_START = [0xff, 0xd8]
const JPEG_END = [0xff, 0xd9]

function findMarker(bytes, marker, from = 0) {
  for (let index = from; index < bytes.length - 1; index += 1) {
    if (bytes[index] === marker[0] && bytes[index + 1] === marker[1]) return index
  }
  return -1
}

function appendBytes(left, right) {
  const combined = new Uint8Array(left.length + right.length)
  combined.set(left)
  combined.set(right, left.length)
  return combined
}

export function CockpitPanel({ title, code, meta, className = '', children }) {
  return (
    <section className={`cockpit-panel ${className}`}>
      <span className="cockpit-corner left" /><span className="cockpit-corner right" />
      <header className="cockpit-panel-head">
        <div><i /><strong>{title}</strong><small>{code}</small></div>
        {meta && <span>{meta}</span>}
      </header>
      <div className="cockpit-panel-body">{children}</div>
    </section>
  )
}

function LegacyCameraFeed({ device, label, view = null, unavailableText = '', simulated = false, large = false, refreshKey = 0, onStatusChange, lowLatency = false }) {
  const [status, setStatus] = useState('loading')
  const imageRef = useRef(null)
  const streamEnabled = Boolean(view)

  useEffect(() => {
    setStatus(streamEnabled && device?.status === 'online' ? 'loading' : 'offline')
  }, [device?.id, device?.status, refreshKey, streamEnabled])

  useEffect(() => {
    onStatusChange?.(status)
  }, [onStatusChange, status])

  const streamUrl = device && streamEnabled ? `/api/devices/${device.id}/camera/stream?view=${view}&retry=${refreshKey}` : ''

  useEffect(() => {
    if (!lowLatency || !streamUrl || device?.status !== 'online') return undefined

    const controller = new AbortController()
    const image = imageRef.current
    let buffer = new Uint8Array(0)
    let currentObjectUrl = ''
    let decodingObjectUrl = ''
    let pendingFrame = null
    let receivedFrame = false

    const renderPendingFrame = () => {
      if (!image || decodingObjectUrl || !pendingFrame) return
      const frame = pendingFrame
      pendingFrame = null
      decodingObjectUrl = URL.createObjectURL(new Blob([frame], { type: 'image/jpeg' }))
      image.onload = () => {
        const previousObjectUrl = currentObjectUrl
        currentObjectUrl = decodingObjectUrl
        decodingObjectUrl = ''
        if (previousObjectUrl) URL.revokeObjectURL(previousObjectUrl)
        if (!receivedFrame) {
          receivedFrame = true
          setStatus('streaming')
        }
        renderPendingFrame()
      }
      image.onerror = () => {
        URL.revokeObjectURL(decodingObjectUrl)
        decodingObjectUrl = ''
        renderPendingFrame()
      }
      image.src = decodingObjectUrl
    }

    const renderLatestFrame = frame => {
      pendingFrame = frame
      renderPendingFrame()
    }

    const consumeStream = async () => {
      try {
        const response = await authFetch(streamUrl, {
          cache: 'no-store',
          signal: controller.signal,
        })
        if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)
        const reader = response.body.getReader()

        while (!controller.signal.aborted) {
          const { value, done } = await reader.read()
          if (done) throw new Error('视频流已断开')
          buffer = appendBytes(buffer, value)

          let latestFrame = null
          let consumed = 0
          let searchFrom = 0
          while (true) {
            const start = findMarker(buffer, JPEG_START, searchFrom)
            if (start < 0) break
            const end = findMarker(buffer, JPEG_END, start + 2)
            if (end < 0) {
              if (start > 0) buffer = buffer.slice(start)
              consumed = 0
              break
            }
            consumed = end + 2
            latestFrame = buffer.slice(start, consumed)
            searchFrom = consumed
          }

          if (consumed > 0) buffer = buffer.slice(consumed)
          else if (!latestFrame && buffer.length > 5 * 1024 * 1024) buffer = buffer.slice(-1)
          if (latestFrame) renderLatestFrame(latestFrame)
        }
      } catch {
        if (!controller.signal.aborted) setStatus('error')
      }
    }

    consumeStream()
    return () => {
      controller.abort()
      if (image) {
        image.onload = null
        image.onerror = null
      }
      if (currentObjectUrl) URL.revokeObjectURL(currentObjectUrl)
      if (decodingObjectUrl) URL.revokeObjectURL(decodingObjectUrl)
    }
  }, [device?.status, lowLatency, streamUrl])

  return (
    <div className={`cockpit-camera ${large ? 'large' : ''} ${simulated ? 'simulated' : ''}`}>
      {streamEnabled && device?.status === 'online' && status !== 'error' ? (
        <img
          ref={imageRef}
          key={streamUrl}
          src={lowLatency ? undefined : streamUrl}
          alt={`${device.name}${label}`}
          onLoad={lowLatency ? undefined : () => setStatus('streaming')}
          onError={lowLatency ? undefined : () => setStatus('error')}
        />
      ) : (
        <div className="cockpit-camera-empty">
          <span className="cockpit-reticle" />
          <strong>{!streamEnabled ? unavailableText || '视频源待接入' : status === 'error' ? '视频流连接失败' : '设备当前离线'}</strong>
        </div>
      )}
      <div className="cockpit-camera-scan" />
      <div className="cockpit-camera-label">
        <span>{label}</span>
        <b className={status}>{!streamEnabled ? 'PENDING' : status === 'streaming' ? 'LIVE' : status === 'loading' ? 'CONNECTING' : status === 'error' ? 'ERROR' : 'OFFLINE'}</b>
      </div>
    </div>
  )
}

function WebRTCDepthFeed({ device, label, refreshKey = 0, onStatusChange, ...props }) {
  const [status, setStatus] = useState('loading')
  const [fallback, setFallback] = useState(false)
  const videoRef = useRef(null)
  const connectedRef = useRef(false)

  useEffect(() => {
    if (!device || device.status !== 'online' || !window.RTCPeerConnection) {
      setFallback(true)
      return undefined
    }
    const peer = new RTCPeerConnection({
      iceServers: [{ urls: 'stun:stun.l.google.com:19302' }],
    })
    let cancelled = false
    const fail = () => {
      if (!cancelled) { setStatus('error'); setFallback(true) }
    }
    const waitForIce = () => new Promise(resolve => {
      if (peer.iceGatheringState === 'complete') { resolve(); return }
      const done = () => {
        if (peer.iceGatheringState === 'complete') {
          peer.removeEventListener('icegatheringstatechange', done)
          resolve()
        }
      }
      peer.addEventListener('icegatheringstatechange', done)
      window.setTimeout(resolve, 7000)
    })
    peer.ontrack = event => {
      const video = videoRef.current
      if (!video) return
      video.srcObject = event.streams[0]
      video.play().catch(() => {})
      connectedRef.current = true
      setStatus('streaming')
    }
    peer.onconnectionstatechange = () => {
      if (peer.connectionState === 'failed') fail()
      if (peer.connectionState === 'connected') { connectedRef.current = true; setStatus('streaming') }
    }
    ;(async () => {
      try {
        const started = await authFetch(`/api/devices/${device.id}/camera/webrtc/start`, { method: 'POST' })
        const offer = await started.json()
        if (!started.ok || !offer.sdp) throw new Error(offer.detail || 'WebRTC 信令失败')
        await peer.setRemoteDescription({ type: 'offer', sdp: offer.sdp })
        const answer = await peer.createAnswer()
        await peer.setLocalDescription(answer)
        await waitForIce()
        const accepted = await authFetch(`/api/devices/${device.id}/camera/webrtc/answer`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'answer', sdp: peer.localDescription.sdp }),
        })
        if (!accepted.ok) {
          const body = await accepted.json().catch(() => ({}))
          throw new Error(body.detail || 'WebRTC 应答失败')
        }
      } catch { fail() }
    })()
    const fallbackTimer = window.setTimeout(() => {
      if (!cancelled && !connectedRef.current) fail()
    }, 20000)
    return () => {
      cancelled = true
      window.clearTimeout(fallbackTimer)
      peer.close()
      authFetch(`/api/devices/${device.id}/camera/webrtc/stop`, {
        method: 'POST', keepalive: true,
      }).catch(() => {})
    }
  }, [device?.id, device?.status, refreshKey])

  useEffect(() => { onStatusChange?.(status) }, [onStatusChange, status])
  if (fallback) return <LegacyCameraFeed device={device} label={label} refreshKey={refreshKey} onStatusChange={onStatusChange} {...props} lowLatency />
  return (
    <div className={`cockpit-camera ${props.large ? 'large' : ''}`}>
      {device?.status === 'online' ? <video ref={videoRef} autoPlay muted playsInline /> : <div className="cockpit-camera-empty"><strong>设备当前离线</strong></div>}
      <div className="cockpit-camera-scan" />
      <div className="cockpit-camera-label"><span>{label}</span><b className={status}>{status === 'streaming' ? 'WEBRTC' : 'CONNECTING'}</b></div>
    </div>
  )
}

export function CameraFeed(props) {
  if (props.lowLatency && props.view === 'depth' && !props.simulated) return <WebRTCDepthFeed {...props} />
  return <LegacyCameraFeed {...props} />
}
