"""Phase E3 Duplex Voice Chat: pure-stdlib PCM energy VAD, STT/TTS capability selection
(local Whisper -> browser SpeechRecognition; edge-tts -> piper -> espeak), Hinglish support,
and real barge-in interruption control.
"""

from __future__ import annotations

import math
import shutil
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Any


def detect_voice_engines() -> dict[str, Any]:
    """Honestly report available STT and TTS engines on this host."""
    stt = (
        "whisper-cli" if shutil.which("whisper") or shutil.which("whisper-cli")
        else "browser-speech-recognition"
    )
    tts_chain: list[str] = []
    for name in ("edge-tts", "piper", "espeak-ng", "espeak"):
        if shutil.which(name):
            tts_chain.append(name)
    return {
        "stt_engine": stt,
        "tts_engine": tts_chain[0] if tts_chain else "browser-speech-synthesis",
        "tts_available": tts_chain,
        "hinglish_supported": True,
    }


def pcm16_rms(frame: bytes) -> float:
    """Compute RMS amplitude (0.0..1.0) of little-endian signed 16-bit PCM audio."""
    count = len(frame) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", frame[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    return math.sqrt(mean_sq) / 32768.0


class EnergyVAD:
    """Simple zero-dep energy Voice Activity Detector with hangover frames."""

    def __init__(self, threshold: float = 0.02, hangover_frames: int = 3) -> None:
        self.threshold = float(threshold)
        self.hangover_frames = max(0, int(hangover_frames))
        self.in_speech = False
        self._quiet_run = 0

    def process_frame(self, pcm16: bytes) -> str:
        """Returns: 'speech_start' | 'speech' | 'speech_end' | 'silence'."""
        active = pcm16_rms(pcm16) >= self.threshold
        if active:
            self._quiet_run = 0
            if not self.in_speech:
                self.in_speech = True
                return "speech_start"
            return "speech"
        if self.in_speech:
            self._quiet_run += 1
            if self._quiet_run >= self.hangover_frames:
                self.in_speech = False
                self._quiet_run = 0
                return "speech_end"
            return "speech"
        return "silence"


@dataclass
class DuplexVoiceSession:
    """Manages mic -> VAD -> STT -> LLM -> TTS loop with immediate barge-in cancellation."""

    lang: str = "hi-IN"  # Hinglish default
    vad: EnergyVAD = field(default_factory=EnergyVAD)
    state: str = "idle"  # "idle" | "listening" | "thinking" | "speaking"
    barge_in_count: int = 0
    _abort_tts: threading.Event = field(default_factory=threading.Event, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def start_speaking(self) -> None:
        with self._lock:
            self._abort_tts.clear()
            self.state = "speaking"

    def finish_speaking(self) -> None:
        with self._lock:
            if self.state == "speaking":
                self.state = "listening"

    def should_abort_tts(self) -> bool:
        return self._abort_tts.is_set()

    def barge_in(self) -> dict[str, Any]:
        """Interrupt active TTS immediately and return to listening."""
        with self._lock:
            was_speaking = self.state == "speaking"
            if was_speaking:
                self._abort_tts.set()
                self.barge_in_count += 1
                self.state = "listening"
            return {"interrupted": was_speaking, "state": self.state, "barge_in_count": self.barge_in_count}

    def feed_audio_frame(self, pcm16: bytes) -> dict[str, Any]:
        """Process one PCM16 mic frame; automatically triggers barge-in if speaking."""
        vad_ev = self.vad.process_frame(pcm16)
        interrupted = False
        if vad_ev in ("speech_start", "speech") and self.state == "speaking":
            interrupted = self.barge_in()["interrupted"]
        elif vad_ev == "speech_start" and self.state == "idle":
            self.state = "listening"
        elif vad_ev == "speech_end" and self.state == "listening":
            self.state = "thinking"
        return {"vad": vad_ev, "interrupted": interrupted, "state": self.state, "lang": self.lang}

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "lang": self.lang,
            "barge_in_count": self.barge_in_count,
            "engines": detect_voice_engines(),
        }
