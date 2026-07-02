"""
Database Module - SQLite storage for chat history, settings, and sessions.
"""

import sqlite3
import json
import os
from datetime import datetime
from typing import List, Dict, Optional, Any
from pathlib import Path


class Database:
    """SQLite database handler for persistent storage."""

    def __init__(self, db_path: str = None):
        """Initialize database connection."""
        if db_path is None:
            # Default to user's app data folder
            app_data = Path.home() / ".ai_coding_agent"
            app_data.mkdir(exist_ok=True)
            db_path = str(app_data / "agent_data.db")
        
        self.db_path = db_path
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """Get a database connection with row factory."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        """Initialize database tables."""
        conn = self._get_connection()
        cursor = conn.cursor()

        # Sessions table - stores conversation sessions
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                working_directory TEXT,
                model_config TEXT,
                is_active BOOLEAN DEFAULT 0
            )
        """)

        # Messages table - stores chat messages
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                message_type TEXT DEFAULT 'text',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                metadata TEXT,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)

        # Settings table - stores user preferences
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Tool usage history - for analytics and suggestions
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tool_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                tool_name TEXT NOT NULL,
                input_data TEXT,
                output_data TEXT,
                success BOOLEAN DEFAULT 1,
                execution_time_ms INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
            )
        """)

        # Bookmarks - save important messages or code snippets
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS bookmarks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER,
                title TEXT,
                content TEXT NOT NULL,
                category TEXT DEFAULT 'general',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE SET NULL
            )
        """)

        # Create indexes for better performance
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sessions_active ON sessions(is_active)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_tool_usage_session ON tool_usage(session_id)")

        conn.commit()
        conn.close()

    # ─── SESSION METHODS ───

    def create_session(self, name: str = None, working_directory: str = None, 
                       model_config: dict = None) -> int:
        """Create a new chat session."""
        if name is None:
            name = f"Session {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        
        conn = self._get_connection()
        cursor = conn.cursor()
        
        # Deactivate all other sessions
        cursor.execute("UPDATE sessions SET is_active = 0")
        
        cursor.execute("""
            INSERT INTO sessions (name, working_directory, model_config, is_active)
            VALUES (?, ?, ?, 1)
        """, (name, working_directory, json.dumps(model_config or {})))
        
        session_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return session_id

    def get_session(self, session_id: int) -> Optional[Dict]:
        """Get a session by ID."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM sessions WHERE id = ?", (session_id,))
        row = cursor.fetchone()
        conn.close()
        
        if row:
            return dict(row)
        return None

    def get_active_session(self) -> Optional[Dict]:
        """Get the currently active session."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM sessions WHERE is_active = 1 LIMIT 1")
        row = cursor.fetchone()
        conn.close()
        
        if row:
            return dict(row)
        return None

    def get_all_sessions(self, limit: int = 50) -> List[Dict]:
        """Get all sessions ordered by last update."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT s.*, COUNT(m.id) as message_count
            FROM sessions s
            LEFT JOIN messages m ON s.id = m.session_id
            GROUP BY s.id
            ORDER BY s.updated_at DESC
            LIMIT ?
        """, (limit,))
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def set_active_session(self, session_id: int):
        """Set a session as active."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE sessions SET is_active = 0")
        cursor.execute("UPDATE sessions SET is_active = 1 WHERE id = ?", (session_id,))
        conn.commit()
        conn.close()

    def update_session(self, session_id: int, **kwargs):
        """Update session fields."""
        allowed_fields = {'name', 'working_directory', 'model_config'}
        updates = {k: v for k, v in kwargs.items() if k in allowed_fields}
        
        if not updates:
            return
        
        if 'model_config' in updates and isinstance(updates['model_config'], dict):
            updates['model_config'] = json.dumps(updates['model_config'])
        
        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [session_id]
        
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute(f"""
            UPDATE sessions 
            SET {set_clause}, updated_at = CURRENT_TIMESTAMP 
            WHERE id = ?
        """, values)
        conn.commit()
        conn.close()

    def delete_session(self, session_id: int):
        """Delete a session and its messages."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        conn.commit()
        conn.close()

    def rename_session(self, session_id: int, new_name: str):
        """Rename a session."""
        self.update_session(session_id, name=new_name)

    # ─── MESSAGE METHODS ───

    def add_message(self, session_id: int, role: str, content: str, 
                    message_type: str = "text", metadata: dict = None) -> int:
        """Add a message to a session."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO messages (session_id, role, content, message_type, metadata)
            VALUES (?, ?, ?, ?, ?)
        """, (session_id, role, content, message_type, json.dumps(metadata or {})))
        
        # Update session timestamp
        cursor.execute("""
            UPDATE sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?
        """, (session_id,))
        
        msg_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return msg_id

    def get_messages(self, session_id: int, limit: int = None) -> List[Dict]:
        """Get all messages for a session."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        query = """
            SELECT * FROM messages 
            WHERE session_id = ? 
            ORDER BY created_at ASC
        """
        if limit:
            query += f" LIMIT {limit}"
        
        cursor.execute(query, (session_id,))
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def clear_session_messages(self, session_id: int):
        """Clear all messages from a session."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.commit()
        conn.close()

    def search_messages(self, query: str, session_id: int = None, limit: int = 50) -> List[Dict]:
        """Search messages by content."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        if session_id:
            cursor.execute("""
                SELECT m.*, s.name as session_name
                FROM messages m
                JOIN sessions s ON m.session_id = s.id
                WHERE m.content LIKE ? AND m.session_id = ?
                ORDER BY m.created_at DESC
                LIMIT ?
            """, (f"%{query}%", session_id, limit))
        else:
            cursor.execute("""
                SELECT m.*, s.name as session_name
                FROM messages m
                JOIN sessions s ON m.session_id = s.id
                WHERE m.content LIKE ?
                ORDER BY m.created_at DESC
                LIMIT ?
            """, (f"%{query}%", limit))
        
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    # ─── SETTINGS METHODS ───

    def get_setting(self, key: str, default: Any = None) -> Any:
        """Get a setting value."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cursor.fetchone()
        conn.close()
        
        if row:
            try:
                return json.loads(row['value'])
            except json.JSONDecodeError:
                return row['value']
        return default

    def set_setting(self, key: str, value: Any):
        """Set a setting value."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        value_str = json.dumps(value) if not isinstance(value, str) else value
        
        cursor.execute("""
            INSERT INTO settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value = ?, updated_at = CURRENT_TIMESTAMP
        """, (key, value_str, value_str))
        
        conn.commit()
        conn.close()

    def get_all_settings(self) -> Dict[str, Any]:
        """Get all settings as a dictionary."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        rows = cursor.fetchall()
        conn.close()
        
        result = {}
        for row in rows:
            try:
                result[row['key']] = json.loads(row['value'])
            except json.JSONDecodeError:
                result[row['key']] = row['value']
        return result

    # ─── TOOL USAGE METHODS ───

    def log_tool_usage(self, session_id: int, tool_name: str, input_data: Any = None,
                       output_data: Any = None, success: bool = True, 
                       execution_time_ms: int = None) -> int:
        """Log tool usage for analytics."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO tool_usage (session_id, tool_name, input_data, output_data, 
                                   success, execution_time_ms)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (session_id, tool_name, json.dumps(input_data), json.dumps(output_data),
              success, execution_time_ms))
        
        usage_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return usage_id

    def get_tool_usage_stats(self, session_id: int = None) -> Dict[str, Any]:
        """Get tool usage statistics."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        if session_id:
            cursor.execute("""
                SELECT tool_name, COUNT(*) as count, 
                       SUM(CASE WHEN success THEN 1 ELSE 0 END) as success_count,
                       AVG(execution_time_ms) as avg_time
                FROM tool_usage
                WHERE session_id = ?
                GROUP BY tool_name
                ORDER BY count DESC
            """, (session_id,))
        else:
            cursor.execute("""
                SELECT tool_name, COUNT(*) as count,
                       SUM(CASE WHEN success THEN 1 ELSE 0 END) as success_count,
                       AVG(execution_time_ms) as avg_time
                FROM tool_usage
                GROUP BY tool_name
                ORDER BY count DESC
            """)
        
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    # ─── BOOKMARK METHODS ───

    def add_bookmark(self, content: str, title: str = None, category: str = "general",
                     message_id: int = None) -> int:
        """Add a bookmark."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO bookmarks (message_id, title, content, category)
            VALUES (?, ?, ?, ?)
        """, (message_id, title, content, category))
        
        bookmark_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return bookmark_id

    def get_bookmarks(self, category: str = None, limit: int = 50) -> List[Dict]:
        """Get bookmarks."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        if category:
            cursor.execute("""
                SELECT * FROM bookmarks
                WHERE category = ?
                ORDER BY created_at DESC
                LIMIT ?
            """, (category, limit))
        else:
            cursor.execute("""
                SELECT * FROM bookmarks
                ORDER BY created_at DESC
                LIMIT ?
            """, (limit,))
        
        rows = cursor.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def delete_bookmark(self, bookmark_id: int):
        """Delete a bookmark."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM bookmarks WHERE id = ?", (bookmark_id,))
        conn.commit()
        conn.close()

    # ─── UTILITY METHODS ───

    def export_session(self, session_id: int) -> Dict:
        """Export a session with all messages."""
        session = self.get_session(session_id)
        if not session:
            return None
        
        messages = self.get_messages(session_id)
        return {
            "session": session,
            "messages": messages,
            "exported_at": datetime.now().isoformat()
        }

    def import_session(self, data: Dict) -> int:
        """Import a session from exported data."""
        session_data = data.get("session", {})
        messages = data.get("messages", [])
        
        session_id = self.create_session(
            name=session_data.get("name", "Imported Session"),
            working_directory=session_data.get("working_directory"),
            model_config=json.loads(session_data.get("model_config", "{}"))
        )
        
        for msg in messages:
            self.add_message(
                session_id=session_id,
                role=msg.get("role", "user"),
                content=msg.get("content", ""),
                message_type=msg.get("message_type", "text")
            )
        
        return session_id

    def get_stats(self) -> Dict[str, Any]:
        """Get overall database statistics."""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        cursor.execute("SELECT COUNT(*) FROM sessions")
        total_sessions = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM messages")
        total_messages = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM tool_usage")
        total_tool_calls = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM bookmarks")
        total_bookmarks = cursor.fetchone()[0]
        
        conn.close()
        
        return {
            "total_sessions": total_sessions,
            "total_messages": total_messages,
            "total_tool_calls": total_tool_calls,
            "total_bookmarks": total_bookmarks,
            "database_path": self.db_path
        }

    def vacuum(self):
        """Optimize database by running VACUUM."""
        conn = self._get_connection()
        conn.execute("VACUUM")
        conn.close()


# Global database instance
_db_instance = None


def get_database() -> Database:
    """Get or create the global database instance."""
    global _db_instance
    if _db_instance is None:
        _db_instance = Database()
    return _db_instance
