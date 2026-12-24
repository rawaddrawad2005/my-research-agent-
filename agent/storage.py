"""SQLite tabanli rapor ve konusma oturumu kalici depolama katmani."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _slugify(text: str, max_len: int = 48) -> str:
    turkish_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    cleaned = text.translate(turkish_map).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    if not cleaned:
        return "rapor"
    return cleaned[:max_len].strip("-") or "rapor"


class ResearchStorage:
    """Raporlari hem SQLite veritabaninda hem de Markdown dosyalarinda saklar."""

    def __init__(self, db_path: Path, reports_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.reports_dir = Path(reports_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def _connect(self) -> Any:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        return closing(conn)

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    query TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'ollama',
                    model TEXT NOT NULL,
                    content_md TEXT NOT NULL,
                    sources_json TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    telemetry_json TEXT NOT NULL DEFAULT '{}',
                    file_path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'ollama',
                    model TEXT NOT NULL,
                    messages_json TEXT NOT NULL,
                    report_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            # Eski surum veritabanlari icin guvenli migration
            for table in ("reports", "sessions"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "provider" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN provider TEXT NOT NULL DEFAULT 'ollama'")
                if table == "reports" and "telemetry_json" not in cols:
                    conn.execute("ALTER TABLE reports ADD COLUMN telemetry_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()

    def save_report(
        self,
        title: str,
        query: str,
        mode: str,
        model: str,
        content_md: str,
        sources: list[dict[str, str]] | None = None,
        steps: list[dict[str, Any]] | None = None,
        provider: str = "ollama",
        telemetry: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        report_id = uuid.uuid4().hex[:12]
        created_at = _utc_now_iso()
        safe_title = (title or query or "Arastirma Raporu").strip()[:160]
        safe_provider = (provider or "ollama").strip().lower()
        sources_list = sources or []
        steps_list = steps or []
        telemetry_dict = telemetry or {}

        timestamp_prefix = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"{timestamp_prefix}_{_slugify(safe_title)}_{report_id[:6]}.md"
        file_path = self.reports_dir / filename
        file_path.write_text(content_md, encoding="utf-8")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO reports (
                    id, title, query, mode, provider, model, content_md,
                    sources_json, steps_json, telemetry_json, file_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_id,
                    safe_title,
                    query,
                    mode,
                    safe_provider,
                    model,
                    content_md,
                    json.dumps(sources_list, ensure_ascii=False),
                    json.dumps(steps_list, ensure_ascii=False),
                    json.dumps(telemetry_dict, ensure_ascii=False),
                    str(file_path),
                    created_at,
                ),
            )
            conn.commit()

        return {
            "id": report_id,
            "title": safe_title,
            "query": query,
            "mode": mode,
            "provider": safe_provider,
            "model": model,
            "content_md": content_md,
            "sources": sources_list,
            "steps": steps_list,
            "telemetry": telemetry_dict,
            "file_path": str(file_path),
            "filename": filename,
            "created_at": created_at,
        }

    def update_report_telemetry(
        self,
        report_id: str,
        telemetry: dict[str, Any],
        steps: list[dict[str, Any]] | None = None,
    ) -> None:
        with self._connect() as conn:
            if steps is not None:
                conn.execute(
                    "UPDATE reports SET telemetry_json = ?, steps_json = ? WHERE id = ?",
                    (
                        json.dumps(telemetry, ensure_ascii=False),
                        json.dumps(steps, ensure_ascii=False),
                        report_id,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE reports SET telemetry_json = ? WHERE id = ?",
                    (json.dumps(telemetry, ensure_ascii=False), report_id),
                )
            conn.commit()

    def list_reports(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, query, mode, provider, model, sources_json, file_path, created_at,
                       substr(content_md, 1, 220) AS snippet
                FROM reports
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()

        items: list[dict[str, Any]] = []
        for row in rows:
            sources = self._safe_json_loads(row["sources_json"], [])
            items.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "query": row["query"],
                    "mode": row["mode"],
                    "provider": row["provider"] or "ollama",
                    "model": row["model"],
                    "source_count": len(sources),
                    "file_path": row["file_path"],
                    "filename": Path(row["file_path"]).name,
                    "created_at": row["created_at"],
                    "snippet": (row["snippet"] or "").replace("\n", " ").strip(),
                }
            )
        return items

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reports WHERE id = ?",
                (report_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "query": row["query"],
            "mode": row["mode"],
            "provider": row["provider"] or "ollama",
            "model": row["model"],
            "content_md": row["content_md"],
            "sources": self._safe_json_loads(row["sources_json"], []),
            "steps": self._safe_json_loads(row["steps_json"], []),
            "telemetry": self._safe_json_loads(row["telemetry_json"], {}),
            "file_path": row["file_path"],
            "filename": Path(row["file_path"]).name,
            "created_at": row["created_at"],
        }

    def delete_report(self, report_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT file_path FROM reports WHERE id = ?",
                (report_id,),
            ).fetchone()
            if row is None:
                return False
            file_path = Path(row["file_path"])
            conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
            conn.commit()

        # Yalnizca reports_dir icindeki dosyalari guvenle sil
        try:
            resolved_dir = self.reports_dir.resolve()
            resolved_file = file_path.resolve()
            if resolved_file.is_file() and resolved_dir in resolved_file.parents:
                resolved_file.unlink()
        except OSError:
            pass
        return True

    def save_session(
        self,
        session_id: str,
        title: str,
        mode: str,
        model: str,
        messages: list[dict[str, Any]],
        report_id: str | None = None,
        provider: str = "ollama",
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        safe_title = (title or "Arastirma Oturumu").strip()[:160]
        safe_provider = (provider or "ollama").strip().lower()
        messages_json = json.dumps(messages, ensure_ascii=False)
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT created_at, report_id FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO sessions (
                        id, title, mode, provider, model, messages_json, report_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        safe_title,
                        mode,
                        safe_provider,
                        model,
                        messages_json,
                        report_id,
                        now,
                        now,
                    ),
                )
                created_at = now
                final_report_id = report_id
            else:
                created_at = existing["created_at"]
                final_report_id = report_id or existing["report_id"]
                conn.execute(
                    """
                    UPDATE sessions
                    SET title = ?, mode = ?, provider = ?, model = ?, messages_json = ?,
                        report_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        safe_title,
                        mode,
                        safe_provider,
                        model,
                        messages_json,
                        final_report_id,
                        now,
                        session_id,
                    ),
                )
            conn.commit()

        return {
            "id": session_id,
            "title": safe_title,
            "mode": mode,
            "provider": safe_provider,
            "model": model,
            "messages": messages,
            "report_id": final_report_id,
            "created_at": created_at,
            "updated_at": now,
        }

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "mode": row["mode"],
            "provider": row["provider"] or "ollama",
            "model": row["model"],
            "messages": self._safe_json_loads(row["messages_json"], []),
            "report_id": row["report_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _safe_json_loads(raw: str | None, fallback: Any) -> Any:
        if not raw:
            return fallback
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return fallback
