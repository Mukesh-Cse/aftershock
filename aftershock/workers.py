"""Bounded workers. Each reads the next task and proposes a typed result."""

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


STEPS = ("extract", "eligibility", "allocate", "message")
PASS_SCORE = 80
AWARD = 500
POOL_CAPACITY = 1_000
CASES = {"A-104": "north", "B-207": "south"}
SHARED_CASES = {"A-104": "north", "B-207": "north", "C-318": "south"}
VERIFIED = {"A-104": 68, "B-207": 92, "C-318": 88}
TRANSCRIPTS = {"A-104": "Verified transcript\nScore: 68", "B-207": "Verified transcript\nScore: 92",
               "C-318": "Verified transcript\nScore: 88"}
COMPACT_TRANSCRIPTS = {"A-104": "Score: 68 | A-104", "B-207": "Score: 92 | B-207", "C-318": "Score: 88 | C-318"}
FIXTURES = Path(__file__).parent / "fixtures"
SCORE_PATTERN = re.compile(r"\bScore\s*:\s*(100|[0-9]{1,2})\b", flags=re.IGNORECASE)


@dataclass(frozen=True)
class Task:
    case: str
    tool: str
    epoch: int
    reads: tuple[dict[str, Any], ...]
    compact: bool = False

    def value(self, field: str):
        return next(read["value"] for read in self.reads if read["field"] == field)


@dataclass(frozen=True)
class Extraction:
    score: int
    observed: int
    source: str


def extract_document(case: str, scan: bool, compact: bool = False) -> tuple[int, str]:
    filename = f"{case}-compact.png" if compact else f"{case}.png"
    image = FIXTURES / filename
    tesseract = shutil.which("tesseract") if scan else None
    command = []
    label = ""
    environment = None
    if tesseract:
        command = [tesseract, str(image), "stdout", "--psm", "6"]
        label = "Tesseract OCR"
    elif scan and os.name == "nt":
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = (FIXTURES / "recognize.ps1").read_text(encoding="utf-8")
        command = [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script]
        environment = {**os.environ, "AFTERSHOCK_OCR_IMAGE": str(image)}
        label = "Windows OCR"
    if command:
        try:
            output = subprocess.run(command, text=True, capture_output=True, check=True, timeout=8, env=environment,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            matches = SCORE_PATTERN.findall(output)
            if len(matches) == 1:
                return int(matches[0]), label
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    fixture = (COMPACT_TRANSCRIPTS if compact else TRANSCRIPTS)[case]
    return int(SCORE_PATTERN.search(fixture)[1]), "compact text fixture" if compact else "text fixture"


def evaluate(score: int) -> bool:
    return score >= PASS_SCORE


def offer_status(eligible: bool, reservation: int) -> str:
    return "queued" if eligible and reservation else "none"


def propose(task: Task, injected_score: int | None = None, scan: bool = False):
    if task.tool == "extract":
        observed, source = extract_document(task.case, scan, task.compact)
        score = observed if injected_score is None else injected_score
        return Extraction(score, observed, source)
    if task.tool == "eligibility":
        return evaluate(task.value("score"))
    if task.tool == "allocate":
        return AWARD if task.value("eligible") and task.value("available") >= AWARD else 0
    if task.tool == "message":
        return offer_status(task.value("eligible"), task.value("reservation"))
    raise ValueError(f"Unknown tool {task.tool}")
