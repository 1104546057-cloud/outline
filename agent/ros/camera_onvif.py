"""Local ONVIF camera pan/tilt control; contains no chassis commands."""
import base64
import datetime
import hashlib
import http.client
import os
from configparser import ConfigParser
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
from xml.sax.saxutils import escape
import xml.etree.ElementTree as ET

NS = {
    's': 'http://www.w3.org/2003/05/soap-envelope',
    'tds': 'http://www.onvif.org/ver10/device/wsdl',
    'tptz': 'http://www.onvif.org/ver20/ptz/wsdl',
    'tt': 'http://www.onvif.org/ver10/schema',
}
_MOVE_LOCK = threading.Lock()
_CONTROL_SEQUENCES = {}


class CameraOnvif:
    def __init__(self, host, username, password, profile='PROFILE_000', port=80):
        self.host, self.port = host, port
        self.username, self.password, self.profile = username, password, profile

    def _header(self):
        clock = self._call('tds', 'GetSystemDateAndTime', authenticated=False)
        utc = clock.find('.//tt:UTCDateTime', NS)
        if utc is not None:
            value = lambda name: int(utc.findtext('.//tt:' + name, namespaces=NS))
            created = datetime.datetime(value('Year'), value('Month'), value('Day'), value('Hour'), value('Minute'), value('Second')).isoformat() + 'Z'
        else:
            created = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        nonce = os.urandom(16)
        digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.password.encode()).digest()).decode()
        return '<s:Header><wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"><wsse:UsernameToken><wsse:Username>' + escape(self.username) + '</wsse:Username><wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">' + digest + '</wsse:Password><wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">' + base64.b64encode(nonce).decode() + '</wsse:Nonce><wsu:Created>' + created + '</wsu:Created></wsse:UsernameToken></wsse:Security></s:Header>'

    def _call(self, prefix, operation, body='', authenticated=True):
        header = self._header() if authenticated else ''
        envelope = '<s:Envelope ' + ' '.join('xmlns:' + k + '="' + v + '"' for k, v in NS.items()) + '>' + header + '<s:Body><' + prefix + ':' + operation + '>' + body + '</' + prefix + ':' + operation + '></s:Body></s:Envelope>'
        conn = http.client.HTTPConnection(self.host, self.port, timeout=3)
        path = '/onvif/device_service' if prefix == 'tds' else '/onvif/ptz_service'
        try:
            conn.request('POST', path, envelope.encode(), {'Content-Type': 'application/soap+xml; charset=utf-8; action="' + NS[prefix] + '/' + operation + '"', 'Connection': 'close'})
            response = conn.getresponse()
            content = response.read()
        finally:
            conn.close()
        root = ET.fromstring(content)
        fault = root.find('.//s:Fault', NS)
        if fault is not None:
            raise RuntimeError('ONVIF: ' + (fault.findtext('.//s:Text', namespaces=NS) or 'request rejected'))
        if response.status != 200:
            raise RuntimeError('ONVIF HTTP ' + str(response.status))
        return root

    def status(self):
        root = self._call('tptz', 'GetStatus', self._profile())
        return {'pan_tilt': root.findtext('.//tt:MoveStatus/tt:PanTilt', namespaces=NS),
                'zoom': root.findtext('.//tt:MoveStatus/tt:Zoom', namespaces=NS)}

    def _profile(self):
        return '<tptz:ProfileToken>' + escape(self.profile) + '</tptz:ProfileToken>'

    def stop(self):
        self._call('tptz', 'Stop', self._profile() + '<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom>')
        return {'action': 'stop', 'stopped': True}

    def move(self, action, continuous=False, control_id=None, sequence=0):
        if action == 'status':
            return self.status()
        vectors = {'left': (-.2, 0), 'right': (.2, 0), 'up': (0, .2), 'down': (0, -.2)}
        if action not in vectors and action != 'stop':
            raise ValueError('Unsupported camera pan/tilt action')
        _MOVE_LOCK.acquire()
        try:
            # A delayed renewal must never restart movement after its release.
            if control_id:
                if sequence <= _CONTROL_SEQUENCES.get(control_id, -1):
                    return {'action': action, 'ignored': True}
                if len(_CONTROL_SEQUENCES) >= 128 and control_id not in _CONTROL_SEQUENCES:
                    _CONTROL_SEQUENCES.pop(next(iter(_CONTROL_SEQUENCES)))
                _CONTROL_SEQUENCES[control_id] = sequence
            if action == 'stop':
                return self.stop()
            x, y = vectors[action]
            if continuous:
                try:
                    self._call('tptz', 'ContinuousMove', self._profile() + '<tptz:Velocity><tt:PanTilt x="' + str(x) + '" y="' + str(y) + '"/></tptz:Velocity><tptz:Timeout>PT2S</tptz:Timeout>')
                except Exception:
                    self.stop()
                    raise
                return {'action': action, 'continuous': True, 'timeout_seconds': 2}
            try:
                # The camera advertises a minimum timeout of 1 second. Each click
                # is a short step and explicitly stops even if the UI disconnects.
                self._call('tptz', 'ContinuousMove', self._profile() + '<tptz:Velocity><tt:PanTilt x="' + str(x) + '" y="' + str(y) + '"/></tptz:Velocity><tptz:Timeout>PT1S</tptz:Timeout>')
                time.sleep(.35)
            finally:
                self.stop()
            return {'action': action, 'stopped': True}
        finally:
            _MOVE_LOCK.release()


def camera_from_config(base_dir=None):
    config_dir = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent
    config = ConfigParser(interpolation=None)
    with (config_dir / "gun-camera.conf").open(encoding="utf-8") as config_file:
        config.read_file(config_file)
    uri = urlsplit(config.get('gun_camera', 'rtsp_url', fallback=''))
    username = config.get('gun_camera', 'onvif_username', fallback='')
    password = config.get('gun_camera', 'onvif_password', fallback='')
    if not uri.hostname or not username:
        raise RuntimeError('Camera ONVIF configuration is missing')
    return CameraOnvif(uri.hostname, username, password,
                       config.get('gun_camera', 'onvif_profile', fallback='PROFILE_000'))
