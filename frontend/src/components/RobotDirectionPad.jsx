/* eslint-disable react/prop-types */
import { ROBOT_DIRECTIONS } from './robotDirectionPadConfig'
import '../styles/DeviceCockpit.css'

export default function RobotDirectionPad({
  activeDirection,
  movementDisabled,
  stopDisabled,
  onStart,
  onStop,
  onEmergencyStop,
  className = '',
}) {
  return (
    <div className={`cockpit-direction-grid ${className}`.trim()} role="group" aria-label="阿克曼三乘三方向盘">
      {ROBOT_DIRECTIONS.map(direction => direction.key === 'stop' ? (
        <button
          key={direction.key}
          type="button"
          className="stop"
          onPointerDown={event => {
            event.preventDefault()
            event.stopPropagation()
            onEmergencyStop()
          }}
          onClick={event => {
            event.preventDefault()
            onEmergencyStop()
          }}
          disabled={stopDisabled}
          title={direction.label}
        >
          <span>{direction.icon}</span><small>{direction.label}</small>
        </button>
      ) : (
        <button
          key={direction.key}
          type="button"
          className={activeDirection === direction.key ? 'active' : ''}
          onPointerDown={event => {
            event.preventDefault()
            onStart(direction.key)
          }}
          onPointerUp={onStop}
          onPointerCancel={onStop}
          onPointerLeave={onStop}
          onContextMenu={event => event.preventDefault()}
          disabled={movementDisabled}
          title={direction.label}
        >
          <span>{direction.icon}</span><small>{direction.label}</small>
        </button>
      ))}
    </div>
  )
}
