"""Standalone Stop quality-gate hook.

Contract:
  - Input (stdin JSON): {
        "mode": str,
        "answer": str,
        "is_followup": bool,
        "min_answer_chars": int,
        "auto_deepen": bool
    }
  - Pass  (exit 0)    : {"decision": "pass"} on stdout
  - Block (exit 2)    : instructive quality-gate feedback on stderr
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        sys.stderr.write(f"Stop hook invalid JSON input: {exc}\n")
        return 2

    answer = str(payload.get("answer") or "").strip()
    is_followup = bool(payload.get("is_followup", False))
    auto_deepen = bool(payload.get("auto_deepen", True))
    try:
        min_chars = int(payload.get("min_answer_chars", 550))
    except (TypeError, ValueError):
        min_chars = 550

    if not answer:
        sys.stderr.write("Stop gate blocked: answer is empty. Regenerate a complete response.\n")
        return 2

    if auto_deepen and not is_followup and len(answer) < min_chars:
        sys.stderr.write(
            f"Stop gate blocked: draft length ({len(answer)} chars) is below minimum depth threshold "
            f"({min_chars} chars). Run deepening synthesis pass before completion.\n"
        )
        return 2

    sys.stdout.write(json.dumps({"decision": "pass", "chars": len(answer)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
