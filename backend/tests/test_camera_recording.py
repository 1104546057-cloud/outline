"""录像来源、实际 MP4 编码和巡检成果归档回归测试，不连接实车。"""
import asyncio
import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
SOURCE = Path(os.environ.get("RECORDING_SOURCE_ROOT", BACKEND))


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SOURCE / "routers" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


camera = load("camera_recording_tested", "camera.py")
results = load("patrol_results_tested", "patrol_results.py")


class RecordingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patches = [
            patch.object(camera, "CAMERA_VIDEOS_DIR", self.root / "camera_videos"),
            patch.object(camera, "CAMERA_RECORDING_TEMP_DIR", self.root / "camera_videos" / ".recording"),
            patch.object(results, "DATA_DIR", self.root),
            patch.object(results, "AI_ANALYSIS_DIR", self.root / "ai_analysis"),
        ]
        for p in self.patches:
            p.start()
        camera._recording_sessions.clear()
        camera._recording_starting.clear()
        camera._recording_results.clear()
        self.device = SimpleNamespace(id=2, name="测试巡检车")
        self.task = SimpleNamespace(id=77, name="录像归档测试")
        q = MagicMock()
        q.filter.return_value = q
        q.order_by.return_value = q
        q.first.side_effect = [self.device, self.task]
        q.all.return_value = []
        self.db = MagicMock()
        self.db.query.return_value = q
        self.frames = queue.Queue(maxsize=10)
        image = io.BytesIO()
        Image.new("RGB", (160, 90), (12, 34, 56)).save(image, "JPEG")
        self.frames.put(SimpleNamespace(data=image.getvalue()))
        self.gateway = MagicMock()
        self.gateway.is_media_connected.return_value = True
        self.gateway.subscribe_thread_frames = AsyncMock(return_value=self.frames)
        self.gateway.unsubscribe_thread_frames = AsyncMock()
        self.gateway_patch = patch.object(camera, "agent_gateway", self.gateway)
        self.gateway_patch.start()

    async def asyncTearDown(self):
        for session in list(camera._recording_sessions.values()):
            session["control"].stop()
            await session["task"]
        self.gateway_patch.stop()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def test_gun_mp4_saved_and_discoverable_with_task(self):
        started = await camera.start_recording(2, view="gun", db=self.db, current_user=None)
        self.gateway.subscribe_thread_frames.assert_awaited_once_with(2, "gun")
        status = await camera.recording_status(2, current_user=None)
        self.assertEqual(status["view"], "gun")
        self.assertTrue(status["recording"])
        await asyncio.sleep(.6)
        saved = await camera.stop_recording(2, db=self.db, current_user=None)
        video = self.root / saved["relative_path"]
        self.assertTrue(video.is_file())
        self.assertGreater(saved["duration"], 0)
        decoded = subprocess.run([camera._resolve_ffmpeg_binary(), "-v", "error", "-i", str(video), "-f", "null", "-"], capture_output=True, timeout=15)
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        metadata = json.loads(video.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["task_id"], 77)
        self.assertEqual(metadata["view"], "gun")
        found = await results.list_patrol_results(query="录像归档测试", result_type="video", db=self.db, current_user=None)
        self.assertEqual(len(found["items"]), 1)
        self.assertEqual(found["items"][0]["relative_path"], saved["relative_path"])
        self.assertEqual(found["items"][0]["device_name"], self.device.name)
        self.assertFalse(any(".recording" in i.get("relative_path", "") for i in found["items"]))
        again = await camera.stop_recording(2, db=self.db, current_user=None)
        self.assertEqual(again["filename"], started["filename"])
        self.gateway.unsubscribe_thread_frames.assert_awaited_once_with(2, "gun", self.frames)

    async def test_legacy_color_and_duplicate_start(self):
        await camera.start_recording(2, db=self.db, current_user=None)
        self.gateway.subscribe_thread_frames.assert_awaited_once_with(2, "color")
        with self.assertRaises(camera.HTTPException) as error:
            await camera.start_recording(2, view="gun", db=self.db, current_user=None)
        self.assertEqual(error.exception.status_code, 409)

    async def test_offline_never_claims_recording(self):
        self.gateway.is_media_connected.return_value = False
        with self.assertRaises(camera.HTTPException) as error:
            await camera.start_recording(2, view="gun", db=self.db, current_user=None)
        self.assertEqual(error.exception.status_code, 502)
        self.gateway.subscribe_thread_frames.assert_not_awaited()
        self.assertFalse(camera._recording_sessions)

    async def test_no_frames_releases_subscription(self):
        self.frames.get_nowait()
        with self.assertRaises(camera.HTTPException) as error:
            await camera.start_recording(2, view="gun", db=self.db, current_user=None)
        self.assertEqual(error.exception.status_code, 504)
        self.gateway.unsubscribe_thread_frames.assert_awaited_once_with(2, "gun", self.frames)
        self.assertFalse(camera._recording_sessions)
        self.assertFalse(camera._recording_starting)

    async def test_concurrent_start_has_one_subscription(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def subscribe(*args):
            entered.set()
            await release.wait()
            return self.frames
        self.gateway.subscribe_thread_frames.side_effect = subscribe
        first = asyncio.create_task(camera.start_recording(2, view="gun", db=self.db, current_user=None))
        await entered.wait()
        with self.assertRaises(camera.HTTPException) as error:
            await camera.start_recording(2, view="gun", db=self.db, current_user=None)
        self.assertEqual(error.exception.status_code, 409)
        release.set()
        await first
        self.assertEqual(self.gateway.subscribe_thread_frames.await_count, 1)


if __name__ == "__main__":
    unittest.main()
