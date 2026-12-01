"""Server-side CLI for vehicle status, terminal sessions, uploads and downloads.

No credential values are stored. Requires the server project's existing .venv.
"""
import argparse
import asyncio
import contextlib
from datetime import timedelta
import getpass
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import ssl
import sys
import tempfile
import urllib.error
from urllib.parse import urlencode
import urllib.request
import uuid

ROOT = Path('/home/huyunfeng/projects/DevicesWebControl')
ORIGIN = 'https://8.134.135.58:52734'
CERT = Path('/home/huyunfeng/.config/outdoor-dwc/tls/server.crt')


def session():
    if not (ROOT / 'backend/auth.py').is_file():
        raise RuntimeError('Run this script on the outdoor server, using its project .venv.')
    from dotenv import load_dotenv
    load_dotenv(ROOT / 'backend/.env', override=False)
    sys.path.insert(0, str(ROOT / 'backend'))
    from database import SessionLocal
    from models import User
    from auth import create_access_token
    with SessionLocal() as db:
        user = db.query(User).order_by(User.id).first()
        if user is None:
            raise RuntimeError('No existing platform account; do not create or reset one automatically.')
        token = create_access_token({'sub': user.username}, expires_delta=timedelta(minutes=3))
    # Trust the deployed public certificate, including normal IP hostname checks.
    return token, ssl.create_default_context(cafile=str(CERT))


def api(route, token, context):
    req = urllib.request.Request(ORIGIN + route, headers={'Cookie': 'access_token=' + token})
    with urllib.request.urlopen(req, context=context, timeout=15) as response:
        return json.load(response)


def identity(token, context):
    device = next((d for d in api('/api/devices', token, context) if d['id'] == 1), None)
    if not device or device.get('name') != '室外巡检车01' or device.get('ip_address') != '10.139.91.240':
        raise RuntimeError('Vehicle identity has changed. Recheck /api/devices before connecting.')
    return device


def status(token, context):
    device = identity(token, context)
    result = {
        'platform_health': api('/api/health', token, context),
        'vehicle': {k: device.get(k) for k in
                    ('id', 'name', 'ip_address', 'status', 'control_connected', 'media_connected', 'last_seen')},
        'motion': device.get('extra', {}).get('motion'),
    }
    for key, route in [
        ('remote_access', '/api/remote-access/devices/1/status'),
        ('recording', '/api/devices/1/camera/record/status'),
        ('recognition', '/api/recognition/status?device_id=1'),
    ]:
        try:
            data = api(route, token, context)
            if key == 'remote_access':
                capabilities = data.get('capabilities', {})
                data = {
                    'connected': data.get('connected'),
                    'username': capabilities.get('user'),
                    **{k: capabilities.get(k) for k in ('ssh', 'files', 'vnc')},
                }
            elif key == 'recognition':
                data = {'camera': data.get('camera'), 'inference': {
                    k: data.get('inference', {}).get(k) for k in ('enabled', 'online', 'stopped', 'live')
                }}
            result[key] = data
        except (urllib.error.URLError, TimeoutError) as exc:
            result[key] = {'error': str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


def remote_state(token, context, *, files=False):
    identity(token, context)
    state = api('/api/remote-access/devices/1/status', token, context)
    if not state.get('connected'):
        raise RuntimeError('Vehicle Remote Access agent is offline; wait for vehicle power/network.')
    if files and not state.get('capabilities', {}).get('files', {}).get('available'):
        raise RuntimeError('Vehicle file access is unavailable.')
    return state


def remote_file_path(value, state):
    """Convert a real vehicle path (or a root-relative path) to the file API path."""
    root_value = state.get('capabilities', {}).get('files', {}).get('root')
    if not root_value or not PurePosixPath(root_value).is_absolute():
        raise RuntimeError('Vehicle agent did not report a valid file root.')
    root = PurePosixPath(root_value)
    value = str(value).replace('\\', '/')
    if not value or '\x00' in value or '..' in PurePosixPath(value).parts:
        raise ValueError('Invalid vehicle file path; parent traversal is not allowed.')
    path = PurePosixPath(value)
    real = path if path.is_absolute() else root / path
    try:
        relative = real.relative_to(root)
    except ValueError:
        raise ValueError(f'Vehicle path must be inside {root}; use a full vehicle path or a relative path.') from None
    if relative == PurePosixPath('.'):
        raise ValueError('Specify a file inside the vehicle file root, not the root itself.')
    return '/' + relative.as_posix(), real.as_posix()


def upload(local_path, remote_path, token, context, timeout=180):
    source = Path(local_path).expanduser()
    if not source.is_file():
        raise ValueError('Upload requires a regular file; archive directories before uploading.')
    state = remote_state(token, context, files=True)
    if str(remote_path).endswith('/'):
        remote_path = str(PurePosixPath(remote_path) / source.name)
    virtual, real = remote_file_path(remote_path, state)
    query = urlencode({'path': virtual, 'overwrite': 'true'})
    with source.open('rb') as body:
        size = os.fstat(body.fileno()).st_size
        maximum = state['capabilities']['files'].get('max_upload_bytes')
        if isinstance(maximum, int) and size > maximum:
            raise ValueError(f'File exceeds vehicle upload limit ({maximum} bytes).')
        request = urllib.request.Request(
            ORIGIN + '/api/remote-access/devices/1/files/upload?' + query,
            data=body,
            method='PUT',
            headers={
                'Cookie': 'access_token=' + token,
                'Content-Type': 'application/octet-stream',
                'Content-Length': str(size),
            },
        )
        with urllib.request.urlopen(request, context=context, timeout=timeout) as response:
            result = json.load(response)
    if not result.get('ok') or result.get('bytes') != size:
        raise RuntimeError('Vehicle did not confirm the expected upload size.')
    print(f'Uploaded {source} -> {real} ({size} bytes)')


def download(remote_path, local_path, token, context, timeout=180):
    state = remote_state(token, context, files=True)
    virtual, real = remote_file_path(remote_path, state)
    target = Path(local_path).expanduser()
    if target.is_dir():
        target = target / PurePosixPath(real).name
    if not target.parent.is_dir():
        raise ValueError(f'Local destination directory does not exist: {target.parent}')
    previous_mode = target.stat().st_mode & 0o777 if target.is_file() else None
    request = urllib.request.Request(
        ORIGIN + '/api/remote-access/devices/1/files/download?' + urlencode({'path': virtual}),
        headers={'Cookie': 'access_token=' + token},
    )
    temporary = None
    received = 0
    try:
        with urllib.request.urlopen(request, context=context, timeout=timeout) as response:
            length = response.headers.get('Content-Length')
            expected = int(length) if length is not None else None
            with tempfile.NamedTemporaryFile(
                mode='wb', dir=str(target.parent), prefix='.' + target.name + '.', suffix='.part', delete=False,
            ) as output:
                temporary = Path(output.name)
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                    received += len(chunk)
                output.flush()
                os.fsync(output.fileno())
        if expected is not None and received != expected:
            raise RuntimeError(f'Download incomplete: expected {expected} bytes, received {received}.')
        if previous_mode is not None:
            os.chmod(temporary, previous_mode)
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f'Downloaded {real} -> {target} ({received} bytes)')


def terminal_size():
    cols, rows = os.get_terminal_size(sys.stdin.fileno())
    return {'cols': max(20, min(500, cols)), 'rows': max(5, min(300, rows))}


def terminal_output(data):
    data = data.encode('utf-8') if isinstance(data, str) else data
    remaining = memoryview(data)
    while remaining:
        remaining = remaining[os.write(sys.stdout.fileno(), remaining):]


async def shell(token, context):
    import signal
    import termios
    import tty
    import websockets

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError('Interactive terminal required; log in to the server with ssh -tt first.')
    remote_state(token, context)
    query = urlencode({'username': 'wheeltec', **terminal_size()})
    origin = ORIGIN.replace('https://', 'wss://').replace('http://', 'ws://')
    url = origin + '/api/remote-access/devices/1/terminal?' + query
    print('Connecting to 室外巡检车01. Enter vehicle password at its prompt. Ctrl+] disconnects.',
          file=sys.stderr, flush=True)
    async with websockets.connect(
        url, ssl=context, additional_headers={'Cookie': 'access_token=' + token},
        proxy=None, open_timeout=15,
    ) as ws:
        loop = asyncio.get_running_loop()
        fd = sys.stdin.fileno()
        original_terminal = termios.tcgetattr(fd)
        original_signals = {}
        incoming_keys = asyncio.Queue()
        resized = asyncio.Event()
        stopped = asyncio.Event()
        tasks = []

        def read_keyboard():
            try:
                data = os.read(fd, 4096)
            except OSError:
                data = b''
            incoming_keys.put_nowait(data)
            if not data:
                loop.remove_reader(fd)

        async def send_keyboard():
            while True:
                data = await incoming_keys.get()
                if not data:
                    return
                prefix, escape, _ = data.partition(b'\x1d')
                if prefix:
                    await ws.send(prefix)
                if escape:
                    return

        async def receive_output():
            async for data in ws:
                terminal_output(data)

        async def send_size():
            while True:
                await resized.wait()
                resized.clear()
                await ws.send(json.dumps({'type': 'resize', **terminal_size()}))

        try:
            tty.setraw(fd, when=termios.TCSANOW)
            loop.add_reader(fd, read_keyboard)
            for sig, callback in [
                (signal.SIGWINCH, resized.set),
                (signal.SIGTERM, stopped.set),
                (signal.SIGHUP, stopped.set),
            ]:
                previous = signal.getsignal(sig)
                loop.add_signal_handler(sig, callback)
                original_signals[sig] = previous
            resized.set()
            tasks = [asyncio.create_task(job) for job in (
                send_keyboard(), receive_output(), send_size(), stopped.wait(),
            )]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            loop.remove_reader(fd)
            for task in tasks:
                task.cancel()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                for sig, previous in original_signals.items():
                    loop.remove_signal_handler(sig)
                    signal.signal(sig, previous)
                with contextlib.suppress(OSError, termios.error):
                    termios.tcsetattr(fd, termios.TCSANOW, original_terminal)
    print('\nSession closed; returned to server terminal.', file=sys.stderr)


async def vehicle(args, token, context, *, password=None):
    import websockets
    identity(token, context)
    state = api('/api/remote-access/devices/1/status', token, context)
    if not state.get('connected'):
        raise RuntimeError('Vehicle Remote Access agent is offline; wait for vehicle power/network.')
    url = ORIGIN.replace('https://', 'wss://') + '/api/remote-access/devices/1/terminal?username=wheeltec&cols=240&rows=40'
    if password is None:
        password = os.environ.get('DWC_VEHICLE_PASSWORD')
    async with websockets.connect(url, ssl=context, additional_headers={
        'Cookie': 'access_token=' + token,
    }, proxy=None, open_timeout=15) as ws:
        buffer = ''
        password_sent = False
        for _ in range(30):
            chunk = await asyncio.wait_for(ws.recv(), timeout=20)
            buffer += chunk.decode(errors='replace') if isinstance(chunk, bytes) else chunk
            if 'password:' in buffer.lower():
                if password_sent:
                    raise RuntimeError('Vehicle SSH credential was rejected; do not retry automatically.')
                if password is None:
                    password = await asyncio.to_thread(getpass.getpass, 'Vehicle SSH password (not saved): ')
                await ws.send((password + '\n').encode())
                password_sent = True
                buffer = ''
            if re.search(r'wheeltec@[^\r\n]*\$\s*$', buffer):
                break
        else:
            raise RuntimeError('Vehicle SSH login did not complete.')
        await ws.send(b'stty -echo\n')
        try:
            while True:
                await asyncio.wait_for(ws.recv(), timeout=.3)
        except asyncio.TimeoutError:
            pass
        marker = '__CURSOR_CONNECT_' + uuid.uuid4().hex + '__'
        command = args.command
        if args.sudo:
            command = 'sudo -k; sudo -S -p "__CURSOR_SUDO_PASSWORD__" sh -c ' + shlex.quote(command)
        await ws.send((command + '\n' + "printf '\\n" + marker + ":%s\\n' \"$?\"\nexit\n").encode())
        output = ''
        deadline = asyncio.get_running_loop().time() + args.timeout
        while asyncio.get_running_loop().time() < deadline:
            remaining = deadline - asyncio.get_running_loop().time()
            chunk = await asyncio.wait_for(ws.recv(), timeout=max(.1, remaining))
            output += chunk.decode(errors='replace') if isinstance(chunk, bytes) else chunk
            if '__CURSOR_SUDO_PASSWORD__' in output:
                if password is None:
                    password = await asyncio.to_thread(getpass.getpass, 'Vehicle sudo password (not saved): ')
                await ws.send((password + '\n').encode())
                output = output.replace('__CURSOR_SUDO_PASSWORD__', '')
            match = re.search(re.escape(marker) + r':(\d+)', output)
            if match:
                print(output[:match.start()].strip())
                if int(match.group(1)):
                    raise RuntimeError('Vehicle command exited with status ' + match.group(1))
                return
        raise RuntimeError('Vehicle command timed out; timeout does not guarantee remote process termination.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    commands.add_parser('status', help='Read platform and vehicle status.')
    commands.add_parser('shell', aliases=['ssh'], help='Open a persistent interactive vehicle terminal.')
    once = commands.add_parser('vehicle', help='Execute a single vehicle command (existing mode).')
    once.add_argument('--command', default='hostname; whoami; pwd; systemctl is-active DevicesWebControl-robot_control_server.service DevicesWebControl-camera.service')
    once.add_argument('--timeout', type=float, default=35)
    once.add_argument('--sudo', action='store_true')
    up = commands.add_parser('upload', help='Upload one server file to the vehicle; overwrites same-name target.')
    up.add_argument('local_path', help='Source file on the server.')
    up.add_argument('remote_path', help='Vehicle absolute path, or path relative to its file root.')
    up.add_argument('--timeout', type=float, default=180)
    down = commands.add_parser('download', help='Download one vehicle file to the server; overwrites same-name target.')
    down.add_argument('remote_path', help='Vehicle absolute path, or path relative to its file root.')
    down.add_argument('local_path', help='Destination file or existing directory on the server.')
    down.add_argument('--timeout', type=float, default=180)
    args = parser.parse_args(argv)
    if hasattr(args, 'timeout') and args.timeout <= 0:
        parser.error('--timeout must be positive.')
    if args.mode in ('shell', 'ssh') and (not sys.stdin.isatty() or not sys.stdout.isatty()):
        parser.error('Interactive terminal required; log in to the server with ssh -tt first.')
    token, context = session()
    if args.mode == 'status':
        status(token, context)
    elif args.mode == 'vehicle':
        asyncio.run(vehicle(args, token, context))
    elif args.mode in ('shell', 'ssh'):
        asyncio.run(shell(token, context))
    elif args.mode == 'upload':
        upload(args.local_path, args.remote_path, token, context, args.timeout)
    elif args.mode == 'download':
        download(args.remote_path, args.local_path, token, context, args.timeout)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nInterrupted.', file=sys.stderr)
        sys.exit(130)
    except urllib.error.HTTPError as exc:
        raw = exc.read(65536).decode(errors='replace')
        try:
            detail = json.loads(raw).get('detail', raw)
        except (ValueError, AttributeError):
            detail = raw or exc.reason
        print(f'Request failed ({exc.code}): {detail}', file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print('Connection failed: ' + str(exc), file=sys.stderr)
        sys.exit(1)
