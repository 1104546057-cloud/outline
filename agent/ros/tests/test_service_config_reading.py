"""Exercise real config consumers without starting ROS nodes or camera drivers."""
import argparse
import ast
from configparser import ConfigParser
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROS))
from ntrip_rtcm_client import NtripConfig


class ServiceConfigReadingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.write('camera.conf', '[camera]\nport=9191\ncamera_fps=19\n'
                   'depth_max_fps=7\nstream_fps=22\nstart_lidar_driver=never\n')
        self.write('gun-camera.conf', '[gun_camera]\nrtsp_url=rtsp://192.0.2.1/video\n'
                   'onvif_username=operator\nonvif_password=literal%#value\n'
                   'max_fps=16\nwidth=1280\nheight=720\njpeg_quality=86\n')
        self.write('rtk.conf', '[rtk]\ncorrection_mode=ntrip_client\nntrip_host=rtk.example.test\n'
                   'ntrip_port=8002\nntrip_mountpoint=AUTO\nntrip_username=test-user\n'
                   'ntrip_password=literal%#value\n')

    def write(self, name, value):
        (self.root / name).write_text(value, encoding='utf-8')

    def test_camera_values_and_cli_override(self):
        tree = ast.parse((ROS / 'ros_camera_server.py').read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'parse_args')
        fake_ros = mock.Mock()
        fake_ros.myargv.side_effect = lambda argv: argv
        namespace = {'argparse': argparse, 'sys': sys, 'rospy': fake_ros,
                     'ConfigParser': ConfigParser, 'Path': Path,
                     '__file__': str(self.root / 'ros_camera_server.py')}
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<camera parser>', 'exec'), namespace)
        with mock.patch.object(sys, 'argv', ['camera']), mock.patch.dict(os.environ, {'DWC_CAMERA_PORT': '9999'}):
            args = namespace['parse_args']()
        self.assertEqual((args.port, args.camera_fps, args.depth_max_fps), (9191, 19, 7))
        self.assertEqual((args.gun_width, args.gun_height, args.gun_jpeg_quality), (1280, 720, 86))
        self.assertEqual((args.gun_camera_max_fps, args.stream_fps), (16, 22))
        with mock.patch.object(sys, 'argv', ['camera', '--port', '9292']):
            self.assertEqual(namespace['parse_args']().port, 9292)

    def test_ptz_reads_network_camera_file(self):
        spec = importlib.util.spec_from_file_location('ptz_config_test', ROS / 'camera_onvif.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with mock.patch.dict(os.environ, {'DWC_GUN_CAMERA_RTSP_URL': 'rtsp://wrong-host/video'}):
            camera = module.camera_from_config(self.root)
        self.assertEqual((camera.host, camera.username, camera.password),
                         ('192.0.2.1', 'operator', 'literal%#value'))

    def test_ntrip_keeps_literal_password_and_ignores_environment(self):
        with mock.patch.dict(os.environ, {'DWC_RTK_NTRIP_PASSWORD': 'wrong-password'}):
            config = NtripConfig.from_file(self.root / 'rtk.conf')
        self.assertEqual(config.password, 'literal%#value')

    def test_ntrip_missing_required_value_is_reported(self):
        self.write('rtk.conf', '[rtk]\ncorrection_mode=ntrip_client\n')
        with self.assertRaisesRegex(ValueError, 'Missing configuration field'):
            NtripConfig.from_file(self.root / 'rtk.conf')

    def camera_start_prefix(self):
        source = (ROS / 'start_camera.sh').read_text(encoding='utf-8')
        # Stop before the first hardware/environment action. Only parse config.
        prefix = source.split('if [ ! -f "$ROS_SETUP" ]', 1)[0]
        script = self.root / 'start_camera.sh'
        script.write_text(prefix + '\nprintf "%s\\n" "${camera_settings[@]}"\n', encoding='utf-8')
        return subprocess.run(['bash', str(script)], capture_output=True, text=True)

    def test_camera_start_reads_conf_without_shared_module(self):
        with mock.patch.dict(os.environ, {'CAMERA_DEVICE': '/wrong-device'}):
            result = self.camera_start_prefix()
        self.assertEqual(result.returncode, 0, result.stderr)
        values = result.stdout.splitlines()
        self.assertEqual(len(values), 7)
        self.assertEqual(values[3], '/dev/Astra_Gemini')
        self.assertEqual(values[-1], 'never')

    def test_camera_start_rejects_multiline_setting_before_drivers(self):
        self.write('camera.conf', '[camera]\nros_setup=/first\n /second\n')
        result = self.camera_start_prefix()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('single-line', result.stderr)


if __name__ == '__main__':
    unittest.main()
