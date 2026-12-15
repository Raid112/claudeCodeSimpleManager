"""Ditado do composer: grava o microfone no Python (sem depender da permissão de mic do
WebView2) e transcreve local com faster-whisper.

Bridge.dictation_start() abre o stream e já aquece o modelo numa thread; dictation_stop()
fecha, transcreve e devolve o texto. config.json -> "dictation": {"model": "small",
"language": "pt"}; "large-v3-turbo" é melhor em pt (baixa ~1.6 GB no primeiro uso).
"""
from __future__ import annotations

import threading
import time

from terminal import ui_log

RATE = 16000
MAX_SECONDS = 300
# vocabulário de dev em inglês no meio do português: ajuda o whisper a não escrever "púlar request"
PROMPT = "Claude, pull request, commit, push, deploy, branch, master, merge, bug, task, Jira, Teams, staging."

_model = None
_model_name = None
_model_lock = threading.Lock()


def _cuda_dlls() -> None:
    """O ctranslate2 acha o CUDA mas não o cublas64_12.dll: o torch cu12 instalado traz um."""
    try:
        import importlib.util
        import os
        spec = importlib.util.find_spec("torch")
        if spec and spec.origin:
            lib = os.path.join(os.path.dirname(spec.origin), "lib")
            if os.path.isdir(lib):
                # carrega pelo caminho: o LoadLibrary por nome do ctranslate2 acha o já carregado,
                # sem mexer no PATH que as abas abertas depois herdariam
                import ctypes
                import glob
                for pat in ("cublasLt64_*.dll", "cublas64_*.dll", "cudnn64_*.dll"):
                    for dll in glob.glob(os.path.join(lib, pat)):
                        ctypes.WinDLL(dll)
    except Exception:
        pass


def _load_model(name: str, cpu: bool = False):
    global _model, _model_name
    with _model_lock:
        if _model is not None and _model_name == (name, cpu):
            return _model
        from faster_whisper import WhisperModel
        if cpu:
            _model = WhisperModel(name, device="cpu", compute_type="int8")
            _model_name = (name, cpu)
            return _model
        _cuda_dlls()
        try:
            _model = WhisperModel(name, device="cuda", compute_type="float16")
        except Exception as exc:  # sem CUDA/cuDNN: CPU int8 (mais lento, funciona)
            ui_log.log("dictation.cuda.failed", src="py", error=repr(exc)[:200])
            _model = WhisperModel(name, device="cpu", compute_type="int8")
        _model_name = (name, cpu)
        return _model


def transcribe(audio, name: str, language: str) -> str:
    """CUDA primeiro; se a GPU falhar no meio (DLL do cuBLAS/cuDNN), refaz na CPU."""
    for cpu in (False, True):
        try:
            model = _load_model(name, cpu=cpu)
            segments, _info = model.transcribe(audio, language=language, vad_filter=True, beam_size=5,
                                               initial_prompt=PROMPT)
            return " ".join(s.text.strip() for s in segments).strip()
        except RuntimeError as exc:
            if cpu:
                raise
            ui_log.log("dictation.gpu.failed", src="py", error=repr(exc)[:200])
    return ""


class Dictation:
    def __init__(self, model: str = "small", language: str = "pt"):
        self.model_name = model or "small"
        self.language = language or "pt"
        self._stream = None
        self._chunks = []
        self._rate = RATE
        self._started = 0.0
        self._lock = threading.Lock()

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self) -> dict:
        import sounddevice as sd
        with self._lock:
            if self._stream is not None:
                return {"ok": True, "already": True}
            self._chunks = []

            def cb(indata, frames, t, status):
                if time.monotonic() - self._started < MAX_SECONDS:
                    self._chunks.append(indata[:, 0].copy())

            try:
                stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", callback=cb)
                self._rate = RATE
            except Exception:
                rate = int(sd.query_devices(kind="input")["default_samplerate"])
                stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32", callback=cb)
                self._rate = rate
            self._started = time.monotonic()
            stream.start()
            self._stream = stream
        threading.Thread(target=self._warm, daemon=True).start()
        return {"ok": True}

    def _warm(self):
        try:
            _load_model(self.model_name)
        except Exception as exc:
            ui_log.log("dictation.model.failed", src="py", error=repr(exc)[:300])

    def cancel(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
            self._chunks = []
        if stream is not None:
            stream.stop()
            stream.close()

    def stop(self) -> dict:
        import numpy as np
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is None:
            return {"text": "", "error": "não estava gravando"}
        stream.stop()
        stream.close()
        audio = np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype="float32")
        self._chunks = []
        secs = len(audio) / float(self._rate or RATE)
        if secs < 0.3:
            return {"text": "", "seconds": round(secs, 1)}
        if self._rate != RATE:
            n = int(len(audio) * RATE / self._rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype("float32")
        t0 = time.monotonic()
        text = transcribe(audio, self.model_name, self.language)
        ui_log.log("dictation.done", src="py", seconds=round(secs, 1), took=round(time.monotonic() - t0, 2),
                   model=self.model_name, chars=len(text))
        return {"text": text, "seconds": round(secs, 1)}
