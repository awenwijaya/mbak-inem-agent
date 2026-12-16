"""Silero VAD (v5, ONNX, CPU) and an utterance segmenter. 16 kHz, 512-sample frames (32 ms)."""
from __future__ import annotations

import numpy as np

SR = 16000
FRAME = 512
_CTX = 64


class SileroVAD:
    def __init__(self, model_path):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self):
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, _CTX), dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        x = frame.reshape(1, -1).astype(np.float32)
        inp = np.concatenate([self._context, x], axis=1)
        out, self._state = self.sess.run(None, {"input": inp, "state": self._state, "sr": np.array(SR, dtype=np.int64)})
        self._context = inp[:, -_CTX:]
        return float(out[0][0])


class Segmenter:
    """Turns a stream of (frame, speech_prob) into complete utterances."""

    def __init__(self, threshold=0.5, min_speech_ms=250, end_silence_ms=700, max_utterance_s=15, preroll_ms=300):
        ms = lambda v: max(1, int(v / 1000 * SR / FRAME))
        self.on, self.off = threshold, max(0.05, threshold - 0.15)
        self.min_frames, self.end_frames = ms(min_speech_ms), ms(end_silence_ms)
        self.max_frames, self.pre_frames = ms(max_utterance_s * 1000), ms(preroll_ms)
        self.reset()

    def reset(self):
        self.pre: list[np.ndarray] = []
        self.buf: list[np.ndarray] = []
        self.in_speech = False
        self.voiced = 0
        self.silence = 0

    def flush(self) -> np.ndarray | None:
        """End the current utterance now and hand it over (instead of throwing it away)."""
        if not self.in_speech:
            self.reset()
            return None
        audio, enough = np.concatenate(self.buf), self.voiced >= self.min_frames
        self.reset()
        return audio if enough else None

    def feed(self, frame: np.ndarray, prob: float) -> np.ndarray | None:
        if not self.in_speech:
            self.pre = (self.pre + [frame])[-self.pre_frames:]
            if prob >= self.on:
                self.in_speech, self.buf, self.voiced, self.silence = True, list(self.pre), 1, 0
            return None
        self.buf.append(frame)
        if prob >= self.off:
            self.voiced += 1
            self.silence = 0
        else:
            self.silence += 1
        if self.silence >= self.end_frames or len(self.buf) >= self.max_frames:
            audio, enough = np.concatenate(self.buf), self.voiced >= self.min_frames
            self.reset()
            return audio if enough else None
        return None
