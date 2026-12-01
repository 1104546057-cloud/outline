"""One WebRTC publisher for the vehicle depth preview.

The vehicle is the offerer. GStreamer 1.16 cannot reliably accept a modern
browser offer, so the browser only has to answer. One session is kept per
vehicle so a closed page does not leave encoders running.
"""
from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path

import socket
import threading
from typing import Any

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstSdp", "1.0")
gi.require_version("GstWebRTC", "1.0")
from gi.repository import Gst, GstSdp, GstWebRTC, GLib


Gst.init(None)
_LOCK = threading.Lock()
_ACTIVE: "DepthWebRTC | None" = None
_CAMERA_CONFIG = ConfigParser(interpolation=None)
with (Path(__file__).resolve().parent / "camera.conf").open(encoding="utf-8") as config_file:
    _CAMERA_CONFIG.read_file(config_file)
_DEPTH_URL = "http://127.0.0.1:" + _CAMERA_CONFIG.get("camera", "port", fallback="8080") + "/stream/depth"


def inject_candidates(sdp: str, candidates: list[tuple[int, str]]) -> str:
    """GStreamer 1.16 emits ICE candidates separately from the SDP."""
    lines = [line.strip() for line in sdp.replace("\r\n", "\n").replace("\r", "\n").split("\n") if line.strip()]
    media_at = [index for index, line in enumerate(lines) if line.startswith("m=")]
    buckets: dict[int, list[str]] = {}
    for index, candidate in candidates:
        text = candidate.strip()
        if text.startswith("a="):
            text = text[2:]
        if not text.startswith("candidate:"):
            continue
        buckets.setdefault(int(index), []).append("a=" + text)
    for index in sorted(buckets, reverse=True):
        if index < 0 or index >= len(media_at):
            continue
        end = media_at[index + 1] if index + 1 < len(media_at) else len(lines)
        existing = set(lines[media_at[index]:end])
        insert_at = end
        for line in buckets[index]:
            if line not in existing:
                lines.insert(insert_at, line)
                insert_at += 1
    return "\r\n".join(lines) + "\r\n"


def sanitize_sdp(sdp: str) -> str:
    """Drop SDP lines that GStreamer 1.16 / libnice 0.1.16 reject."""
    kept: list[str] = []
    for raw in sdp.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("a=extmap-allow-mixed"):
            continue
        if line == "a=end-of-candidates":
            continue
        if line.startswith("a=candidate:") and ".local" in line:
            continue
        kept.append(line)
    return "\r\n".join(kept) + "\r\n"


def _element(factory: str, name: str) -> Gst.Element:
    element = Gst.ElementFactory.make(factory, name)
    if element is None:
        raise RuntimeError("GStreamer element is unavailable: " + factory)
    return element


class DepthWebRTC:
    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout
        self.ready = threading.Event()
        self.answer_done = threading.Event()
        self.offer: str | None = None
        self.error: str | None = None
        self.answer_error: str | None = None
        self.pipeline = None
        self.webrtc = None
        self.loop = GLib.MainLoop()
        self._ice_polls = 0
        self._candidates: list[tuple[int, str]] = []
        self._offer_started = False
        self._stop_requested = False
        self.thread = threading.Thread(target=self._run, name="depth-webrtc", daemon=True)

    def _fail(self, message: str) -> None:
        if not self.error:
            self.error = message
        self.ready.set()
        self.answer_done.set()
        if self.loop.is_running():
            self.loop.quit()

    def _on_bus(self, _bus, message):
        if message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            detail = error.message
            if debug:
                detail += " (" + debug + ")"
            self._fail("GStreamer: " + detail)
        return True

    def _on_ice_candidate(self, _element, mlineindex, candidate):
        if candidate:
            self._candidates.append((int(mlineindex), str(candidate)))

    def _on_negotiation_needed(self, _element):
        if self._offer_started or self.error or self._stop_requested:
            return
        self._offer_started = True
        self.webrtc.emit(
            "create-offer",
            None,
            Gst.Promise.new_with_change_func(self._on_offer_created, None),
        )

    def _on_offer_created(self, promise, _user_data=None):
        try:
            reply = promise.get_reply()
            if reply is None:
                raise RuntimeError("create-offer returned no description")
            if reply.has_field("error"):
                raise RuntimeError("create-offer failed: " + reply.to_string())
            offer = reply.get_value("offer")
            self.webrtc.emit("set-local-description", offer, Gst.Promise.new())
            GLib.timeout_add(200, self._poll_ice)
        except Exception as exc:
            self._fail(str(exc))

    def _poll_ice(self):
        if self.offer or self.error or self._stop_requested:
            return False
        self._ice_polls += 1
        try:
            state = self.webrtc.get_property("ice-gathering-state")
            local = self.webrtc.get_property("local-description")
        except Exception as exc:
            self._fail(str(exc))
            return False
        complete = state == GstWebRTC.WebRTCICEGatheringState.COMPLETE
        timed_out = self._ice_polls >= 40
        if timed_out and (local is None or local.sdp is None):
            self._fail("WebRTC local description was not created")
            return False
        if local is None or local.sdp is None or not (complete or timed_out):
            return True
        if not self._candidates and not timed_out:
            return True
        has_srflx = any("srflx" in candidate for _index, candidate in self._candidates)
        if self._candidates and not has_srflx and self._ice_polls < 25:
            return True
        if not self._candidates:
            self._fail("WebRTC gathered no ICE candidates")
            return False
        text = inject_candidates(local.sdp.as_text(), list(self._candidates))
        if "m=video" not in text or "a=candidate:" not in text:
            self._fail("WebRTC offer is missing video or ICE candidates")
            return False
        self.offer = text
        self.ready.set()
        return False

    def _on_answer_set(self, promise, _user_data=None):
        try:
            reply = promise.get_reply()
            if reply is not None and reply.has_field("error"):
                raise RuntimeError("set-remote-description failed: " + reply.to_string())
        except Exception as exc:
            self.answer_error = str(exc)
        self.answer_done.set()

    def _apply_answer(self):
        try:
            sdp = sanitize_sdp(getattr(self, "_pending_answer", ""))
            result, message = GstSdp.sdp_message_new_from_text(sdp)
            if result != GstSdp.SDPResult.OK:
                raise ValueError("browser SDP answer could not be parsed")
            answer = GstWebRTC.WebRTCSessionDescription.new(
                GstWebRTC.WebRTCSDPType.ANSWER, message
            )
            self.webrtc.emit(
                "set-remote-description",
                answer,
                Gst.Promise.new_with_change_func(self._on_answer_set, None),
            )
        except Exception as exc:
            self.answer_error = str(exc)
            self.answer_done.set()
        return False

    def _on_demux_pad(self, _element, pad):
        decoder = self.pipeline.get_by_name("decode")
        sink = decoder.get_static_pad("sink")
        if sink is None or sink.is_linked():
            return
        if pad.link(sink) != Gst.PadLinkReturn.OK:
            self._fail("GStreamer could not link the depth JPEG stream")

    def _build(self) -> None:
        pipeline = Gst.Pipeline.new("depth-webrtc")
        src = _element("souphttpsrc", "src")
        src.set_property("location", _DEPTH_URL)
        src.set_property("is-live", True)
        src.set_property("do-timestamp", True)
        src.set_property("retries", 1)
        src.set_property("timeout", 5)
        demux = _element("multipartdemux", "demux")
        decoder = _element("jpegdec", "decode")
        convert = _element("videoconvert", "convert")
        queue_in = _element("queue", "qin")
        queue_in.set_property("max-size-buffers", 1)
        queue_in.set_property("max-size-bytes", 0)
        queue_in.set_property("max-size-time", 0)
        queue_in.set_property("leaky", 2)
        encoder = _element("vp8enc", "encode")
        encoder.set_property("deadline", 1)
        encoder.set_property("cpu-used", 8)
        encoder.set_property("keyframe-max-dist", 15)
        encoder.set_property("target-bitrate", 600000)
        pay = _element("rtpvp8pay", "pay")
        pay.set_property("pt", 96)
        queue_out = _element("queue", "qout")
        queue_out.set_property("max-size-buffers", 1)
        queue_out.set_property("max-size-bytes", 0)
        queue_out.set_property("max-size-time", 0)
        queue_out.set_property("leaky", 2)
        capsfilter = _element("capsfilter", "caps")
        capsfilter.set_property(
            "caps",
            Gst.Caps.from_string(
                "application/x-rtp,media=video,encoding-name=VP8,payload=96,clock-rate=90000"
            ),
        )
        webrtc = _element("webrtcbin", "webrtc")
        try:
            webrtc.set_property("bundle-policy", GstWebRTC.WebRTCBundlePolicy.MAX_BUNDLE)
        except Exception:
            webrtc.set_property("bundle-policy", 3)
        # libnice 0.1.16 often ignores a hostname. Resolve STUN to an IPv4 address.
        stun_ip = socket.getaddrinfo("stun.l.google.com", 19302, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
        webrtc.set_property("stun-server", f"stun://{stun_ip}:19302")

        for element in (
            src, demux, decoder, convert, queue_in, encoder, pay, queue_out, capsfilter, webrtc
        ):
            pipeline.add(element)
        if not src.link(demux):
            raise RuntimeError("GStreamer could not link the depth HTTP source")
        demux.connect("pad-added", self._on_demux_pad)
        if not decoder.link(convert):
            raise RuntimeError("GStreamer could not link the depth decoder")
        if not convert.link(queue_in):
            raise RuntimeError("GStreamer could not link the depth converter")
        if not queue_in.link(encoder):
            raise RuntimeError("GStreamer could not link the depth encoder")
        if not encoder.link(pay):
            raise RuntimeError("GStreamer could not link the VP8 payloader")
        if not pay.link(queue_out):
            raise RuntimeError("GStreamer could not link the RTP queue")
        if not queue_out.link(capsfilter):
            raise RuntimeError("GStreamer could not link the RTP caps")
        sink_pad = webrtc.get_request_pad("sink_0")
        if sink_pad is None or capsfilter.get_static_pad("src").link(sink_pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError("GStreamer could not link VP8 RTP into webrtcbin")

        self.pipeline = pipeline
        self.webrtc = webrtc
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus)
        webrtc.connect("on-ice-candidate", self._on_ice_candidate)
        webrtc.connect("on-negotiation-needed", self._on_negotiation_needed)
        pipeline.set_state(Gst.State.PLAYING)
        GLib.timeout_add(1000, self._ensure_offer)

    def _ensure_offer(self):
        if not self._offer_started and not self.error and not self._stop_requested and self.webrtc is not None:
            self._on_negotiation_needed(self.webrtc)
        return False

    def _shutdown(self):
        self._stop_requested = True
        pipeline = self.pipeline
        if pipeline is not None:
            pipeline.set_state(Gst.State.NULL)
        self.ready.set()
        self.answer_done.set()
        if self.loop.is_running():
            self.loop.quit()
        return False

    def _run(self):
        try:
            self._build()
            self.loop.run()
        except Exception as exc:
            self._fail(str(exc))
        finally:
            pipeline = self.pipeline
            self.pipeline = None
            if pipeline is not None:
                pipeline.set_state(Gst.State.NULL)

    def start(self) -> dict[str, Any]:
        self.thread.start()
        if not self.ready.wait(self.timeout):
            self.stop()
            raise TimeoutError("WebRTC offer gathering timed out")
        if self.error:
            self.stop()
            raise RuntimeError(self.error)
        return {"type": "webrtc_offer", "ok": True, "sdp": self.offer}

    def submit_answer(self, sdp: str) -> dict[str, Any]:
        if self.error:
            raise RuntimeError(self.error)
        if self.webrtc is None:
            raise RuntimeError("WebRTC session is not running")
        self.answer_error = None
        self.answer_done.clear()
        self._pending_answer = sdp
        GLib.idle_add(self._apply_answer)
        if not self.answer_done.wait(12):
            raise TimeoutError("browser answer was not accepted in time")
        if self.answer_error:
            raise RuntimeError(self.answer_error)
        return {"type": "webrtc_answer_applied", "ok": True}

    def stop(self) -> None:
        self._stop_requested = True
        if self.thread.is_alive():
            GLib.idle_add(self._shutdown)
            if self.thread is not threading.current_thread():
                self.thread.join(timeout=4)


def start_depth_webrtc() -> dict[str, Any]:
    global _ACTIVE
    with _LOCK:
        previous = _ACTIVE
        current = DepthWebRTC()
        _ACTIVE = current
    if previous is not None:
        previous.stop()
    try:
        return current.start()
    except Exception:
        with _LOCK:
            if _ACTIVE is current:
                _ACTIVE = None
        current.stop()
        raise


def submit_depth_webrtc_answer(sdp: str) -> dict[str, Any]:
    with _LOCK:
        current = _ACTIVE
    if current is None:
        raise RuntimeError("no active WebRTC session")
    return current.submit_answer(sdp)


def stop_depth_webrtc() -> dict[str, Any]:
    global _ACTIVE
    with _LOCK:
        current = _ACTIVE
        _ACTIVE = None
    if current is not None:
        current.stop()
    return {"type": "webrtc_stopped", "ok": True}
