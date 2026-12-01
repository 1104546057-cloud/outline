#!/usr/bin/env python3
"""Control-channel agent for remote power-off on outdoor vehicle 02 (nano)."""

from __future__ import print_function

import argparse
import asyncio
import inspect
import json
import logging
import signal
import ssl
import subprocess
import time
import urllib.parse
from configparser import ConfigParser
from pathlib import Path

import websockets

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "iot_client.conf"
POWER_OFF_SCRIPT = "/usr/local/sbin/dwc-power-off"
POWER_OFF_DELAY_SECONDS = 5
RECONNECT_DELAY_MAX_SEC = 8
WEBSOCKET_OPEN_TIMEOUT_SEC = 8
WEBSOCKET_PING_INTERVAL_SEC = 20
WEBSOCKET_PING_TIMEOUT_SEC = 20

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("power_control_agent")


def load_config(config_path):
    parser = ConfigParser()
    parser.read(str(config_path), encoding="utf-8")
    server = parser.get("client", "server", fallback="").strip().rstrip("/")
    token = parser.get("client", "token", fallback="").strip()
    if not server:
        raise RuntimeError("iot_client.conf missing client.server")
    if not token or token == "YOUR_DEVICE_TOKEN_HERE":
        raise RuntimeError("iot_client.conf missing client.token")
    return server, token


def websocket_url(server, channel):
    parsed = urllib.parse.urlsplit(server)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError("invalid server: %s" % server)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit(
        (scheme, parsed.netloc, "%s/api/agent/ws/%s" % (base_path, channel), "", "")
    )


def connect_websocket(url, token):
    try:
        parameters = inspect.signature(websockets.connect).parameters
    except (TypeError, ValueError):
        parameters = {}
    kwargs = {"ssl": ssl._create_unverified_context()}
    headers = {"X-Device-Token": token}
    if "additional_headers" in parameters:
        kwargs["additional_headers"] = headers
    elif "extra_headers" in parameters:
        kwargs["extra_headers"] = headers
    if "open_timeout" in parameters:
        kwargs["open_timeout"] = WEBSOCKET_OPEN_TIMEOUT_SEC
    elif "timeout" in parameters:
        kwargs["timeout"] = WEBSOCKET_OPEN_TIMEOUT_SEC
    if "ping_interval" in parameters:
        kwargs["ping_interval"] = WEBSOCKET_PING_INTERVAL_SEC
    if "ping_timeout" in parameters:
        kwargs["ping_timeout"] = WEBSOCKET_PING_TIMEOUT_SEC
    if "close_timeout" in parameters:
        kwargs["close_timeout"] = 1
    return websockets.connect(url, **kwargs)


def execute_command(command):
    now = int(time.time())
    command_type = command.get("type")
    if command_type == "ping":
        return {"type": "pong", "ok": True, "ts": now}
    if command_type == "stop":
        return {"type": "ack", "ok": True, "ts": now, "note": "power_control_agent_noop_stop"}
    if command_type == "power_off":
        if command.get("confirm") != "POWER_OFF":
            return {"type": "ack", "ok": False, "error": "关机指令缺少确认标记", "ts": now}
        try:
            result = subprocess.run(
                ["sudo", "-n", POWER_OFF_SCRIPT],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10,
            )
        except Exception as exc:
            return {"type": "ack", "ok": False, "error": "关机脚本执行失败: %s" % exc, "ts": now}
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-300:]
            return {
                "type": "ack",
                "ok": False,
                "error": "关机脚本执行失败: %s" % (detail or result.returncode),
                "ts": now,
            }
        log.warning("收到平台关机指令，%s 秒后关机", POWER_OFF_DELAY_SECONDS)
        return {"type": "ack", "ok": True, "power_off_in": POWER_OFF_DELAY_SECONDS, "ts": now}
    return {"type": "ack", "ok": False, "error": "unknown_type", "ts": now}


async def control_session(url, token):
    async with connect_websocket(url, token) as websocket:
        log.info("控制通道已连接")
        while True:
            try:
                raw_message = await asyncio.wait_for(websocket.recv(), timeout=10)
            except asyncio.TimeoutError:
                await websocket.send(json.dumps({"type": "heartbeat", "ts": int(time.time())}))
                continue
            if not isinstance(raw_message, str):
                continue
            try:
                message = json.loads(raw_message)
            except ValueError:
                continue
            if message.get("type") != "command" or not isinstance(message.get("id"), int):
                continue
            command_id = message["id"]
            try:
                response = execute_command(message.get("command") or {})
                result = {
                    "type": "result",
                    "id": command_id,
                    "ok": bool(response.get("ok")),
                    "response": response,
                }
                if not response.get("ok"):
                    result["error"] = response.get("error") or "command_failed"
            except Exception as exc:
                result = {"type": "result", "id": command_id, "ok": False, "error": str(exc)}
            await websocket.send(json.dumps(result, separators=(",", ":")))


async def control_loop(url, token):
    delay = 1
    while True:
        try:
            await control_session(url, token)
            delay = 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("控制通道连接失败: %s；%s 秒后重试", exc, delay)
            await asyncio.sleep(delay)
            delay = min(RECONNECT_DELAY_MAX_SEC, delay * 2)


async def run_agent(server, token):
    shutdown_event = asyncio.Event()
    loop = asyncio.get_event_loop()

    def request_shutdown():
        shutdown_event.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, request_shutdown)

    task = asyncio.ensure_future(control_loop(websocket_url(server, "control"), token))
    await shutdown_event.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description="DevicesWebControl power control agent")
    parser.add_argument("--config", default=str(CONFIG_FILE))
    args = parser.parse_args()
    server, token = load_config(Path(args.config))
    log.info("power_control_agent 启动，公网入口: %s", server)
    loop = asyncio.get_event_loop()
    try:
        loop.run_until_complete(run_agent(server, token))
    finally:
        loop.close()


if __name__ == "__main__":
    main()
