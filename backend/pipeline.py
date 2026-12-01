"""Run separate local decoder and OCR workers with bounded pipes and deadlines."""

import asyncio
import base64
import contextlib
import csv
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MAX_TOKENS = 1800
OCR_VERSION = "Tesseract.js 7.0.0 / eng 4.0.0_best_int / OEM 1 / PSM 6"


class PipelineError(Exception):
    pass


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
            writer.write(data[offset:offset + 65536])
            await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        writer.close()


async def run_worker(command, data, *, cwd, timeout, limit, stage):
    python_path = os.pathsep.join(part for part in (str(ROOT), os.environ.get("PYTHONPATH", "")) if part)
    env = dict(os.environ, PYTHONPATH=python_path,
               OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    env.pop("NODE_OPTIONS", None)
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
    tasks = [asyncio.create_task(send(proc.stdin, data)),
             asyncio.create_task(collect(proc.stdout, limit, f"{stage}_output_limit"))]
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


def parse_tsv(raw, page_index, size):
    tokens: list[dict[str, Any]] = []
    # Tesseract.js returns positional TSV rows without the command-line header.
    columns = ("level", "page_num", "block_num", "par_num", "line_num", "word_num",
               "left", "top", "width", "height", "conf", "text")
    for row in csv.DictReader(StringIO(raw.decode("utf-8", errors="replace")), fieldnames=columns,
                              delimiter="\t", quoting=csv.QUOTE_NONE):
        if row.get("level") != "5" or not (row.get("text") or "").strip():
            continue
        try:
            x, y, width, height = (int(row[key]) for key in ("left", "top", "width", "height"))
            confidence = float(row["conf"])
            line = [int(row[key]) for key in ("block_num", "par_num", "line_num")]
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= x < x + width <= size[0] and 0 <= y < y + height <= size[1] and 0 <= confidence <= 100):
            continue
        if len(tokens) == MAX_TOKENS:
            raise PipelineError("ocr_output_limit")
        tokens.append({"id": f"p{page_index}t{len(tokens)}", "page": page_index, "line": line,
                       "text": row["text"].strip()[:160], "box": [x, y, width, height],
                       "confidence": round(confidence, 1)})
    return tokens


@dataclass(frozen=True)
class Pipeline:
    scratch: Path
    ocr_timeout: float = 10.0
    media_timeout: float = 10.0
    node: str = shutil.which("node") or "node"

    async def run(self, raw, *, corrected=True):
        self.scratch.mkdir(parents=True, exist_ok=True)
        started = perf_counter()
        with TemporaryDirectory(prefix="receipt-", dir=self.scratch) as cwd:
            command = [sys.executable, "-m", "backend.media"]
            if not corrected:
                command.append("--raw")
            media = await run_worker(command, raw, cwd=cwd, timeout=self.media_timeout,
                                     limit=40 * 1024 * 1024, stage="media")
            decoded = json.loads(media)
            if "error" in decoded:
                raise PipelineError(decoded["error"])
            pages, tokens = [], []
            for index, page in enumerate(decoded["pages"]):
                image = base64.b64decode(page["corrected"]["data"])
                output = await run_worker([self.node, str(ROOT / "backend/ocr.mjs")], image, cwd=cwd,
                                          timeout=self.ocr_timeout, limit=384 * 1024, stage="ocr")
                tokens.extend(parse_tsv(output, index, page["corrected"]["size"]))
                pages.append(page)
        return {"pages": pages, "tokens": tokens, "latencyMs": round((perf_counter() - started) * 1000, 1)}
