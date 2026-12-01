"""共享的 PCM WAV 读取和能量测量。"""

from pathlib import Path
import wave

import numpy as np


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as w:
        n, sw, ch, sr = w.getnframes(), w.getsampwidth(), w.getnchannels(), w.getframerate()
        raw = w.readframes(n)
    if sw == 2:
        a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        a = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sw == 1:
        a = (np.frombuffer(raw, dtype="<u1").astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"不支持的采样位宽 {sw * 8}bit：{path}")
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, sr


def frame_rms(x: np.ndarray, sr: int, win: float = 0.025, hop: float = 0.010) -> np.ndarray:
    n, h = max(1, int(sr * win)), max(1, int(sr * hop))
    if len(x) < n:
        return np.array([float(np.sqrt(np.mean(x ** 2) + 1e-12))])
    frames = np.lib.stride_tricks.sliding_window_view(x, n)[::h]
    return np.sqrt(np.mean(frames.astype(np.float32) ** 2, axis=1) + 1e-12)


def db(x):
    return 20.0 * np.log10(np.maximum(x, 1e-10))


# ---------------- 四项检测 ----------------

def longest_silence(x: np.ndarray, sr: int, thresh_dbfs: float = -45.0) -> tuple[float, float]:
    """返回 (最长静音秒数, 起始秒)。静音 = 帧 RMS 低于 thresh_dbfs。"""
    r = frame_rms(x, sr)
    quiet = db(r) < thresh_dbfs
    best = cur = 0
    best_start = cur_start = 0
    for i, q in enumerate(quiet):
        if q:
            if cur == 0:
                cur_start = i
            cur += 1
            if cur > best:
                best, best_start = cur, cur_start
        else:
            cur = 0
    hop = 0.010
    return best * hop, best_start * hop


def snr_db(x: np.ndarray, sr: int) -> float:
    """语音电平（90 百分位）与噪底（10 百分位）之差。值越大越干净。"""
    r = frame_rms(x, sr)
    if len(r) < 10:
        return 0.0
    speech = float(np.percentile(r, 90))
    noise = float(np.percentile(r, 10))
    return float(db(speech) - db(noise))
