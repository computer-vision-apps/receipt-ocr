"""Run isolated media decoding and in-process bounded OCR with deadlines."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter
from typing import Any
from weakref import WeakKeyDictionary

import cv2
import numpy as np

from backend.ocr.base import MAX_TOKENS, OcrEngine, OcrEngineError
from backend.ocr.doctr_engine import default_ocr_engine

ROOT = Path(__file__).resolve().parent.parent
OCR_VERSION = default_ocr_engine().version
_OCR_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="receipt-ocr")
_OCR_SEMAPHORES: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


def _get_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _OCR_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(1)
        _OCR_SEMAPHORES[loop] = sem
    return sem


class PipelineError(Exception):
    pass


class OcrStartup:
    """One fixed, offline sample pass in the serving worker, with observable progress."""

    def __init__(self, engine: OcrEngine, *, deadline: float = 60.0) -> None:
        self.engine = engine
        self.deadline = deadline
        self._started = 0.0
        self._work: asyncio.Future[None] | None = None

    def start(self) -> None:
        if self.status() in {"warming_up", "warmup_timeout", "ready"}:
            return
        self._started = monotonic()
        self._work = asyncio.get_running_loop().run_in_executor(_OCR_EXECUTOR, self._warm_sample)

    def _warm_sample(self) -> None:
        image = cv2.imread(str(ROOT / "evaluation" / "images" / "grocer-01.jpg"), cv2.IMREAD_COLOR)
        if image is None:
            raise PipelineError("warmup_failed")
        self.engine.recognize_page(image)

    def status(self) -> str:
        if self._work is None:
            return "warmup_required"
        if not self._work.done():
            return "warming_up" if monotonic() - self._started < self.deadline else "warmup_timeout"
        return "ready" if self._work.exception() is None else "warmup_failed"

    async def close(self) -> None:
        if self._work is not None:
            # Native inference cannot be interrupted safely. Keep ownership through shutdown.
            await asyncio.gather(asyncio.shield(self._work), return_exceptions=True)
            self._work = None


async def run_ocr[T](work: Callable[[], T], timeout: float) -> T:
    sem = _get_semaphore()
    async with asyncio.timeout(timeout):
        await sem.acquire()
        future = asyncio.get_running_loop().run_in_executor(_OCR_EXECUTOR, work)

        def release(done: asyncio.Future[T]) -> None:
            sem.release()
            done.exception()  # Consume late native errors even when the request has timed out.

        future.add_done_callback(release)
        return await asyncio.shield(future)


async def collect(reader, limit, code):
    result = bytearray()
    while chunk := await reader.read(65536):
        if len(result) + len(chunk) > limit:
            raise PipelineError(code)
        result.extend(chunk)
    return bytes(result)


async def send(writer, data):
    try:
        for offset in range(0, len(data), 65536):
            writer.write(data[offset : offset + 65536])
            await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        writer.close()


async def run_worker(command, data, *, cwd, timeout, limit, stage):
    python_path = os.pathsep.join(part for part in (str(ROOT), os.environ.get("PYTHONPATH", "")) if part)
    env = dict(
        os.environ,
        PYTHONPATH=python_path,
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=cwd,
            creationflags=creationflags,
        )
    except OSError:
        raise PipelineError(f"{stage}_unavailable") from None
    assert proc.stdin is not None and proc.stdout is not None
    tasks = [
        asyncio.create_task(send(proc.stdin, data)),
        asyncio.create_task(collect(proc.stdout, limit, f"{stage}_output_limit")),
    ]
    try:
        async with asyncio.timeout(timeout):
            _, output = await asyncio.gather(*tasks)
            if await proc.wait():
                raise PipelineError(f"{stage}_failed")
            return output
    except TimeoutError:
        raise PipelineError(f"{stage}_timeout") from None
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        while await proc.stdout.read(65536):
            pass
        await proc.wait()


@dataclass(frozen=True)
class Pipeline:
    scratch: Path
    ocr_timeout: float = 20.0
    media_timeout: float = 10.0
    engine: OcrEngine = field(default_factory=default_ocr_engine)

    async def recognize_png(self, png_bytes: bytes, page_index: int) -> list[dict[str, Any]]:
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None:
            raise PipelineError("corrupt_input")
        try:
            tokens = await run_ocr(lambda: self.engine.recognize_page(image, page_index=page_index), self.ocr_timeout)
        except TimeoutError:
            raise PipelineError("ocr_timeout") from None
        except OcrEngineError as exc:
            raise PipelineError(str(exc)) from None
        if len(tokens) > MAX_TOKENS:
            raise PipelineError("ocr_output_limit")
        return tokens

    async def run(
        self,
        raw: bytes,
        *,
        corrected: bool = True,
        corners: list[list[float]] | None = None,
    ) -> dict[str, Any]:
        self.scratch.mkdir(parents=True, exist_ok=True)
        started = perf_counter()
        with TemporaryDirectory(prefix="receipt-", dir=self.scratch) as cwd:
            command = [sys.executable, "-m", "backend.media"]
            if not corrected:
                command.append("--raw")
            if corners is not None:
                command.extend(["--corners", json.dumps(corners)])
            media = await run_worker(
                command,
                raw,
                cwd=cwd,
                timeout=self.media_timeout,
                limit=40 * 1024 * 1024,
                stage="media",
            )
            decoded = json.loads(media)
            if "error" in decoded:
                raise PipelineError(decoded["error"])
            pages, tokens = [], []
            for index, page in enumerate(decoded["pages"]):
                image_bytes = base64.b64decode(page["corrected"]["data"])
                tokens.extend(await self.recognize_png(image_bytes, index))
                pages.append(page)
        return {
            "pages": pages,
            "tokens": tokens,
            "ocrEngine": self.engine.version,
            "latencyMs": round((perf_counter() - started) * 1000, 1),
        }
