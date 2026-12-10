"""Zero-screenshot evaluation benchmark comparing UIA JSON tokens vs. VLM baselines."""

from __future__ import annotations

import ctypes
import json
import math
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.privacy_router import PrivacyTier, classify_context
from core.uia_reader import read_window_context


@dataclass
class BenchmarkCaseResult:
    name: str
    expected_tier: str
    actual_tier: str
    routing_correct: bool
    uia_latency_ms: float
    uia_json_chars: int
    uia_tokens_est: int
    vlm_gemini_tokens_est: int
    vlm_openai_tokens_est: int
    token_reduction_vs_gemini_pct: float
    token_reduction_vs_openai_pct: float


def estimate_text_tokens(text: str) -> int:
    """Standard ~4 chars/token approximation for JSON/text prompts."""
    return max(1, math.ceil(len(text) / 4))


def estimate_vlm_tokens_gemini(width: int, height: int) -> int:
    """Gemini image-token formula: 258 tokens per 768x768 tile (min 258)."""
    w = max(1, width)
    h = max(1, height)
    tiles_w = max(1, math.ceil(w / 768))
    tiles_h = max(1, math.ceil(h / 768))
    return tiles_w * tiles_h * 258


def estimate_vlm_tokens_openai(width: int, height: int) -> int:
    """OpenAI high-detail image-token formula: 85 base + 170 per 512x512 tile."""
    w = max(1, width)
    h = max(1, height)
    # Scale longest side <= 2048, shortest side <= 768
    scale = min(2048 / max(w, h), 1.0)
    sw, sh = w * scale, h * scale
    if min(sw, sh) > 768:
        scale2 = 768 / min(sw, sh)
        sw, sh = sw * scale2, sh * scale2
    tiles = math.ceil(sw / 512) * math.ceil(sh / 512)
    return 85 + (170 * tiles)


def _find_hwnd_by_title(title: str, timeout: float = 8.0) -> int | None:
    user32 = ctypes.windll.user32
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = user32.FindWindowW(None, title)
        if hwnd and user32.IsWindowVisible(hwnd):
            return int(hwnd)
        time.sleep(0.15)
    return None


def _run_live_uia_case(name: str, title: str, expected_tier: PrivacyTier, args: list[str]) -> BenchmarkCaseResult:
    proc = subprocess.Popen(args)
    hwnd = None
    try:
        hwnd = _find_hwnd_by_title(title)
        t0 = time.perf_counter()
        ctx = read_window_context(hwnd=hwnd) if hwnd else None
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if ctx is None:
            raise RuntimeError(f"Could not locate window for benchmark case: {name}")

        json_str = json.dumps(ctx.to_compact_dict(), ensure_ascii=False)
        uia_tokens = estimate_text_tokens(json_str)
        rect = ctx.bounding_rect
        width = max(800, rect.get("right", 1920) - rect.get("left", 0))
        height = max(600, rect.get("bottom", 1080) - rect.get("top", 0))

        # Compare against 1080p desktop/window VLM baseline
        gem_tokens = estimate_vlm_tokens_gemini(max(width, 1280), max(height, 720))
        oai_tokens = estimate_vlm_tokens_openai(max(width, 1280), max(height, 720))

        actual_tier = ctx.routing.tier if ctx.routing else PrivacyTier.TIER_3_GENERAL
        return BenchmarkCaseResult(
            name=name,
            expected_tier=expected_tier.value,
            actual_tier=actual_tier.value,
            routing_correct=(actual_tier == expected_tier),
            uia_latency_ms=round(elapsed_ms, 2),
            uia_json_chars=len(json_str),
            uia_tokens_est=uia_tokens,
            vlm_gemini_tokens_est=gem_tokens,
            vlm_openai_tokens_est=oai_tokens,
            token_reduction_vs_gemini_pct=round((1 - uia_tokens / gem_tokens) * 100, 1),
            token_reduction_vs_openai_pct=round((1 - uia_tokens / oai_tokens) * 100, 1),
        )
    finally:
        if hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        proc.terminate()
        proc.wait(timeout=5)


def run_all_benchmarks() -> dict[str, object]:
    """Run fixed multi-app zero-screenshot benchmarks and return summary metrics."""
    results: list[BenchmarkCaseResult] = []
    fixture = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "sample_pyqt_window.py"

    # 1. Live PyQt6 UIA Form + Password Redaction (Tier 3 General)
    results.append(
        _run_live_uia_case(
            "PyQt6 Form (Password Redacted)",
            "Benchmark Form Window",
            PrivacyTier.TIER_3_GENERAL,
            [sys.executable, str(fixture), "Benchmark Form Window"],
        )
    )

    # 2. Live PyQt6 Tier 1 Password Manager Mockup (Tier 1 Blocked)
    results.append(
        _run_live_uia_case(
            "Bitwarden Password Manager Mockup",
            "Bitwarden Password Manager",
            PrivacyTier.TIER_1_BLOCKED,
            [sys.executable, str(fixture), "Bitwarden Password Manager"],
        )
    )

    # 3. Live Notepad Document (Tier 3 General)
    with tempfile.TemporaryDirectory() as tmp:
        note = Path(tmp) / "bench_note.txt"
        note.write_text("Quarterly engineering architecture notes.", encoding="utf-8")
        proc = subprocess.Popen(["notepad.exe", str(note)])
        hwnd = None
        try:
            hwnd = _find_hwnd_by_title("bench_note.txt - Notepad") or _find_hwnd_by_title("bench_note - Notepad")
            if hwnd:
                t0 = time.perf_counter()
                ctx = read_window_context(hwnd=hwnd)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                json_str = json.dumps(ctx.to_compact_dict(), ensure_ascii=False)
                uia_tok = estimate_text_tokens(json_str)
                gem_tok = estimate_vlm_tokens_gemini(1920, 1080)
                oai_tok = estimate_vlm_tokens_openai(1920, 1080)
                actual = ctx.routing.tier if ctx.routing else PrivacyTier.TIER_3_GENERAL
                results.append(
                    BenchmarkCaseResult(
                        name="Notepad Document",
                        expected_tier=PrivacyTier.TIER_3_GENERAL.value,
                        actual_tier=actual.value,
                        routing_correct=(actual == PrivacyTier.TIER_3_GENERAL),
                        uia_latency_ms=round(elapsed_ms, 2),
                        uia_json_chars=len(json_str),
                        uia_tokens_est=uia_tok,
                        vlm_gemini_tokens_est=gem_tok,
                        vlm_openai_tokens_est=oai_tok,
                        token_reduction_vs_gemini_pct=round((1 - uia_tok / gem_tok) * 100, 1),
                        token_reduction_vs_openai_pct=round((1 - uia_tok / oai_tok) * 100, 1),
                    )
                )
        finally:
            if hwnd:
                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
            proc.terminate()
            proc.wait(timeout=5)

    # 4. Deterministic Routing Cases (Private Messaging, Banking, Research Paper, Error Dialog)
    synthetic_cases = [
        ("Private Messaging (WhatsApp)", "WhatsApp.exe", "WhatsApp", "Meet at 5pm, call 555-123-4567", PrivacyTier.TIER_2_PRIVATE),
        ("Private Email (Gmail)", "msedge.exe", "Inbox - Gmail", "Invoice attached from bob@corp.com", PrivacyTier.TIER_2_PRIVATE),
        ("Banking Portal (HDFC)", "chrome.exe", "HDFC NetBanking", "Account Login", PrivacyTier.TIER_1_BLOCKED),
        ("Research Paper (arXiv)", "msedge.exe", "Attention Is All You Need", "Transformer architecture", PrivacyTier.TIER_3_GENERAL),
        ("Windows Error Dialog", "explorer.exe", "Error 0x80070005", "Access is denied.", PrivacyTier.TIER_3_GENERAL),
    ]
    for name, proc_name, title, text, expected in synthetic_cases:
        t0 = time.perf_counter()
        dec = classify_context(proc_name, title, text)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        payload = json.dumps({"process": proc_name, "title": title, "text": "" if not dec.allow_read else text})
        uia_tok = estimate_text_tokens(payload)
        gem_tok = estimate_vlm_tokens_gemini(1920, 1080)
        oai_tok = estimate_vlm_tokens_openai(1920, 1080)
        results.append(
            BenchmarkCaseResult(
                name=name,
                expected_tier=expected.value,
                actual_tier=dec.tier.value,
                routing_correct=(dec.tier == expected),
                uia_latency_ms=round(elapsed_ms, 2),
                uia_json_chars=len(payload),
                uia_tokens_est=uia_tok,
                vlm_gemini_tokens_est=gem_tok,
                vlm_openai_tokens_est=oai_tok,
                token_reduction_vs_gemini_pct=round((1 - uia_tok / gem_tok) * 100, 1),
                token_reduction_vs_openai_pct=round((1 - uia_tok / oai_tok) * 100, 1),
            )
        )

    avg_red_gem = round(sum(r.token_reduction_vs_gemini_pct for r in results) / len(results), 1)
    avg_red_oai = round(sum(r.token_reduction_vs_openai_pct for r in results) / len(results), 1)
    routing_acc = round(sum(1 for r in results if r.routing_correct) / len(results) * 100, 1)

    return {
        "total_cases": len(results),
        "routing_accuracy_pct": routing_acc,
        "cloud_leakage_pct": 0.0 if routing_acc == 100.0 else 100.0 - routing_acc,
        "avg_token_reduction_vs_gemini_pct": avg_red_gem,
        "avg_token_reduction_vs_openai_pct": avg_red_oai,
        "cases": [asdict(r) for r in results],
    }


if __name__ == "__main__":
    summary = run_all_benchmarks()
    print(json.dumps(summary, indent=2))
