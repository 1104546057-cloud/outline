"""Hot-plug joystick input and speed state machine; no ROS or serial writes.

The owning control process supplies the single motor-output callback. Linux
joystick events are read with the standard library; unchanged sticks do not
need to produce events to keep the reader heartbeat alive.
"""
import argparse
from configparser import ConfigParser
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import select
import struct
import threading
import time


EVENT = struct.Struct('<IhBB')
LOG = logging.getLogger('joystick')


@dataclass(frozen=True)
class JoystickSettings:
    device: str
    enabled: bool = True
    forward_axis: int = 1
    steering_axis: int = 3
    forward_sign: int = -1
    steering_sign: int = 1
    boost_button: int = 3
    stop_button: int = 0
    deadzone: float = 0.12
    base_speed: float = 0.5
    boost_speed: float = 2.0
    reverse_speed: float = 0.5
    angular_speed: float = 1.0
    boost_acceleration: float = 0.375
    boost_recovery: float = 0.75
    angular_acceleration: float = 1.2
    rate_hz: float = 50.0
    heartbeat_timeout: float = 0.3
    neutral_hold: float = 0.4
    reconnect_interval: float = 1.0

    @classmethod
    def from_file(cls, path):
        parser = ConfigParser(interpolation=None)
        with Path(path).open(encoding='utf-8') as handle:
            parser.read_file(handle)
        config = parser['joystick']
        values = {'device': config['device'].strip(),
                  'enabled': config.getboolean('enabled', fallback=True)}
        for name in ('forward_axis', 'steering_axis', 'forward_sign', 'steering_sign',
                     'boost_button', 'stop_button'):
            values[name] = config.getint(name, fallback=cls.__dataclass_fields__[name].default)
        for name in ('deadzone', 'base_speed', 'boost_speed', 'reverse_speed', 'angular_speed',
                     'boost_acceleration', 'boost_recovery', 'angular_acceleration', 'rate_hz',
                     'heartbeat_timeout', 'neutral_hold', 'reconnect_interval'):
            values[name] = config.getfloat(name, fallback=cls.__dataclass_fields__[name].default)
        settings = cls(**values)
        settings.validate()
        return settings

    def validate(self):
        if (not self.device.startswith('/dev/input/by-id/') or not self.device.endswith('-joystick')
                or self.device.endswith('-event-joystick')):
            raise ValueError('Joystick device must use its /dev/input/by-id/...-joystick identity')
        if self.forward_sign not in (-1, 1) or self.steering_sign not in (-1, 1):
            raise ValueError('Joystick axis signs must be -1 or 1')
        indices = (self.forward_axis, self.steering_axis, self.boost_button, self.stop_button)
        if any(index < 0 or index > 255 for index in indices):
            raise ValueError('Joystick axis/button index is out of range')
        if self.forward_axis == self.steering_axis or self.boost_button == self.stop_button:
            raise ValueError('Joystick controls must use distinct axes and buttons')
        numbers = [value for value in vars(self).values() if type(value) is float]
        if not all(math.isfinite(value) for value in numbers):
            raise ValueError('Joystick numeric settings must be finite')
        if not (0 <= self.deadzone < 0.5 and 0 < self.base_speed <= self.boost_speed <= 3.0
                and 0 < self.reverse_speed <= self.base_speed and 0 < self.angular_speed <= 2.0):
            raise ValueError('Invalid joystick deadzone or speed limits')
        if not (10 <= self.rate_hz <= 100 and 2 / self.rate_hz <= self.heartbeat_timeout <= 1
                and 0.1 <= self.neutral_hold <= 2 and 0.1 <= self.reconnect_interval <= 10):
            raise ValueError('Invalid joystick timing settings')
        if min(self.boost_acceleration, self.boost_recovery, self.angular_acceleration) <= 0:
            raise ValueError('Joystick ramp rates must be positive')


class JoystickState:
    """Deterministic state machine; callers hold the service's shared motion lock."""
    def __init__(self, settings):
        self.settings = settings
        self.connected = False
        self.axes = {}
        self.buttons = {}
        self.armed = False
        self.owned = False
        self.estop = False
        self._estop_edge = False
        self._neutral_since = None
        self._last_tick = None
        self.speed_limit = settings.base_speed
        self.linear = self.angular = 0.0
        self._steering_output = 0.0

    def connect(self):
        self.connected = True
        self.axes.clear()
        self.buttons.clear()
        self.armed = self.owned = self.estop = self._estop_edge = False
        self._neutral_since = self._last_tick = None
        self.speed_limit = self.settings.base_speed
        self.linear = self.angular = 0.0
        self._steering_output = 0.0

    def disconnect(self):
        had_control = self.owned or self.estop
        self.connect()
        self.connected = False
        return had_control

    def inhibit(self):
        self.armed = False
        self._neutral_since = None
        self.speed_limit = self.settings.base_speed
        self.linear = self.angular = 0.0
        self._steering_output = 0.0

    def event(self, value, event_type, number):
        kind = event_type & 0x7f
        if kind == 1:
            self.buttons[number] = bool(value)
            if number == self.settings.stop_button and value:
                self.estop = self._estop_edge = True
                self.inhibit()
        elif kind == 2:
            self.axes[number] = max(-1.0, min(1.0, value / 32767.0))

    def axis(self, index, sign):
        value = self.axes.get(index, 0.0) * sign
        deadzone = self.settings.deadzone
        if abs(value) <= deadzone:
            return 0.0
        return math.copysign((abs(value) - deadzone) / (1 - deadzone), value)

    def ready(self):
        s = self.settings
        return (s.forward_axis in self.axes and s.steering_axis in self.axes
                and s.stop_button in self.buttons and s.boost_button in self.buttons)

    def blocked(self):
        return self.owned or self.estop

    def tick(self, now):
        s = self.settings
        dt = 0.0 if self._last_tick is None else max(0.0, min(now - self._last_tick, 0.1))
        self._last_tick = now
        previous_owner = self.owned
        forward = self.axis(s.forward_axis, s.forward_sign)
        steering = self.axis(s.steering_axis, s.steering_sign)
        boost = self.buttons.get(s.boost_button, False)
        stop = self.buttons.get(s.stop_button, False)
        neutral = self.ready() and not (forward or steering or boost or stop)
        if not self.armed:
            if neutral:
                if self._neutral_since is None:
                    self._neutral_since = now
                if now - self._neutral_since >= s.neutral_hold:
                    self.armed = True
                    self.estop = False
            else:
                self._neutral_since = None
        if self.estop:
            self.owned = True
            self.linear = self.angular = 0.0
            self.speed_limit = s.base_speed
            self._steering_output = 0.0
        elif not self.armed or not self.connected:
            self.owned = previous_owner
            self.linear = self.angular = 0.0
            self.speed_limit = s.base_speed
            self._steering_output = 0.0
        else:
            self.owned = bool(forward or steering)
            if forward <= 0:
                self.speed_limit = s.base_speed
            elif boost:
                self.speed_limit = min(s.boost_speed, self.speed_limit + s.boost_acceleration * dt)
            else:
                self.speed_limit = max(s.base_speed, self.speed_limit - s.boost_recovery * dt)
            # Left stick chooses direction only after the deadzone. Y controls
            # forward speed independently of how far the left stick is pushed.
            self.linear = (self.speed_limit if forward > 0 else
                           -s.reverse_speed if forward < 0 else 0.0)
            target = steering * s.angular_speed
            delta = s.angular_acceleration * dt
            # Smooth steering before converting it to the chassis yaw command.
            # Reversing then changes yaw sign immediately, preserving wheel
            # direction instead of briefly slewing through the opposite turn.
            self._steering_output = (
                max(self._steering_output - delta, min(self._steering_output + delta, target))
                if steering else 0.0)
            direction = -1.0 if forward < 0 else 1.0
            self.angular = direction * self._steering_output
        takeover = (self.owned and not previous_owner) or self._estop_edge
        self._estop_edge = False
        return {'linear': self.linear, 'angular': self.angular,
                'publish': self.owned or previous_owner, 'takeover': takeover,
                'released': previous_owner and not self.owned, 'estop': self.estop}

    def status(self):
        return {'connected': self.connected, 'armed': self.armed, 'ownsControl': self.owned,
                'emergencyStop': self.estop, 'speedLimit': self.speed_limit,
                'linear': self.linear, 'angular': self.angular,
                'axes': dict(self.axes), 'buttons': dict(self.buttons)}


class JoystickService:
    def __init__(self, settings, output, status=None, lock=None, clock=time.monotonic):
        self.settings = settings
        self.output = output
        self.status_callback = status or (lambda value: None)
        self.lock = lock if lock is not None else threading.RLock()
        self.clock = clock
        self.state = JoystickState(settings)
        self.last_poll = None
        self.error = ''
        self._stop = threading.Event()
        self._reset = threading.Event()
        self._thread = None

    def start(self):
        if self.settings.enabled:
            self._thread = threading.Thread(target=self._run, name='joystick-input', daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def snapshot(self):
        with self.lock:
            value = self.state.status()
            value.update(device=self.settings.device, enabled=self.settings.enabled, error=self.error,
                         heartbeatAge=None if self.last_poll is None else max(0, self.clock()-self.last_poll))
            return value

    def blocked(self):
        with self.lock:
            return self.state.blocked()

    def inhibit(self):
        with self.lock:
            self.state.inhibit()

    def _disconnect(self, message):
        with self.lock:
            stop = self.state.disconnect()
            self.error = message
            if stop:
                self.output({'linear': 0.0, 'angular': 0.0, 'publish': True,
                             'takeover': False, 'released': True, 'estop': False})

    def check_watchdog(self):
        with self.lock:
            if self.state.connected and self.last_poll is not None:
                if self.clock() - self.last_poll > self.settings.heartbeat_timeout:
                    self._disconnect('Joystick reader heartbeat timed out')
                    self._reset.set()

    def _run(self):
        fd = None
        next_connect = next_status = 0.0
        previous_error = None
        try:
            while not self._stop.is_set():
                now = self.clock()
                if self._reset.is_set():
                    if fd is not None:
                        os.close(fd)
                        fd = None
                    self._reset.clear()
                if fd is None and now >= next_connect:
                    next_connect = now + self.settings.reconnect_interval
                    try:
                        fd = os.open(self.settings.device, os.O_RDONLY | os.O_NONBLOCK)
                        with self.lock:
                            self.state.connect()
                            self.last_poll = now
                            self.error = ''
                        LOG.info('Joystick connected; waiting for neutral: %s', self.settings.device)
                    except OSError as exc:
                        self.error = 'Joystick unavailable: ' + str(exc)
                if fd is not None:
                    try:
                        ready, _, _ = select.select([fd], [], [], 0)
                        if ready:
                            data = os.read(fd, EVENT.size * 256)
                            if not data or len(data) % EVENT.size:
                                raise OSError('Joystick disconnected or incomplete event')
                            with self.lock:
                                for offset in range(0, len(data), EVENT.size):
                                    _, value, kind, number = EVENT.unpack_from(data, offset)
                                    self.state.event(value, kind, number)
                        with self.lock:
                            self.last_poll = self.clock()
                            result = self.state.tick(self.last_poll)
                            if result['publish']:
                                self.output(result)
                    except Exception as exc:
                        self._disconnect('Joystick input failed: ' + str(exc))
                        os.close(fd)
                        fd = None
                        next_connect = self.clock() + self.settings.reconnect_interval
                if self.error != previous_error:
                    if self.error:
                        LOG.warning('%s', self.error)
                    previous_error = self.error
                if now >= next_status:
                    try:
                        self.status_callback(self.snapshot())
                    except Exception:
                        LOG.exception('Cannot publish joystick diagnostics')
                    next_status = now + 0.5
                self._stop.wait(1.0 / self.settings.rate_hz)
        finally:
            if fd is not None:
                os.close(fd)
            self._disconnect('Joystick reader stopped')


def main():
    parser = argparse.ArgumentParser(description='Read joystick state without ROS or motor output')
    parser.add_argument('--config', type=Path, default=Path(__file__).with_name('joystick.conf'))
    parser.add_argument('--duration', type=float, default=60)
    args = parser.parse_args()
    service = JoystickService(JoystickSettings.from_file(args.config),
                              output=lambda value: None,
                              status=lambda value: print(json.dumps(value), flush=True))
    service.start()
    try:
        time.sleep(max(0, args.duration))
    finally:
        service.close()


if __name__ == '__main__':
    main()
