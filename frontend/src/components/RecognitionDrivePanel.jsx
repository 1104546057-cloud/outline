/* eslint-disable react/prop-types */
import { useCallback, useEffect, useRef, useState } from 'react'
import RobotDirectionPad from './RobotDirectionPad'
import { getRobotDirectionValues, MANUAL_SPEED_GEARS } from './robotDirectionPadConfig'
import { authFetch } from '../utils/authFetch'

const HOLD_INTERVAL_MS = 180
const HOLD_WATCHDOG_MS = 2500
const SPEED_GEARS = MANUAL_SPEED_GEARS

export function getRecognitionDirectionCommand(direction, config, gearId = 'low') {
  const gear = SPEED_GEARS.find(item => item.id === gearId) || SPEED_GEARS[0]
  const maxLinear = Number(config?.maxLinear ?? 0.4) * gear.ratio
  const maxAngular = Number(config?.maxAngular ?? 1.2) * gear.ratio
  return getRobotDirectionValues(direction, maxLinear, maxAngular)
}

function stopBody(robotId) {
  return JSON.stringify({ robotId: Number(robotId) })
}

function postStop(robotId, { keepalive = false, beacon = false } = {}) {
  if (!robotId) return Promise.resolve()
  const body = stopBody(robotId)
  if (beacon && typeof navigator !== 'undefined' && navigator.sendBeacon) {
    navigator.sendBeacon('/api/robot-control/stop', new Blob([body], { type: 'application/json' }))
    return Promise.resolve()
  }
  if (keepalive) {
    return fetch('/api/robot-control/stop', {
      method: 'POST',
      credentials: 'include',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body,
    }).catch(() => {})
  }
  return authFetch('/api/robot-control/stop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
  })
}

export default function RecognitionDrivePanel({ device }) {
  const deviceId = device?.id
  const deviceOnline = device?.status === 'online' || Boolean(device?.control_connected)
  const [controlConfig, setControlConfig] = useState({ maxLinear: 0.4, maxAngular: 1.2 })
  const [gearId, setGearId] = useState('low')
  const [connectionStatus, setConnectionStatus] = useState('未检测')
  const [activeDirection, setActiveDirection] = useState(null)
  const [controlMessage, setControlMessage] = useState('等待连接控制通道')
  const [controlError, setControlError] = useState('')
  const [currentCommand, setCurrentCommand] = useState({ linear: 0, angular: 0 })
  const sendIntervalRef = useRef(null)
  const holdStartedAtRef = useRef(0)
  const activeDirectionRef = useRef(null)
  const commandBusyRef = useRef(false)
  const connectionStatusRef = useRef(connectionStatus)
  const gearIdRef = useRef(gearId)
  const controlConfigRef = useRef(controlConfig)

  const speedRatio = SPEED_GEARS.find(gear => gear.id === gearId)?.ratio ?? 0.1
  const linearLimit = controlConfig.maxLinear * speedRatio
  const angularLimit = controlConfig.maxAngular * speedRatio
  const connected = connectionStatus === '已连接'
  const movementEnabled = Boolean(deviceId) && deviceOnline && connected

  useEffect(() => { connectionStatusRef.current = connectionStatus }, [connectionStatus])
  useEffect(() => { gearIdRef.current = gearId }, [gearId])
  useEffect(() => { controlConfigRef.current = controlConfig }, [controlConfig])

  const stopSending = useCallback(() => {
    if (sendIntervalRef.current) {
      clearInterval(sendIntervalRef.current)
      sendIntervalRef.current = null
    }
    holdStartedAtRef.current = 0
    activeDirectionRef.current = null
    setActiveDirection(null)
    setCurrentCommand({ linear: 0, angular: 0 })
  }, [])

  const sendStop = useCallback(async (silent = false) => {
    if (!deviceId) return
    try {
      const response = await postStop(deviceId)
      if (response && !response.ok) {
        const payload = await response.json().catch(() => ({}))
        throw new Error(payload.detail || '停车失败')
      }
      if (!silent) {
        setControlError('')
        setControlMessage('停车指令已发送')
      }
      setCurrentCommand({ linear: 0, angular: 0 })
    } catch (error) {
      if (!silent) setControlError(`停车失败：${error.message}`)
    }
  }, [deviceId])

  const halt = useCallback((message, { silent = false, error = false } = {}) => {
    stopSending()
    sendStop(silent)
    if (error) setControlError(message)
    else {
      setControlError('')
      if (message) setControlMessage(message)
    }
  }, [sendStop, stopSending])

  const testConnection = useCallback(async () => {
    if (!deviceId) {
      setConnectionStatus('未检测')
      setControlMessage('未选择设备')
      return
    }
    if (!deviceOnline) {
      setConnectionStatus('不可达')
      setControlError('设备离线，运动控制已禁用')
      setControlMessage('设备离线')
      return
    }
    setConnectionStatus('连接中')
    setControlError('')
    setControlMessage('正在检测控制通道')
    try {
      const response = await authFetch(`/api/robot-control/status?robotId=${deviceId}`)
      const data = await response.json().catch(() => ({}))
      if (response.ok && data.ok) {
        setConnectionStatus('已连接')
        setControlMessage('控制通道已连接')
        setControlError('')
      } else {
        setConnectionStatus('不可达')
        setControlError(data.detail || '控制通道不可达')
        setControlMessage('控制通道断开')
      }
    } catch (error) {
      setConnectionStatus('不可达')
      setControlError(`连接检测失败：${error.message}`)
      setControlMessage('控制请求失败')
    }
  }, [deviceId, deviceOnline])

  const sendCmdVel = useCallback(async (linear, angular) => {
    if (!deviceId || commandBusyRef.current) return
    if (connectionStatusRef.current !== '已连接') return
    commandBusyRef.current = true
    try {
      const response = await authFetch('/api/robot-control/cmd_vel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ robotId: Number(deviceId), linear, angular }),
      })
      const payload = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(payload.detail || '控制失败')
      }
      setCurrentCommand({
        linear: Number(payload.linear ?? linear),
        angular: Number(payload.angular ?? angular),
      })
      setControlError('')
      setControlMessage(`组合指令 v=${Number(payload.linear ?? linear).toFixed(2)} m/s · w=${Number(payload.angular ?? angular).toFixed(2)} rad/s`)
    } catch (error) {
      stopSending()
      setConnectionStatus('不可达')
      setControlError(`控制请求失败：${error.message}`)
      setControlMessage('控制请求失败')
    } finally {
      commandBusyRef.current = false
    }
  }, [deviceId, stopSending])

  const startDirection = useCallback(direction => {
    if (!movementEnabled || direction === 'stop' || activeDirectionRef.current === direction) return
    stopSending()
    activeDirectionRef.current = direction
    setActiveDirection(direction)
    holdStartedAtRef.current = Date.now()
    const values = getRecognitionDirectionCommand(direction, controlConfigRef.current, gearIdRef.current)
    sendCmdVel(values.linear, values.angular)
    sendIntervalRef.current = setInterval(() => {
      if (Date.now() - holdStartedAtRef.current > HOLD_WATCHDOG_MS) {
        halt('控制超时，已自动停车', { error: true })
        return
      }
      const nextValues = getRecognitionDirectionCommand(direction, controlConfigRef.current, gearIdRef.current)
      sendCmdVel(nextValues.linear, nextValues.angular)
    }, HOLD_INTERVAL_MS)
  }, [halt, movementEnabled, sendCmdVel, stopSending])

  const stopDirection = useCallback(() => {
    if (!activeDirectionRef.current) return
    halt('已归零停车')
  }, [halt])

  const handleStop = useCallback(() => {
    halt('停车指令已发送')
  }, [halt])

  const handleEmergencyStop = useCallback(() => {
    halt('急停已发送')
  }, [halt])

  useEffect(() => {
    authFetch('/api/robot-control/config')
      .then(response => (response.ok ? response.json() : null))
      .then(config => { if (config) setControlConfig(config) })
      .catch(() => {})
  }, [])

  useEffect(() => {
    testConnection()
  }, [testConnection])

  useEffect(() => {
    const robotId = deviceId
    const onPageHide = () => {
      stopSending()
      postStop(robotId, { beacon: true })
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') onPageHide()
    }
    window.addEventListener('beforeunload', onPageHide)
    window.addEventListener('pagehide', onPageHide)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.removeEventListener('beforeunload', onPageHide)
      window.removeEventListener('pagehide', onPageHide)
      document.removeEventListener('visibilitychange', onVisibility)
      stopSending()
      postStop(robotId, { keepalive: true, beacon: true })
    }
  }, [deviceId, stopSending])

  useEffect(() => {
    if (deviceOnline && connectionStatus === '已连接') return
    if (activeDirectionRef.current) halt('设备离线或控制断开，已停车', { error: true })
  }, [connectionStatus, deviceOnline, halt])

  const connectionTone = connected ? 'success' : connectionStatus === '连接中' ? 'warning' : 'danger'

  return (
    <section className="va-drive-panel" aria-label="车辆控制面板">
      <div className="va-panel-head va-panel-head-sub">
        <div>
          <span>VEHICLE CONTROL</span>
          <h2>车辆控制</h2>
        </div>
        <span className={`va-pill ${connectionTone}`}>{connectionStatus}</span>
      </div>
      <dl className="va-drive-meta">
        <div><dt>当前设备</dt><dd>{device?.name || '未选择设备'}</dd></div>
        <div><dt>控制连接</dt><dd>{connectionStatus}</dd></div>
        <div><dt>当前速度</dt><dd>{currentCommand.linear.toFixed(2)} / {linearLimit.toFixed(2)} m/s</dd></div>
        <div><dt>当前转向</dt><dd>w {currentCommand.angular.toFixed(2)} / {angularLimit.toFixed(2)} rad/s</dd></div>
      </dl>
      <p className="va-drive-ackermann">阿克曼组合控制，不支持横向移动</p>
      <div className="va-drive-grid-label">九宫格组合驾驶</div>
      <RobotDirectionPad
        className="va-drive-pad"
        activeDirection={activeDirection}
        movementDisabled={!movementEnabled}
        stopDisabled={!deviceId}
        onStart={startDirection}
        onStop={stopDirection}
        onEmergencyStop={handleStop}
      />
      <div className="va-drive-gears" role="group" aria-label="速度档位">
        {SPEED_GEARS.map(gear => (
          <button
            key={gear.id}
            type="button"
            className={gear.id === gearId ? 'active' : ''}
            onClick={() => {
              if (activeDirectionRef.current) halt('切换速度档位，已先安全停车')
              setGearId(gear.id)
            }}
            disabled={!movementEnabled}
          >
            {gear.label}
            <small>{Math.round(gear.ratio * 100)}%</small>
          </button>
        ))}
      </div>
      <button
        type="button"
        className="va-drive-estop"
        onClick={handleEmergencyStop}
        disabled={!deviceId}
      >
        急停
      </button>
      <p className={`va-drive-status ${controlError ? 'error' : ''}`}>
        {controlError || controlMessage}
      </p>
    </section>
  )
}

export { SPEED_GEARS, HOLD_INTERVAL_MS, HOLD_WATCHDOG_MS }
