"""Offline tests: no platform requests, SSH, vehicle processes or real services."""
import contextlib
import asyncio
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'deploy_ros.py'
spec = importlib.util.spec_from_file_location('deploy_ros_test_target', SCRIPT)
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dwc-deploy-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        for name in deploy.REQUIRED:
            if name.endswith('.py'):
                data = b'value = 1\n'
            elif name.endswith('.sh') or name == 'systemd/wheeltec-time-sync':
                data = b'#!/bin/bash\ntrue\n'
            elif name.endswith('.launch'):
                data = b'<launch/>\n'
            elif name.endswith('.service'):
                data = b'[Service]\nExecStart=/bin/true\n'
            elif name.endswith('.yaml'):
                data = b'frequency: 10\n'
            else:
                data = b'# fixture\n'
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.put('iot_client.conf', b'[client]\nserver=https://example.test\ntoken=test-token-12345\n')
        self.put('rtk.conf', b'[rtk]\nntrip_username=test-user\nntrip_password=test-password\n')
        self.put('gun-camera.conf', b'[gun_camera]\nrtsp_url=rtsp://192.0.2.1/video\n')
        self.put('dai-control.conf', b'[dai]\nssh_host=192.0.2.2\n')
        self.put('robot_control.conf', b'[control]\n')
        self.put('camera.conf', b'[camera]\nport=8080\n')
        self.put('joystick.conf', b'[joystick]\ndevice=/dev/input/by-id/test-pad-joystick\n')
        self.put('joystick_control.py', (SCRIPT.parents[1] / 'agent/ros/joystick_control.py').read_bytes())
        self.archive = self.root / 'bundle.tar.gz'

    def put(self, name, data):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def bundle(self):
        manifest, checksum = deploy.build_bundle(self.source, self.archive)
        return deploy.read_bundle(self.archive, checksum), manifest, checksum

    @contextlib.contextmanager
    def fake_machine(self):
        with contextlib.ExitStack() as stack:
            commands = stack.enter_context(mock.patch.object(deploy, 'service_command'))
            stack.enter_context(mock.patch.object(deploy, 'unit_state', return_value={
                'LoadState': 'loaded', 'ActiveState': 'active'}))
            stack.enter_context(mock.patch.object(deploy.subprocess, 'run', return_value=mock.Mock(returncode=0)))
            stack.enter_context(mock.patch.object(deploy.os, 'chown'))
            stack.enter_context(mock.patch.object(deploy.os, 'fchown'))
            stack.enter_context(mock.patch.object(deploy.time, 'sleep'))
            yield commands

    def apply(self, files, manifest):
        return deploy.apply_update(files, manifest, self.root / 'work',
                                   self.root / 'system', os.getuid(), os.getgid(),
                                   self.root / 'recovery')

    def test_bundle_includes_configs_and_excludes_vehicle_data(self):
        for name in ('tests/test_x.py', '__pycache__/x.pyc', 'rtk/rtk-heading.json',
                     'slam_map/map.yaml', 'rtk_roads/route.yaml', 'logs/old.conf',
                     'robot_control_server.py.before-change', 'iot_client.conf.bak',
                     'remote_access_agent.py', '.gitignore', '.env.example', 'legacy.env', 'tests/README.md'):
            self.put(name, b'do not deploy\n')
        self.put('README.md', b'# Deployment notes\n')
        self.put('rtk/README.md', b'# RTK notes\n')
        (files, manifest), _, _ = self.bundle()
        self.assertEqual(set(files), set(deploy.REQUIRED) | {'README.md', 'rtk/README.md'})
        self.assertEqual(files['README.md'], b'# Deployment notes\n')
        self.assertEqual(files['rtk/README.md'], b'# RTK notes\n')
        self.assertEqual(manifest['files']['iot_client.conf']['mode'], 0o600)
        self.assertEqual(manifest['files']['start_camera.sh']['mode'], 0o755)
        self.assertEqual(self.archive.stat().st_mode & 0o777, 0o600)

    def test_missing_runtime_dependency_rejected(self):
        (self.source / 'rtk_velocity_guard.py').unlink()
        with self.assertRaisesRegex(ValueError, 'Missing deployment files'):
            deploy.collect_source(self.source)

    def test_placeholder_credentials_rejected(self):
        self.put('iot_client.conf', b'[client]\nserver=https://example.test\ntoken=YOUR_DEVICE_TOKEN_HERE\n')
        with self.assertRaisesRegex(ValueError, 'actual platform URL and device token'):
            deploy.collect_source(self.source)

    def test_invalid_joystick_speed_rejected_before_upload(self):
        self.put('joystick.conf', b'[joystick]\ndevice=/dev/input/by-id/test-pad-joystick\nboost_speed=4\n')
        with self.assertRaisesRegex(ValueError, 'Invalid joystick configuration'):
            deploy.collect_source(self.source)

    def test_invalid_shell_rejected_without_echoing_contents(self):
        self.put('start_camera.sh', b'if [ TOP_SECRET; then\n')
        with self.assertRaises(ValueError) as error:
            deploy.collect_source(self.source)
        self.assertNotIn('TOP_SECRET', str(error.exception))
        self.assertIn('start_camera.sh', str(error.exception))

    def test_source_symlink_rejected(self):
        (self.source / 'external.py').symlink_to(self.source / 'robot_control_server.py')
        with self.assertRaisesRegex(ValueError, 'Symlinks'):
            deploy.collect_source(self.source)

    def test_bad_archive_digest_rejected(self):
        deploy.build_bundle(self.source, self.archive)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            deploy.read_bundle(self.archive, '0' * 64)

    def test_archive_path_traversal_rejected(self):
        with tarfile.open(self.archive, 'w:gz') as package:
            entry = tarfile.TarInfo('payload/../../outside')
            entry.size = 1
            package.addfile(entry, io.BytesIO(b'x'))
        with self.assertRaisesRegex(ValueError, 'Invalid bundle path'):
            deploy.read_bundle(self.archive, hashlib.sha256(self.archive.read_bytes()).hexdigest())

    def test_duplicate_archive_entry_rejected(self):
        with tarfile.open(self.archive, 'w:gz') as package:
            for _ in range(2):
                entry = tarfile.TarInfo('manifest.json')
                entry.size = 2
                package.addfile(entry, io.BytesIO(b'{}'))
        with self.assertRaisesRegex(ValueError, 'Invalid bundle members'):
            deploy.read_bundle(self.archive, hashlib.sha256(self.archive.read_bytes()).hexdigest())

    def test_success_installs_configs_and_preserves_maps_and_calibration(self):
        (files, manifest), _, _ = self.bundle()
        work = self.root / 'work'
        for name in ('slam_map/map.yaml', 'rtk_roads/route.json', 'rtk/rtk-heading.json'):
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'vehicle-owned data')
        (work / 'robot_control_server.py').write_bytes(b'old code')
        with self.fake_machine() as commands:
            result = self.apply(files, manifest)
        self.assertEqual((work / 'robot_control_server.py').read_bytes(), files['robot_control_server.py'])
        for name in ('slam_map/map.yaml', 'rtk_roads/route.json', 'rtk/rtk-heading.json'):
            self.assertEqual((work / name).read_bytes(), b'vehicle-owned data')
        for name in deploy.SERVICE_CONFIGS:
            path = work / name
            self.assertEqual(path.read_bytes(), files[name])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.root / 'system/etc/devices-web-control').exists())
        self.assertEqual((work / 'iot_client.conf').stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.root / 'system/usr/local/sbin/dwc-power-off').exists())
        self.assertEqual((work / 'start_camera.sh').stat().st_mode & 0o777, 0o755)
        self.assertEqual(commands.call_args_list[0], mock.call('stop', *reversed(deploy.START_ORDER)))
        self.assertFalse(any(deploy.MAINTENANCE in c.args for c in commands.call_args_list))
        report = json.loads((Path(result['backup']) / 'restore-manifest.json').read_text())
        old = next(item for item in report['files'] if item['path'] == str(work / 'robot_control_server.py'))
        self.assertEqual((Path(result['backup']) / old['backup']).read_bytes(), b'old code')
        self.assertEqual(report['state'], 'complete')

    def test_destination_symlink_rejected_before_stopping_services(self):
        (files, manifest), _, _ = self.bundle()
        work = self.root / 'work'
        work.mkdir()
        other = self.root / 'outside'
        other.write_bytes(b'untouched')
        (work / 'robot_control_server.py').symlink_to(other)
        with self.fake_machine() as commands:
            with self.assertRaisesRegex(ValueError, 'symlink'):
                self.apply(files, manifest)
            commands.assert_not_called()
        self.assertEqual(other.read_bytes(), b'untouched')

    def test_unrelated_service_is_rejected(self):
        (files, manifest), _, _ = self.bundle()
        files['systemd/ssh.service'] = b'[Service]\nExecStart=/bin/false\n'
        manifest['files']['systemd/ssh.service'] = {'mode': 0o644}
        with self.fake_machine() as commands:
            with self.assertRaisesRegex(ValueError, 'unrelated service'):
                self.apply(files, manifest)
            commands.assert_not_called()

    def test_start_failure_leaves_services_stopped_and_recovery_available(self):
        (files, manifest), _, _ = self.bundle()
        def fail_on_start(action, *units):
            if action == 'start':
                raise RuntimeError('simulated start failure')
        with self.fake_machine() as commands:
            commands.side_effect = fail_on_start
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, 'simulated start failure'):
                    self.apply(files, manifest)
            deploy.subprocess.run.assert_called_with(
                ['systemctl', 'stop', *reversed(deploy.START_ORDER)], capture_output=True)
        reports = list((self.root / 'recovery').glob('*/restore-manifest.json'))
        self.assertEqual(len(reports), 1)
        self.assertEqual(json.loads(reports[0].read_text())['state'], 'failed')


class ExistingClientCompatibilityTests(unittest.TestCase):
    def check_login(self, supplied, expected):
        path = SCRIPT.with_name('cursor_connect.py')
        spec = importlib.util.spec_from_file_location('cursor_deploy_test', path)
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        ws = mock.Mock()
        ws.send = mock.AsyncMock()
        ws.recv = mock.AsyncMock(side_effect=[
            'password:', 'wheeltec@wheeltec:~$ ', asyncio.TimeoutError,
            'test output\n__CURSOR_CONNECT_test__:0\n'])
        connection = mock.MagicMock()
        connection.__aenter__ = mock.AsyncMock(return_value=ws)
        connection.__aexit__ = mock.AsyncMock(return_value=False)
        args = deploy.argparse.Namespace(command='true', timeout=2, sudo=False)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(client, 'identity'))
            stack.enter_context(mock.patch.object(client, 'api', return_value={'connected': True}))
            stack.enter_context(mock.patch('websockets.connect', return_value=connection))
            stack.enter_context(mock.patch.object(client.uuid, 'uuid4', return_value=mock.Mock(hex='test')))
            prompt = stack.enter_context(mock.patch.object(client.getpass, 'getpass'))
            stack.enter_context(mock.patch.dict(os.environ, {'DWC_VEHICLE_PASSWORD': 'env-password'}))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            kwargs = {} if supplied is None else {'password': supplied}
            asyncio.run(client.vehicle(args, 'fake-token', None, **kwargs))
            prompt.assert_not_called()
            self.assertEqual(os.environ['DWC_VEHICLE_PASSWORD'], 'env-password')
        self.assertEqual(ws.send.call_args_list[0], mock.call((expected + '\n').encode()))

    def test_password_can_be_reused_only_in_memory(self):
        self.check_login('memory-password', 'memory-password')

    def test_existing_three_argument_call_still_works(self):
        self.check_login(None, 'env-password')


if __name__ == '__main__':
    unittest.main()
