"""Paired comparison on the frozen synthetic receipt manifest."""

import argparse
import asyncio
import hashlib
import json
import platform
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles

from backend.domain import proposal, token_lines
from backend.pipeline import OCR_VERSION, Pipeline, PipelineError

ROOT = Path(__file__).resolve().parent
KEYS = ("merchant", "date", "tax", "discount", "total", "items")


def distance(reference, prediction):
    row = list(range(len(prediction) + 1))
    for left_index, left in enumerate(reference, 1):
        next_row = [left_index]
        for right_index, right in enumerate(prediction, 1):
            next_row.append(min(next_row[-1] + 1, row[right_index] + 1,
                                row[right_index - 1] + (left != right)))
        row = next_row
    return row[-1]


def observe(fixture, result, elapsed):
    expect = " ".join(fixture["expectedText"].split())
    tokens = result["tokens"] if result else []
    recognized = " ".join(" ".join(token["text"] for token in line) for line in token_lines(tokens))
    recognized = " ".join(recognized.split())
    values = proposal(tokens, fixture["locale"])["values"]
    fields = {}
    for key in KEYS:
        truth, actual = fixture["fields"][key], values[key]
        expected = truth is not None
        present = actual is not None and actual != []
        exact = truth == actual
        fields[key] = {"exact": exact, "tp": expected and present and exact,
                       "fp": present and not exact, "fn": expected and not exact}
    return {
        "id": fixture["id"],
        "split": fixture["split"],
        "template": fixture["template"],
        "condition": fixture["condition"],
        "charEdits": distance(expect, recognized), "chars": len(expect),
        "wordEdits": distance(expect.split(), recognized.split()), "words": len(expect.split()),
        "fields": fields, "latencyMs": result["latencyMs"] if result else elapsed,
        "quadDetected": bool(result and result["pages"][0]["geometry"].get("quadDetected")),
        "recognizedText": recognized, "predictedFields": values,
    }


def ratio(a, b):
    return round(a / b, 4) if b else None


def summary(rows):
    timings = [row["latencyMs"] for row in rows]
    fields = [metrics for row in rows for metrics in row["fields"].values()]
    total = {key: sum(field[key] for field in fields) for key in ("exact", "tp", "fp", "fn")}
    return {
        "receipts": len(rows),  "failures": sum("failure" in row for row in rows), "skipped": 0,
        "emptyOcr": sum(not row["recognizedText"] for row in rows),
        "cer": ratio(sum(r["charEdits"] for r in rows), sum(r["chars"] for r in rows)),
        "wer": ratio(sum(r["wordEdits"] for r in rows), sum(r["words"] for r in rows)),
        "fieldExact": ratio(total["exact"], len(fields)),
        "fieldExactByKey": {key: ratio(sum(row["fields"][key]["exact"] for row in rows), len(rows)) for key in KEYS},
        "fieldPrecision": ratio(total["tp"], total["tp"] + total["fp"]),
        "fieldRecall": ratio(total["tp"], total["tp"] + total["fn"]),
        "medianMs": round(median(timings), 1),
        "p95Ms": round(quantiles(timings, n=20, method="inclusive")[18], 1) if len(timings) > 1 else timings[0],
        "receiptsPerSecond": round(len(rows) * 1000 / sum(timings), 2),
        "quadrilaterals": sum(row["quadDetected"] for row in rows),
    }


async def compare(args):
    from time import perf_counter

    manifest_bytes = (ROOT / "manifest.json").read_bytes()
    fixtures = json.loads(manifest_bytes)["fixtures"]
    pipeline = Pipeline(ROOT.parent / ".local" / "evaluation" / "scratch")
    groups = defaultdict(list)
    records = []
    for index, fixture in enumerate(fixtures):
        if args.split != "all" and args.split != fixture["split"]:
            continue
        raw = (ROOT / fixture["path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != fixture["sha256"]:
            raise ValueError(f"Fixture checksum changed: {fixture['id']}")
        for corrected in ((False, True) if index % 2 == 0 else (True, False)):
            method = "corrected" if corrected else "raw"
            started = perf_counter()
            failure = None
            try:
                result = await pipeline.run(raw, corrected=corrected)
            except PipelineError as exc:
                result, failure = None, str(exc)
            row = observe(fixture, result, round(1000 * (perf_counter() - started), 1))
            row["method"] = method
            if failure:
                row["failure"] = failure
            records.append(row)
            groups[f"{fixture['split']}/{method}"].append(row)
            groups[f"{fixture['split']}/{fixture['template']}/{method}"].append(row)
        print(f"Compared {fixture['id']}", flush=True)
    data = {
        "datasetSha256": hashlib.sha256(manifest_bytes).hexdigest(), "split": args.split, "engine": OCR_VERSION,
        "platform": platform.system(), "python": platform.python_version(), "cpu": args.cpu,
        "config": "CPU sequential, fresh decoder and OCR process per observation, alternating method order, PSM 6",
        "normalization": (
            "Collapse whitespace only. CER and WER are micro-averaged edit distance; field types are exact."
        ),
        "sourceHashes": {
            name: hashlib.sha256((ROOT.parent / name).read_bytes()).hexdigest()
            for name in (
                "backend/geometry.py", "backend/media.py", "backend/domain.py",
                "backend/ocr/doctr_engine.py", "backend/pipeline.py", "package-lock.json",
                "backend/requirements.lock.txt", "evaluation/compare.py",
            )
        },
        "summary": {key: summary(rows) for key, rows in sorted(groups.items())},
        "observations": records,
    }
    args.output.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "evaluation", "all"), default="all")
    parser.add_argument("--cpu", default=platform.processor())
    parser.add_argument("--output", type=Path, default=ROOT / "results.json")
    asyncio.run(compare(parser.parse_args()))


if __name__ == "__main__":
    main()
