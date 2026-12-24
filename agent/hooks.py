"""Subprocess-based hard enforcement hook runner (PreToolUse / Stop with exit code 2)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT


@dataclass
class HookResult:
    """Result returned by a standalone enforcement hook script."""

    hook: str
    exit_code: int
    blocked: bool
    reason: str
    duration_ms: int


class HookRunner:
    """Executes standalone PreToolUse and Stop policy scripts with exit-code-2 blocking."""

    def __init__(self, hooks_dir: Path | None = None, timeout: float = 5.0) -> None:
        self.hooks_dir = Path(hooks_dir) if hooks_dir else (PROJECT_ROOT / "hooks")
        self.timeout = timeout

    def _run_script(self, script_name: str, payload: dict[str, Any]) -> HookResult:
        script_path = self.hooks_dir / script_name
        if not script_path.is_file():
            return HookResult(
                hook=script_name,
                exit_code=0,
                blocked=False,
                reason="",
                duration_ms=0,
            )

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, str(script_path)],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=self.timeout,
            )
            dur_ms = int((time.perf_counter() - t0) * 1000)
            stderr_msg = (proc.stderr or "").strip()
            if proc.returncode == 2:
                return HookResult(
                    hook=script_name,
                    exit_code=2,
                    blocked=True,
                    reason=stderr_msg or f"{script_name} blocked execution (exit code 2).",
                    duration_ms=dur_ms,
                )
            if proc.returncode != 0:
                return HookResult(
                    hook=script_name,
                    exit_code=proc.returncode,
                    blocked=False,
                    reason=stderr_msg,
                    duration_ms=dur_ms,
                )
            return HookResult(
                hook=script_name,
                exit_code=0,
                blocked=False,
                reason="",
                duration_ms=dur_ms,
            )
        except subprocess.TimeoutExpired:
            dur_ms = int((time.perf_counter() - t0) * 1000)
            return HookResult(
                hook=script_name,
                exit_code=2,
                blocked=True,
                reason=f"{script_name} zaman aşımına uğradı ({self.timeout}s), güvenlik nedeniyle engellendi.",
                duration_ms=dur_ms,
            )

    def run_pre_tool_use(self, tool: str, args: dict[str, Any], step: int, mode: str) -> HookResult:
        return self._run_script(
            "pre_tool_use.py",
            {"tool": tool, "args": args, "step": step, "mode": mode},
        )

    def run_stop_gate(
        self,
        mode: str,
        answer: str,
        is_followup: bool,
        min_answer_chars: int,
        auto_deepen: bool,
    ) -> HookResult:
        return self._run_script(
            "stop_gate.py",
            {
                "mode": mode,
                "answer": answer,
                "is_followup": is_followup,
                "min_answer_chars": min_answer_chars,
                "auto_deepen": auto_deepen,
            },
        )
