"""Phase E3 Duplex Voice tests: PCM energy VAD, speech/silence transitions, barge-in interruption,
Hinglish support, and honest engine detection.
"""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.duplex_voice import DuplexVoiceSession, EnergyVAD, detect_voice_engines, pcm16_rms


def _make_pcm(amplitude: int, samples: int = 160) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


class TestPhaseEVoice(unittest.TestCase):
    def test_vad_speech_silence_and_barge_in(self) -> None:
        silence = _make_pcm(10)
        speech = _make_pcm(6000)
        self.assertLess(pcm16_rms(silence), 0.01)
        self.assertGreater(pcm16_rms(speech), 0.1)

        vad = EnergyVAD(threshold=0.05, hangover_frames=2)
        self.assertEqual(vad.process_frame(silence), "silence")
        self.assertEqual(vad.process_frame(speech), "speech_start")
        self.assertEqual(vad.process_frame(speech), "speech")
        self.assertEqual(vad.process_frame(silence), "speech")  # hangover
        self.assertEqual(vad.process_frame(silence), "speech_end")

        sess = DuplexVoiceSession(lang="hi-IN")
        sess.start_speaking()
        self.assertEqual(sess.state, "speaking")
        self.assertFalse(sess.should_abort_tts())

        # Owner speaks mid-response -> immediate barge-in!
        ev = sess.feed_audio_frame(speech)
        self.assertTrue(ev["interrupted"])
        self.assertTrue(sess.should_abort_tts())
        self.assertEqual(ev["state"], "listening")
        self.assertEqual(ev["lang"], "hi-IN")
        self.assertEqual(sess.barge_in_count, 1)

        eng = detect_voice_engines()
        self.assertTrue(eng["hinglish_supported"])
        self.assertIn("stt_engine", eng)
        self.assertIn("tts_engine", eng)


if __name__ == "__main__":
    unittest.main()
