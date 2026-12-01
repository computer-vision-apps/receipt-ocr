"""Run the real service with one synthetic OCR regression injected after recognition."""

import os
from pathlib import Path

from backend.app import create_app
from backend.pipeline import Pipeline

ROOT = Path(__file__).resolve().parent.parent
PROFILE = Path(os.environ["RECEIPT_BROWSER_PROFILE"])
SAMPLE = ROOT / "evaluation" / "images" / "grocer-01.jpg"


class AcceptancePipeline(Pipeline):
    async def run(self, raw, *, corrected=True, corners=None):
        result = await super().run(raw, corrected=corrected, corners=corners)
        if raw == SAMPLE.read_bytes():
            matched = [token for token in result["tokens"] if token["text"] == "8.64"]
            if len(matched) != 1:
                raise RuntimeError("Expected the real OCR baseline to read 8.64 once")
            matched[0]["text"] = "8.84"
        return result


app = create_app(PROFILE, AcceptancePipeline(PROFILE / "scratch"))
