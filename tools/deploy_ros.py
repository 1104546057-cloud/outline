#!/usr/bin/env python3
"""Upload the server ROS source and install it on outdoor vehicle 1.

Run on the deployment server: .venv/bin/python tools/deploy_ros.py
Uses cursor_connect.py and the existing maintenance channel. No backend change
is needed. This is a stop/install/start update, not a live code reload.
Actual configuration stays in agent/ros and must not be committed to Git.
"""
import argparse
import ast
import asyncio
import configparser
import datetime
import getpass
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import socket
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET


DEVICE_ID = 1
WORK_DIR = Path('/home/wheeltec/Dong/DevicesWebControl')
SYSTEM_ROOT = Path('/')
SERVICE_CONFIGS = ('robot_control.conf', 'camera.conf', 'rtk.conf',
                   'gun-camera.conf', 'dai-control.conf', 'joystick.conf')
ACTUAL_CONFIGS = ('iot_client.conf',) + SERVICE_CONFIGS
BASE_SERVICE = 'turn_on_wheeltec_robot.service'
START_ORDER = (BASE_SERVICE,) + tuple(
    'DevicesWebControl-' + name + '.service'
    for name in ('g70', 'ntrip', 'camera', 'iot_client', 'robot_control_server')
)
MAINTENANCE = 'DevicesWebControl-remote_access_agent.service'
EXCLUDED_DIRS = {
    'tests', '__pycache__', '.pytest_cache', '.git', '.venv', 'venv',
    'slam_map', 'rtk_roads', 'maps', 'logs', '.rollback', '.deploy-backups',
    '.deploy-staging', 'node_modules',
    'remote_access',
}
SOURCE_SUFFIXES = {
    '.py', '.sh', '.launch', '.yaml', '.yml', '.lua', '.conf', '.config',
    '.service', '.example', '.md',
}
REQUIRED = (
    'robot_control_server.py', 'iot_client.py', 'ros_camera_server.py',
    'camera_webrtc.py', 'camera_onvif.py', 'dai_runtime.py', 'joystick_control.py',
    'rtk_heading.py', 'rtk_velocity_guard.py', 'rtk_navigation_core.py',
    'rtk_road_network.py', 'rtk_route_executor.py', 'ntrip_rtcm_client.py',
    'start_camera.sh', 'dwc-power-off.sh', 'rosconsole_camera.config',
    'launch/dwc_pointcloud_scan.launch', 'launch/dwc_rtk_navigation.launch',
    'launch/dwc_map_navigation.launch',
    'launch/dwc_cartographer_2d.launch', 'cartographer/dwc_2d_mapping.lua',
    'systemd/wheeltec-time-sync', 'systemd/wheeltec-time-sync.service',
) + ACTUAL_CONFIGS + tuple('systemd/' + unit for unit in START_ORDER) + tuple(
    'rtk/' + name + '.yaml' for name in (
        'rtk_costmap_common', 'rtk_global_costmap', 'rtk_global_ekf',
        'rtk_local_costmap', 'rtk_move_base', 'rtk_navsat')
)
MAX_BYTES = 128 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def allowed_source(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or str(path) != name:
        return False
    if any(part in EXCLUDED_DIRS or part.startswith('.') for part in path.parts):
        return False
    if path.name in ('remote_access_agent.py', 'deploy_remote_access.sh'):
        return False
    if path.suffix == '.env' or path.name.endswith('.env.example'):
        return False
    if re.search(r'(?i)\.(bak|backup|before|old|orig|rej)(?:[.\-_]|$)', path.name):
        return False
    return path.suffix in SOURCE_SUFFIXES or name == 'systemd/wheeltec-time-sync'


def configured(value):
    value = value.strip()
    return bool(value) and not re.search(r'(?i)YOUR_|REPLACE_|<[^>]+>', value)


def validate_configs(files):
    try:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(files['iot_client.conf'].decode())
        server, token = parser.get('client', 'server'), parser.get('client', 'token')
    except (KeyError, ValueError, configparser.Error, UnicodeError):
        raise ValueError('Invalid iot_client.conf') from None
    if urllib.parse.urlsplit(server).scheme not in ('https', 'http') or not configured(token):
        raise ValueError('iot_client.conf needs an actual platform URL and device token')
    parsed = {}
    for name, section in (('robot_control.conf', 'control'), ('camera.conf', 'camera'),
                          ('rtk.conf', 'rtk'), ('gun-camera.conf', 'gun_camera'),
                          ('dai-control.conf', 'dai'), ('joystick.conf', 'joystick')):
        try:
            settings = configparser.ConfigParser(interpolation=None)
            settings.read_string(files[name].decode())
            if settings.defaults() or settings.sections() != [section]:
                raise ValueError()
            parsed[section] = dict(settings[section])
        except (KeyError, ValueError, configparser.Error, UnicodeError):
            raise ValueError('Invalid configuration: ' + name) from None
    for key in ('ntrip_username', 'ntrip_password'):
        if not configured(parsed['rtk'].get(key, '')):
            raise ValueError('rtk.conf needs actual NTRIP credentials')
    if not parsed['gun_camera'].get('rtsp_url'):
        raise ValueError('gun-camera.conf needs the camera RTSP URL')
    joystick_device = parsed['joystick'].get('device', '')
    if (not joystick_device.startswith('/dev/input/by-id/') or not joystick_device.endswith('-joystick')
            or joystick_device.endswith('-event-joystick')):
        raise ValueError('joystick.conf must select the joystick by device identity')
    return server.rstrip('/'), token


def collect_source(source):
    files = {}
    for path in sorted(source.rglob('*')):
        name = path.relative_to(source).as_posix()
        if path.is_symlink():
            raise ValueError('Symlinks are not deployment sources: ' + name)
        if path.is_file() and allowed_source(name):
            files[name] = path.read_bytes()
    missing = sorted(set(REQUIRED) - files.keys())
    if missing:
        raise ValueError('Missing deployment files: ' + ', '.join(missing))
    if sum(map(len, files.values())) > MAX_BYTES:
        raise ValueError('ROS source bundle exceeds 128 MiB')
    validate_configs(files)
    # Check typed joystick settings before uploading or stopping vehicle services.
    import sys
    spec = importlib.util.spec_from_file_location('dwc_joystick_validation', source / 'joystick_control.py')
    module = importlib.util.module_from_spec(spec)
    previous_module = sys.modules.get(spec.name)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        module.JoystickSettings.from_file(source / 'joystick.conf')
    except Exception:
        raise ValueError('Invalid joystick configuration or module') from None
    finally:
        if previous_module is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = previous_module
    for name, data in files.items():
        try:
            if name.endswith('.py'):
                ast.parse(data, filename=name)
            elif name.endswith('.launch'):
                ET.fromstring(data)
            elif name.endswith(('.service', '.conf')) and name.startswith('systemd/'):
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                parser.read_string(data.decode())
            elif name.endswith(('.yaml', '.yml')):
                import yaml
                yaml.safe_load(data)
            elif name.endswith('.sh') or name == 'systemd/wheeltec-time-sync':
                result = subprocess.run(['bash', '-n'], input=data, capture_output=True)
                if result.returncode:
                    raise ValueError()
        except Exception:
            # Do not echo source snippets or credential-bearing configuration.
            raise ValueError('Syntax check failed: ' + name) from None
    return files


def build_bundle(source, archive):
    files = collect_source(source)
    manifest = {'version': 1, 'device_id': DEVICE_ID,
                'work_dir': str(WORK_DIR), 'files': {}}
    for name, data in files.items():
        mode = 0o600 if name in ACTUAL_CONFIGS else (
            0o755 if name.endswith('.sh') or name == 'systemd/wheeltec-time-sync' else 0o644)
        manifest['files'][name] = {'sha256': digest(data), 'size': len(data), 'mode': mode}
    with archive.open('xb') as handle:
        os.fchmod(handle.fileno(), 0o600)
        with tarfile.open(fileobj=handle, mode='w:gz') as package:
            contents = {'manifest.json': json.dumps(manifest).encode(),
                        '_deploy/deploy_ros.py': Path(__file__).read_bytes()}
            contents.update({'payload/' + name: data for name, data in files.items()})
            for name, data in contents.items():
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(data), 0o600
                package.addfile(member, io.BytesIO(data))
    return manifest, digest(archive.read_bytes())


def read_bundle(archive, expected_hash):
    if archive.stat().st_size > MAX_BYTES or digest(archive.read_bytes()) != expected_hash:
        raise ValueError('Bundle checksum or size mismatch')
    with tarfile.open(archive, 'r:gz') as package:
        members = package.getmembers()
        if len(members) > 1000 or sum(m.size for m in members) > MAX_BYTES:
            raise ValueError('Bundle is too large')
        names = [m.name for m in members]
        if len(names) != len(set(names)) or any(not m.isfile() for m in members):
            raise ValueError('Invalid bundle members')
        for name in names:
            p = PurePosixPath(name)
            if p.is_absolute() or '..' in p.parts or str(p) != name:
                raise ValueError('Invalid bundle path')
        manifest = json.load(package.extractfile('manifest.json'))
        if (manifest.get('version'), manifest.get('device_id'), manifest.get('work_dir')) != (
                1, DEVICE_ID, str(WORK_DIR)):
            raise ValueError('Bundle targets another device or work directory')
        records = manifest['files']
        if not set(REQUIRED).issubset(records) or any(not allowed_source(n) for n in records):
            raise ValueError('Bundle contains missing or non-source files')
        if set(names) != {'manifest.json', '_deploy/deploy_ros.py'} | {
                'payload/' + name for name in records}:
            raise ValueError('Unexpected bundle content')
        files = {}
        for name, record in records.items():
            data = package.extractfile('payload/' + name).read()
            if len(data) != record['size'] or digest(data) != record['sha256']:
                raise ValueError('Payload checksum mismatch: ' + name)
            expected_mode = 0o600 if name in ACTUAL_CONFIGS else (
                0o755 if name.endswith('.sh') or name == 'systemd/wheeltec-time-sync' else 0o644)
            if record['mode'] != expected_mode:
                raise ValueError('Unexpected payload permissions: ' + name)
            files[name] = data
    validate_configs(files)
    return files, manifest


def unit_state(unit):
    result = subprocess.run(['systemctl', 'show', unit,
                             '--property=LoadState,ActiveState', '--no-pager'],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('Cannot inspect service: ' + unit)
    return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)


def service_command(action, *units):
    result = subprocess.run(['systemctl', action, *units], capture_output=True)
    if result.returncode:
        raise RuntimeError('Service operation failed: ' + action + ' ' + ' '.join(units))


def destinations(files, manifest, work_dir, system_root, uid, gid):
    targets = {}
    for name, data in files.items():
        targets[work_dir / name] = (data, manifest['files'][name]['mode'], uid, gid)
        path = PurePosixPath(name)
        if path.parts[0] == 'systemd':
            relative = PurePosixPath(*path.parts[1:])
            first = relative.parts[0]
            unit_name = first[:-2] if first.endswith('.d') else first
            if unit_name.endswith('.service'):
                if unit_name == MAINTENANCE or not (
                    unit_name.startswith('DevicesWebControl-') or unit_name in (
                        BASE_SERVICE, 'wheeltec-time-sync.service')):
                    raise ValueError('Cannot replace unrelated service: ' + unit_name)
                if len(relative.parts) == 1 or (
                        len(relative.parts) == 2 and relative.parts[0].endswith('.service.d')
                        and relative.suffix == '.conf'):
                    targets[system_root / 'etc/systemd/system' / str(relative)] = (data, 0o644, 0, 0)
        if name in ('systemd/wheeltec-time-sync', 'dwc-power-off.sh'):
            executable = 'wheeltec-time-sync' if name.startswith('systemd/') else 'dwc-power-off'
            targets[system_root / 'usr/local/sbin' / executable] = (data, 0o755, 0, 0)
    return targets


def no_symlinks(path):
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError('Refuse symlink destination: ' + str(candidate))
    if path.exists() and not path.is_file():
        raise ValueError('Destination is not a regular file: ' + str(path))


def atomic_install(path, data, mode, uid, gid):
    created = []
    parent = path.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    for directory in reversed(created):
        directory.mkdir(mode=0o755)
        os.chown(directory, uid, gid)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.dwc-install-', delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchown(f.fileno(), uid, gid)
            os.fchmod(f.fileno(), mode)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def apply_update(files, manifest, work_dir, system_root, uid, gid, backup_root):
    """Install into explicit roots; tests use temporary directories and fake services."""
    targets = destinations(files, manifest, work_dir, system_root, uid, gid)
    for path in targets:
        no_symlinks(path)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = backup_root / (stamp + '-' + uuid.uuid4().hex[:8])
    backup.mkdir(parents=True, mode=0o700)
    os.chmod(backup, 0o700)
    before = []
    for i, path in enumerate(targets):
        record = {'path': str(path), 'existed': path.exists()}
        if path.exists():
            stat = path.stat()
            saved = backup / str(i)
            saved.write_bytes(path.read_bytes())
            os.chmod(saved, 0o600)
            if digest(saved.read_bytes()) != digest(path.read_bytes()):
                raise RuntimeError('Recovery copy verification failed: ' + str(path))
            record.update(backup=saved.name, mode=stat.st_mode & 0o777,
                          uid=stat.st_uid, gid=stat.st_gid, sha256=digest(saved.read_bytes()))
        before.append(record)
    report = {'state': 'prepared', 'files': before, 'work_dir': str(work_dir)}
    report_path = backup / 'restore-manifest.json'
    report_path.write_text(json.dumps(report, indent=2))
    os.chmod(report_path, 0o600)
    try:
        report['state'] = 'stopping'
        report_path.write_text(json.dumps(report, indent=2))
        service_command('stop', *reversed(START_ORDER))
        for path, (data, mode, user, group) in targets.items():
            atomic_install(path, data, mode, user, group)
        service_command('daemon-reload')
        for unit in START_ORDER:
            service_command('start', unit)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            states = {unit: unit_state(unit).get('ActiveState') for unit in START_ORDER}
            if all(state == 'active' for state in states.values()):
                time.sleep(3)
                if all(unit_state(unit).get('ActiveState') == 'active' for unit in START_ORDER):
                    break
            time.sleep(2)
        else:
            raise RuntimeError('Services did not become active')
        if unit_state(MAINTENANCE).get('ActiveState') != 'active':
            raise RuntimeError('Maintenance channel is not active')
        report['state'] = 'complete'
    except BaseException:
        report['state'] = 'failed'
        # Keep business services stopped if any install/start step fails.
        subprocess.run(['systemctl', 'stop', *reversed(START_ORDER)], capture_output=True)
        print('Update failed; services stopped. Recovery files: ' + str(backup), flush=True)
        raise
    finally:
        report_path.write_text(json.dumps(report, indent=2))
    return {'files': len(files), 'backup': str(backup), 'services': list(START_ORDER)}


def install_bundle(archive, expected_hash):
    """Internal vehicle-side entry, only reached by the authenticated bootstrap."""
    import fcntl
    import pwd
    if os.geteuid() != 0 or socket.gethostname() != 'wheeltec':
        raise RuntimeError('Vehicle installer requires root on the wheeltec upper computer')
    if not WORK_DIR.is_dir() or WORK_DIR.resolve() != WORK_DIR:
        raise RuntimeError('Vehicle work directory is unavailable or redirected')
    archive = Path(archive)
    if (archive.name != 'bundle.tar.gz' or archive.parent.parent != Path('/home/wheeltec')
            or not archive.parent.name.startswith('.dwc-ros-update-')):
        raise ValueError('Unexpected upload location')
    no_symlinks(archive)
    files, manifest = read_bundle(archive, expected_hash)
    account = pwd.getpwnam('wheeltec')
    for unit in (*START_ORDER, MAINTENANCE):
        state = unit_state(unit)
        if state.get('LoadState') != 'loaded':
            raise RuntimeError('Service must be installed first: ' + unit)
    if unit_state(MAINTENANCE).get('ActiveState') != 'active':
        raise RuntimeError('Maintenance service must remain running')
    lock_dir = Path('/run/lock')
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / 'dwc-ros-update.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            result = apply_update(files, manifest, WORK_DIR, SYSTEM_ROOT,
                                  account.pw_uid, account.pw_gid,
                                  Path('/var/backups/devices-web-control/ros'))
            print('DWC_UPDATE_OK ' + json.dumps(result), flush=True)
        finally:
            archive.unlink(missing_ok=True)
            archive.parent.rmdir()


def load_client():
    path = Path(__file__).resolve().with_name('cursor_connect.py')
    spec = importlib.util.spec_from_file_location('dwc_cursor_connect', path)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


def remote_command(client, command, password, timeout, sudo=False):
    token, context = client.session()
    args = argparse.Namespace(command=command, timeout=timeout, sudo=sudo)
    asyncio.run(client.vehicle(args, token, context, password=password))


def validate_platform(client, source):
    token, context = client.session()
    client.remote_state(token, context, files=True)
    files = {name: (source / name).read_bytes() for name in ACTUAL_CONFIGS}
    server, device_token = validate_configs(files)
    if server != client.ORIGIN.rstrip('/'):
        raise ValueError('iot_client.conf points to a different platform')
    from database import SessionLocal
    from models import DeviceToken
    with SessionLocal() as db:
        found = db.query(DeviceToken).filter(
            DeviceToken.device_id == DEVICE_ID,
            DeviceToken.token == device_token,
            DeviceToken.is_active == True,
        ).first()
    if found is None:
        raise ValueError('iot_client.conf token is not active for vehicle 1')
    return token, context


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path,
                        default=Path(__file__).resolve().parents[1] / 'agent/ros')
    parser.add_argument('--timeout', type=float, default=600,
                        help='Vehicle install command timeout in seconds (default: 600).')
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error('--timeout must be positive')
    source = args.source.expanduser().resolve()
    client = load_client()
    with tempfile.TemporaryDirectory(prefix='dwc-ros-bundle-') as temp:
        archive = Path(temp) / 'bundle.tar.gz'
        manifest, checksum = build_bundle(source, archive)
        token, context = validate_platform(client, source)
        password = getpass.getpass('Vehicle SSH/sudo password (not saved): ')
        remote_dir = Path('/home/wheeltec') / ('.dwc-ros-update-' + uuid.uuid4().hex)
        remote_archive = remote_dir / 'bundle.tar.gz'
        prepare = ('from pathlib import Path;import os;'
                   'p=Path(' + repr(str(remote_dir)) + ');p.mkdir(mode=0o700);'
                   '(p/"bundle.tar.gz").touch(mode=0o600,exist_ok=False)')
        remote_command(client, 'python3 -c ' + shlex.quote(prepare), password, 40)
        print('Uploading ' + str(len(manifest['files'])) + ' source/configuration files.', flush=True)
        # The private directory plus pre-created 0600 file protects secrets even
        # though the generic upload API uses 0644 for newly created files.
        try:
            token, context = client.session()
            client.upload(str(archive), str(remote_archive), token, context,
                          timeout=min(args.timeout, 180))
        except BaseException:
            print('Upload failed; private staging directory: ' + str(remote_dir))
            raise
        bootstrap = (
            'import hashlib,tarfile;from pathlib import Path;'
            'p=Path(' + repr(str(remote_archive)) + ');'
            'assert p.stat().st_size<=' + str(MAX_BYTES) + ';'
            'assert hashlib.sha256(p.read_bytes()).hexdigest()==' + repr(checksum) + ';'
            't=tarfile.open(p,"r:gz");'
            'm=t.getmember("_deploy/deploy_ros.py");assert m.isfile() and m.size<1048576;'
            's=t.extractfile(m).read();t.close();'
            'n={"__name__":"dwc_vehicle_installer"};exec(compile(s,"deploy_ros.py","exec"),n);'
            'n["install_bundle"](p,' + repr(checksum) + ')')
        remote_command(client, 'python3 -c ' + shlex.quote(bootstrap), password,
                       args.timeout, sudo=True)
        deadline = time.monotonic() + 60
        token, context = client.session()
        while time.monotonic() < deadline:
            device = client.identity(token, context)
            state = client.remote_state(token, context)
            if device.get('control_connected') and device.get('media_connected') and state.get('connected'):
                print('Update complete; control, media and maintenance channels are connected.')
                return
            time.sleep(2)
        raise RuntimeError('Install finished, but platform connection verification timed out')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Interrupted. A vehicle update already started may still be running.')
    except Exception as exc:
        # Configuration values and SSH passwords are never included in errors.
        raise SystemExit(str(exc))
