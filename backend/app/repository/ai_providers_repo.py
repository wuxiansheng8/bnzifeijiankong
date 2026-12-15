"""Repository for AI provider configurations (multi-relay stations with encrypted API keys)."""

import sqlite3
import time
import uuid
from typing import Dict, List, Optional
import app.db as db_module


class AIProvidersRepository:
    """CRUD operations for `ai_providers` table."""

    @staticmethod
    def list_all(conn: sqlite3.Connection) -> List[Dict]:
        cursor = conn.execute(
            """
            SELECT id, name, base_url, api_format, model, enable_web_search,
                   is_default, custom_prompt, created_at, updated_at
            FROM ai_providers
            ORDER BY is_default DESC, created_at ASC
            """
        )
        rows = []
        for row in cursor.fetchall():
            d = dict(row)
            d["enable_web_search"] = bool(d.get("enable_web_search", 1))
            d["is_default"] = bool(d.get("is_default", 0))
            rows.append(d)
        return rows

    @staticmethod
    def get_by_id(conn: sqlite3.Connection, provider_id: str) -> Optional[Dict]:
        cursor = conn.execute(
            "SELECT * FROM ai_providers WHERE id = ?",
            (provider_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        d = dict(row)
        d["enable_web_search"] = bool(d.get("enable_web_search", 1))
        d["is_default"] = bool(d.get("is_default", 0))
        return d

    @staticmethod
    def get_default(conn: sqlite3.Connection) -> Optional[Dict]:
        cursor = conn.execute(
            "SELECT * FROM ai_providers ORDER BY is_default DESC, created_at ASC LIMIT 1"
        )
        row = cursor.fetchone()
        if not row:
            return None
        d = dict(row)
        d["enable_web_search"] = bool(d.get("enable_web_search", 1))
        d["is_default"] = bool(d.get("is_default", 0))
        return d

    @staticmethod
    def create(
        name: str,
        base_url: str,
        api_key_enc: bytes,
        api_key_nonce: bytes,
        api_format: str,
        model: str,
        enable_web_search: bool = True,
        is_default: bool = False,
        custom_prompt: Optional[str] = None,
    ) -> str:
        conn = db_module.write_connection
        provider_id = str(uuid.uuid4())
        now = int(time.time() * 1000)

        # If this is the first provider, automatically mark as default
        existing_count = conn.execute("SELECT COUNT(*) FROM ai_providers").fetchone()[0]
        if existing_count == 0:
            is_default = True

        if is_default:
            conn.execute("UPDATE ai_providers SET is_default = 0")

        conn.execute(
            """
            INSERT INTO ai_providers (
                id, name, base_url, api_key_enc, api_key_nonce, api_format,
                model, enable_web_search, is_default, custom_prompt, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                provider_id,
                name.strip(),
                base_url.strip().rstrip("/"),
                api_key_enc,
                api_key_nonce,
                api_format.strip().lower(),
                model.strip(),
                1 if enable_web_search else 0,
                1 if is_default else 0,
                custom_prompt.strip() if custom_prompt and custom_prompt.strip() else None,
                now,
                now,
            ),
        )
        conn.commit()
        return provider_id

    @staticmethod
    def update(
        provider_id: str,
        name: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key_enc: Optional[bytes] = None,
        api_key_nonce: Optional[bytes] = None,
        api_format: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: Optional[bool] = None,
        is_default: Optional[bool] = None,
        custom_prompt: Optional[str] = None,
        update_custom_prompt: bool = False,
    ) -> bool:
        conn = db_module.write_connection
        now = int(time.time() * 1000)
        updates = ["updated_at = ?"]
        params: list = [now]

        if name is not None:
            updates.append("name = ?")
            params.append(name.strip())
        if base_url is not None:
            updates.append("base_url = ?")
            params.append(base_url.strip().rstrip("/"))
        if api_key_enc is not None and api_key_nonce is not None:
            updates.append("api_key_enc = ?")
            updates.append("api_key_nonce = ?")
            params.extend([api_key_enc, api_key_nonce])
        if api_format is not None:
            updates.append("api_format = ?")
            params.append(api_format.strip().lower())
        if model is not None:
            updates.append("model = ?")
            params.append(model.strip())
        if enable_web_search is not None:
            updates.append("enable_web_search = ?")
            params.append(1 if enable_web_search else 0)
        if update_custom_prompt:
            updates.append("custom_prompt = ?")
            params.append(custom_prompt.strip() if custom_prompt and custom_prompt.strip() else None)
        if is_default is True:
            conn.execute("UPDATE ai_providers SET is_default = 0")
            updates.append("is_default = 1")
        elif is_default is False:
            updates.append("is_default = 0")

        params.append(provider_id)
        cur = conn.execute(
            f"UPDATE ai_providers SET {', '.join(updates)} WHERE id = ?",
            params,
        )
        conn.commit()
        return cur.rowcount > 0

    @staticmethod
    def set_default(provider_id: str) -> bool:
        conn = db_module.write_connection
        exists = conn.execute("SELECT 1 FROM ai_providers WHERE id = ?", (provider_id,)).fetchone()
        if not exists:
            return False
        now = int(time.time() * 1000)
        conn.execute("UPDATE ai_providers SET is_default = 0")
        conn.execute(
            "UPDATE ai_providers SET is_default = 1, updated_at = ? WHERE id = ?",
            (now, provider_id),
        )
        conn.commit()
        return True

    @staticmethod
    def delete(provider_id: str) -> bool:
        conn = db_module.write_connection
        row = conn.execute(
            "SELECT is_default FROM ai_providers WHERE id = ?", (provider_id,)
        ).fetchone()
        if not row:
            return False
        was_default = bool(row[0])
        conn.execute("DELETE FROM ai_providers WHERE id = ?", (provider_id,))
        if was_default:
            nxt = conn.execute(
                "SELECT id FROM ai_providers ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
            if nxt:
                conn.execute("UPDATE ai_providers SET is_default = 1 WHERE id = ?", (nxt[0],))
        conn.commit()
        return True
