import ast
from dataclasses import replace
import logging
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

ROS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROS))
from joystick_control import JoystickSettings, JoystickState, JoystickService
from rtk_velocity_guard import RtkVelocityGuard


class JoystickStateTests(unittest.TestCase):
    def setUp(self):
        self.settings = JoystickSettings('/dev/input/by-id/test-pad-joystick')
        self.state = JoystickState(self.settings)
        self.now = 0.0
        self.connect_neutral()

    def connect_neutral(self):
        self.state.connect()
        for number in (1, 3):
            self.state.event(0, 0x82, number)
        for number in (0, 3):
            self.state.event(0, 0x81, number)
        self.advance(0.5)

    def advance(self, duration):
        result = None
        for _ in range(round(duration / 0.02)):
            self.now += 0.02
            result = self.state.tick(self.now)
        return result

    def forward(self):
        self.state.event(-32767, 2, 1)

    def boost(self):
        self.state.event(1, 1, 3)

    def test_base_speed_does_not_depend_on_stick_distance(self):
        for raw in (-5000, -16384, -32767):
            self.state.event(raw, 2, 1)
            self.assertEqual(self.advance(0.02)['linear'], 0.5)
        for raw in (5000, 16384, 32767):
            self.state.event(raw, 2, 1)
            self.assertEqual(self.advance(0.02)['linear'], -0.5)

    def test_boost_takes_four_seconds_and_is_capped(self):
        self.forward()
        self.boost()
        self.advance(2)
        self.assertAlmostEqual(self.state.speed_limit, 1.25)
        self.advance(2)
        self.assertAlmostEqual(self.state.linear, 2.0)
        self.advance(5)
        self.assertAlmostEqual(self.state.linear, 2.0)

    def test_release_y_recovers_over_two_seconds(self):
        self.forward()
        self.boost()
        self.advance(4)
        self.state.event(0, 1, 3)
        self.advance(1)
        self.assertAlmostEqual(self.state.linear, 1.25)
        self.advance(1)
        self.assertAlmostEqual(self.state.linear, 0.5)

    def test_y_at_standstill_does_not_accumulate_boost(self):
        self.boost()
        self.advance(10)
        self.assertFalse(self.state.owned)
        self.assertEqual(self.state.speed_limit, 0.5)
        self.forward()
        self.assertLess(self.advance(0.02)['linear'], 0.51)

    def test_center_clears_boost_and_stops_immediately(self):
        self.forward()
        self.boost()
        self.advance(4)
        self.state.event(0, 2, 1)
        result = self.advance(0.02)
        self.assertEqual(result['linear'], 0)
        self.assertTrue(result['released'])
        self.assertEqual(self.state.speed_limit, 0.5)
        self.forward()
        self.assertLess(self.advance(0.02)['linear'], 0.51)

    def test_reverse_never_boosts_and_clears_forward_boost(self):
        self.forward()
        self.boost()
        self.advance(4)
        self.state.event(32767, 2, 1)
        self.advance(4)
        self.assertEqual(self.state.linear, -0.5)
        self.assertEqual(self.state.speed_limit, 0.5)

    def test_steering_uses_right_stick_and_not_left_horizontal(self):
        self.state.event(32767, 2, 0)
        self.assertFalse(self.advance(0.1)['publish'])
        self.state.event(-32767, 2, 3)
        self.advance(1)
        self.assertAlmostEqual(self.state.angular, -1)
        self.boost()
        self.advance(5)
        self.assertAlmostEqual(self.state.angular, -1)
        self.assertEqual(self.state.speed_limit, 0.5)

    def test_left_and_right_wheel_direction_is_preserved_when_reversing(self):
        for steering_raw, forward_yaw_sign in ((-32767, -1), (32767, 1)):
            self.state.event(steering_raw, 2, 3)
            self.forward()
            self.advance(2)
            forward_yaw = self.state.angular
            self.assertAlmostEqual(forward_yaw, forward_yaw_sign)
            self.state.event(32767, 2, 1)
            self.advance(0.02)
            # Conversion flips immediately; wheel-space steering does not slew
            # through the opposite direction during forward/reverse changes.
            self.assertAlmostEqual(self.state.angular, -forward_yaw)
            self.assertEqual(self.state.linear, -0.5)

    def test_partial_and_full_forward_stick_have_identical_y_acceleration(self):
        results = []
        for raw in (-5000, -16384, -32767):
            self.connect_neutral()
            self.state.event(raw, 2, 1)
            self.boost()
            self.advance(2)
            halfway = self.state.linear
            self.advance(2)
            results.append((halfway, self.state.linear))
        for halfway, maximum in results:
            self.assertAlmostEqual(halfway, 1.25)
            self.assertAlmostEqual(maximum, 2.0)

    def test_a_stops_both_axes_and_requires_neutral_to_rearm(self):
        self.forward()
        self.boost()
        self.state.event(-32767, 2, 3)
        self.advance(4)
        self.state.event(1, 1, 0)
        result = self.advance(0.02)
        self.assertEqual((result['linear'], result['angular']), (0, 0))
        self.assertTrue(result['estop'])
        self.state.event(0, 1, 0)
        self.advance(1)
        self.assertEqual(self.state.linear, 0)
        self.assertTrue(self.state.blocked())
        self.state.event(0, 2, 1)
        self.state.event(0, 2, 3)
        self.advance(1)
        self.assertFalse(self.state.armed)  # Y still held.
        self.state.event(0, 1, 3)
        self.advance(0.5)
        self.assertTrue(self.state.armed)
        self.assertFalse(self.state.blocked())

    def test_short_a_tap_cannot_be_lost_in_one_input_batch(self):
        self.forward()
        self.advance(0.02)
        self.state.event(1, 1, 0)
        self.state.event(0, 1, 0)
        self.assertEqual(self.advance(0.02)['linear'], 0)
        self.assertTrue(self.state.estop)

    def test_initial_or_reconnected_deflected_stick_never_starts(self):
        self.assertFalse(self.state.disconnect())
        self.state.connect()
        self.forward()
        self.state.event(0, 0x82, 3)
        for number in (0, 3):
            self.state.event(0, 0x81, number)
        self.advance(5)
        self.assertFalse(self.state.armed)
        self.assertFalse(self.state.owned)
        self.state.event(0, 2, 1)
        self.advance(0.5)
        self.assertTrue(self.state.armed)

    def test_missing_initial_axis_or_button_prevents_arming(self):
        self.state.connect()
        self.state.event(0, 0x82, 1)
        self.advance(5)
        self.assertFalse(self.state.armed)

    def test_deadzone_does_not_take_control(self):
        self.state.event(-1000, 2, 1)
        self.state.event(1000, 2, 3)
        self.assertFalse(self.advance(1)['publish'])

    def test_external_stop_prevents_immediate_restart(self):
        self.forward()
        self.advance(1)
        self.state.inhibit()
        self.assertEqual(self.advance(1)['linear'], 0)
        self.state.event(0, 2, 1)
        self.advance(0.5)
        self.forward()
        self.assertEqual(self.advance(0.02)['linear'], 0.5)


class JoystickServiceTests(unittest.TestCase):
    def service(self):
        self.now = 1.0
        self.output = mock.Mock()
        return JoystickService(JoystickSettings('/dev/input/by-id/test-pad-joystick'),
                               self.output, clock=lambda: self.now)

    def test_reader_stall_stops_owned_motion(self):
        service = self.service()
        service.state.connect()
        service.state.owned = True
        service.last_poll = 1
        self.now = 1.31
        service.check_watchdog()
        self.assertFalse(service.state.connected)
        self.assertEqual(self.output.call_args.args[0]['linear'], 0)
        self.assertEqual(self.output.call_args.args[0]['angular'], 0)

    def test_unchanged_stick_is_not_an_input_timeout(self):
        service = self.service()
        service.state.connect()
        service.state.owned = True
        for _ in range(100):
            self.now += 0.02
            service.last_poll = self.now
            service.check_watchdog()
        self.assertTrue(service.state.connected)
        self.output.assert_not_called()

    def test_unplug_unused_pad_does_not_interrupt_web(self):
        service = self.service()
        service.state.connect()
        service._disconnect('unplugged')
        self.output.assert_not_called()

    def test_unplug_active_pad_stops_once_and_clears_boost(self):
        service = self.service()
        service.state.connect()
        service.state.owned = True
        service.state.speed_limit = 2
        service._disconnect('unplugged')
        service._disconnect('still absent')
        self.assertEqual(self.output.call_count, 1)
        self.assertEqual(service.state.speed_limit, 0.5)
        self.assertFalse(service.state.armed)

    def test_configuration_rejects_slot_path_and_invalid_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'joystick.conf'
            path.write_text('[joystick]\ndevice=/dev/input/js0\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                JoystickSettings.from_file(path)
        for fields in ({'boost_speed': float('nan')}, {'boost_speed': 4.0}, {'heartbeat_timeout': 0.001}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                replace(JoystickSettings('/dev/input/by-id/test-pad-joystick'), **fields).validate()


def isolated_function(name, namespace):
    tree = ast.parse((ROS / 'robot_control_server.py').read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<main integration>', 'exec'), namespace)
    return namespace[name]


class MainJoystickIntegrationTests(unittest.TestCase):
    def test_web_motion_is_rejected_while_joystick_owns_control(self):
        execute = mock.Mock(return_value={'ok': True})
        namespace = {'motion_lock': threading.RLock(), 'remote_motion_blocked': lambda: True,
                     '_execute_command': execute, 'navigation_allowed': False, 'joystick_service': mock.Mock()}
        function = isolated_function('execute_command', namespace)
        for kind in ('cmd_vel', 'nav_goal', 'rtk_nav_goal', 'rtk_route_start', 'rtk_route_resume'):
            self.assertFalse(function({'type': kind})['ok'])
        execute.assert_not_called()
        function({'type': 'stop'})
        execute.assert_called_once_with({'type': 'stop'})

    def test_idle_joystick_does_not_block_web_or_navigation(self):
        namespace = {'motion_lock': threading.RLock(), 'remote_motion_blocked': lambda: False,
                     '_execute_command': mock.Mock(return_value={'ok': True}), 'navigation_allowed': False}
        function = isolated_function('execute_command', namespace)
        self.assertTrue(function({'type': 'nav_goal'})['ok'])
        self.assertTrue(namespace['navigation_allowed'])
        self.assertTrue(function({'type': 'cmd_vel'})['ok'])
        self.assertFalse(namespace['navigation_allowed'])

    def test_stale_planner_commands_and_zeros_cannot_override_joystick(self):
        publisher = mock.Mock()
        publisher.get_num_connections.return_value = 1
        def twist():
            return types.SimpleNamespace(linear=types.SimpleNamespace(x=0), angular=types.SimpleNamespace(z=0))
        namespace = {'motion_lock': threading.RLock(), 'cmd_vel_pub': publisher, 'motion_shutdown': False,
                     'navigation_allowed': False, 'joystick_cancel_pending': False,
                     'joystick_service': mock.Mock(blocked=mock.Mock(return_value=True)),
                     'Twist': twist, 'log': logging.getLogger('test')}
        send = isolated_function('send_cmd_to_motor', namespace)
        send(0, 0, source='navigation')
        send(1, 0, source='web')
        publisher.publish.assert_not_called()
        send(1, 0.2, source='joystick')
        self.assertEqual(publisher.publish.call_args.args[0].linear.x, 1)
        send(0, 0, source='stop')
        self.assertEqual(publisher.publish.call_args.args[0].linear.x, 0)

    def test_navigation_guard_uses_same_motion_lock(self):
        lock = threading.RLock()
        guard = RtkVelocityGuard(mock.Mock(), lock=lock)
        self.assertIs(guard.lock, lock)
        with lock:
            guard.arm()
            guard.command(0.2, 0.1)
            guard.stop()


if __name__ == '__main__':
    unittest.main()
