"""Own one replaceable native ASR process so its failure cannot exit the host."""
from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from common.paths import PROJECT_ROOT


logger = logging.getLogger(__name__)
MAX_RECORDING_SECONDS = 30
MAX_RECORDING_BYTES = MAX_RECORDING_SECONDS * 16000 * 2
WORKER_ERRORS = (OSError, RuntimeError, ValueError, KeyError)


class IsolatedWhisperEngine:
    def __init__(self, model_size="small", device="cpu", compute_type="int8", *,
                 timeout=20.0, startup_timeout=60.0, command=None, cuda_library_dir=None):
        self.model_size = model_size
        self._cuda_library_dir = Path(cuda_library_dir) if cuda_library_dir else None
        self._fallback_to_cpu = (
            device == "auto" and self._cuda_library_dir is not None
            and all((self._cuda_library_dir / dll).is_file()
                    for dll in ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"))
        )
        self.device = ("cuda" if self._fallback_to_cpu else "cpu") if device == "auto" else device
        self._cpu_compute_type = compute_type
        self.compute_type = "int8_float32" if self._fallback_to_cpu else compute_type
        self.timeout, self.startup_timeout = timeout, startup_timeout
        self.command = command
        self._process = None
        self._lock = threading.RLock()
        self._messages = None

    @property
    def engine_name(self):
        return f"FasterWhisper ({self.model_size}, isolated, {self.device})"

    def _receive(self, timeout):
        try:
            line = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise RuntimeError("ASR worker timed out") from exc
        if line is None:
            raise RuntimeError("ASR worker exited before returning a result")
        result = json.loads(line)
        if not isinstance(result, dict):
            raise RuntimeError('ASR worker returned an invalid message')
        if result.get('error'):
            raise RuntimeError('ASR worker failed: ' + result['error'])
        return result

    def _start(self):
        if self._process is not None and self._process.poll() is None:
            return
        self._stop()
        command = self.command or [sys.executable, '-u', '-X', 'faulthandler', '-m',
            'audio.asr.whisper_worker', '--model', self.model_size, '--device', self.device,
            '--compute-type', self.compute_type]
        env = dict(os.environ, OMP_NUM_THREADS='4', OPENBLAS_NUM_THREADS='2',
                   PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        if self.device == "cuda" and self._cuda_library_dir is not None:
            env["PATH"] = str(self._cuda_library_dir) + os.pathsep + env.get("PATH", "")
        self._process = subprocess.Popen(command, cwd=str(PROJECT_ROOT), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self._messages = queue.Queue()
        messages, stream = self._messages, self._process.stdout

        def read_lines():
            try:
                for line in stream:
                    messages.put(line)
            except (OSError, ValueError):
                pass  # Closing an owned failed worker can close this pipe.
            finally:
                messages.put(None)
        threading.Thread(target=read_lines, daemon=True, name='asr-worker-output').start()
        if not self._receive(self.startup_timeout).get('ready'):
            raise RuntimeError('ASR worker did not become ready')

    def _stop(self):
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()

    def _run(self, operation, *args):
        with self._lock:
            while True:
                try:
                    return operation(*args)
                except WORKER_ERRORS as exc:
                    self._stop()
                    if not self._fallback_to_cpu:
                        raise
                    logger.warning("CUDA ASR failed, switching this host to CPU: %s", exc)
                    self._fallback_to_cpu = False
                    self.device = "cpu"
                    self.compute_type = self._cpu_compute_type

    def preload(self):
        self._run(self._start)

    def _transcribe(self, pcm):
        self._start()
        request = json.dumps({'pcm': base64.b64encode(pcm).decode('ascii')}) + '\n'
        self._process.stdin.write(request.encode('utf-8'))
        self._process.stdin.flush()
        return self._receive(self.timeout)['text']

    def transcribe_pcm(self, pcm: bytes, sample_rate=16000):
        if sample_rate != 16000 or not pcm or len(pcm) % 2:
            raise ValueError('ASR expects complete 16000 Hz signed 16-bit PCM')
        if len(pcm) > MAX_RECORDING_BYTES:
            raise ValueError(f'ASR recording exceeds the {MAX_RECORDING_SECONDS} second device limit')
        try:
            return self._run(self._transcribe, pcm)
        except WORKER_ERRORS as exc:
            raise RuntimeError('语音识别暂时失败，请再说一次：' + str(exc)) from exc

    def close(self):
        with self._lock:
            self._stop()
