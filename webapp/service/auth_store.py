"""SQLite persistence for web authentication, independent from SCADA history."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("AUTH_DB", ROOT / "logs" / "auth.sqlite3")).expanduser().resolve()
SCADA_DB_PATH = Path(os.environ.get("FORECAST_DB", ROOT / "logs" / "scada_history.sqlite3")).expanduser().resolve()


def now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        yield db


def initialize():
    if DB_PATH == SCADA_DB_PATH:
        raise ValueError("AUTH_DB must be separate from FORECAST_DB")
    with connection() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            email TEXT NOT NULL COLLATE NOCASE UNIQUE,
            role TEXT NOT NULL CHECK(role IN ('ADMIN','USER')),
            password_salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            must_change_password INTEGER NOT NULL DEFAULT 1,
            locked_at TEXT,
            deleted_at TEXT,
            created_at TEXT NOT NULL,
            last_seen_at TEXT,
            last_logout_at TEXT
        );
        CREATE TABLE IF NOT EXISTS sessions (
            session_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
        CREATE TABLE IF NOT EXISTS password_reset_requests (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            email TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REJECTED','COMPLETED')),
            requested_at TEXT NOT NULL,
            reviewed_at TEXT,
            reviewed_by INTEGER REFERENCES users(id)
        );
        CREATE INDEX IF NOT EXISTS reset_requests_status ON password_reset_requests(status,requested_at);
        CREATE TABLE IF NOT EXISTS password_reset_tokens (
            token_hash TEXT PRIMARY KEY,
            request_id INTEGER NOT NULL REFERENCES password_reset_requests(id),
            expires_at TEXT NOT NULL,
            consumed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS api_token_requests (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            scope TEXT NOT NULL CHECK(scope='log:read'),
            status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REJECTED','CLAIMED')),
            requested_at TEXT NOT NULL,
            reviewed_at TEXT,
            reviewed_by INTEGER REFERENCES users(id)
        );
        CREATE INDEX IF NOT EXISTS token_requests_status ON api_token_requests(status,requested_at);
        CREATE TABLE IF NOT EXISTS api_tokens (
            token_hash TEXT PRIMARY KEY,
            request_id INTEGER NOT NULL UNIQUE REFERENCES api_token_requests(id),
            user_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            scope TEXT NOT NULL CHECK(scope='log:read'),
            created_at TEXT NOT NULL,
            last_used_at TEXT,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS api_tokens_user ON api_tokens(user_id);
        CREATE TABLE IF NOT EXISTS auth_audit (
            id INTEGER PRIMARY KEY,
            actor_id INTEGER REFERENCES users(id),
            subject_id INTEGER REFERENCES users(id),
            action TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS auth_audit_created ON auth_audit(created_at);
        """)


def _dict(row):
    return dict(row) if row else None


def _audit(db, action, actor_id=None, subject_id=None, detail="{}"):
    db.execute("INSERT INTO auth_audit(actor_id,subject_id,action,detail,created_at) VALUES(?,?,?,?,?)",
               (actor_id, subject_id, action, detail, now()))


def dispatch(action: str, p: dict | None = None):
    """Execute one bounded auth operation. Secrets arrive hashed by the Node service."""
    p = p or {}
    stamp = now()
    with connection() as db:
        if action == "create_admin":
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users WHERE role='ADMIN' AND locked_at IS NULL AND deleted_at IS NULL").fetchone():
                raise ValueError("An active ADMIN already exists")
            cursor = db.execute("INSERT INTO users(username,email,role,password_salt,password_hash,must_change_password,created_at) VALUES(?,?,'ADMIN',?,?,0,?)",
                                (p["username"], p["email"], p["password_salt"], p["password_hash"], stamp))
            _audit(db, "admin_bootstrap", subject_id=cursor.lastrowid)
            return {"id": cursor.lastrowid}
        if action == "create_user":
            cursor = db.execute("INSERT INTO users(username,email,role,password_salt,password_hash,must_change_password,created_at) VALUES(?,?,'USER',?,?,1,?)",
                                (p["username"], p["email"], p["password_salt"], p["password_hash"], stamp))
            _audit(db, "user_created", p["actor_id"], cursor.lastrowid)
            return {"id": cursor.lastrowid}
        if action == "user_by_username":
            return _dict(db.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE AND deleted_at IS NULL", (p["username"],)).fetchone())
        if action == "user_by_session":
            row = db.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.session_hash=? AND s.expires_at>? AND u.locked_at IS NULL AND u.deleted_at IS NULL",
                             (p["session_hash"], stamp)).fetchone()
            return _dict(row)
        if action == "create_session":
            db.execute("DELETE FROM sessions WHERE expires_at<=?", (stamp,))
            db.execute("DELETE FROM password_reset_tokens WHERE expires_at<=?", (stamp,))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)", (p["session_hash"],p["user_id"],stamp,p["expires_at"],stamp))
            db.execute("UPDATE users SET last_seen_at=?,last_logout_at=NULL WHERE id=?", (stamp,p["user_id"]))
            _audit(db, "login_success", subject_id=p["user_id"])
            return {"created_at":stamp}
        if action == "touch_session":
            db.execute("UPDATE sessions SET last_seen_at=? WHERE session_hash=?", (stamp,p["session_hash"]))
            db.execute("UPDATE users SET last_seen_at=? WHERE id=?", (stamp,p["user_id"]))
            return {"ok":True}
        if action == "delete_session":
            row = db.execute("SELECT user_id FROM sessions WHERE session_hash=?",(p["session_hash"],)).fetchone()
            db.execute("DELETE FROM sessions WHERE session_hash=?",(p["session_hash"],))
            if row:
                db.execute("UPDATE users SET last_logout_at=? WHERE id=?",(stamp,row[0]))
                _audit(db,"logout",subject_id=row[0])
            return {"ok":True}
        if action == "change_password":
            db.execute("UPDATE users SET password_salt=?,password_hash=?,must_change_password=0 WHERE id=? AND deleted_at IS NULL",
                       (p["password_salt"],p["password_hash"],p["user_id"]))
            db.execute("DELETE FROM sessions WHERE user_id=? AND session_hash<>?",(p["user_id"],p.get("keep_session_hash","")))
            _audit(db,"password_changed",subject_id=p["user_id"])
            return {"ok":True}
        if action == "admin_reset_password":
            cursor=db.execute("UPDATE users SET password_salt=?,password_hash=?,must_change_password=1 WHERE id=? AND deleted_at IS NULL",
                              (p["password_salt"],p["password_hash"],p["user_id"]))
            if not cursor.rowcount: raise ValueError("Account not found")
            db.execute("DELETE FROM sessions WHERE user_id=?",(p["user_id"],))
            db.execute("UPDATE users SET last_logout_at=? WHERE id=?",(stamp,p["user_id"]))
            db.execute("UPDATE users SET last_logout_at=? WHERE id=?",(stamp,p["user_id"]))
            _audit(db,"admin_password_reset",p["actor_id"],p["user_id"])
            return {"ok":True}
        if action == "revoke_user_sessions":
            db.execute("DELETE FROM sessions WHERE user_id=?",(p["user_id"],))
            return {"ok":True}
        if action == "request_password_reset":
            user = db.execute("SELECT id,email FROM users WHERE username=? COLLATE NOCASE AND deleted_at IS NULL AND locked_at IS NULL",
                              (p["username"],)).fetchone()
            if not user or user["email"].casefold() != p["email"].strip().casefold():
                return {"accepted":False}
            existing = db.execute("SELECT id FROM password_reset_requests WHERE user_id=? AND status='PENDING'",(user["id"],)).fetchone()
            if existing:
                return {"accepted":True}
            cursor = db.execute("INSERT INTO password_reset_requests(user_id,email,status,requested_at) VALUES(?,?,'PENDING',?)",
                                (user["id"],user["email"],stamp))
            _audit(db,"password_reset_requested",subject_id=user["id"])
            return {"accepted":True,"id":cursor.lastrowid}
        if action == "list_reset_requests":
            rows = db.execute("SELECT r.id,r.user_id,u.username,r.email,r.status,r.requested_at,r.reviewed_at FROM password_reset_requests r JOIN users u ON u.id=r.user_id WHERE r.status=? AND u.locked_at IS NULL AND u.deleted_at IS NULL ORDER BY r.requested_at DESC LIMIT 200",
                              (p.get("status","PENDING"),)).fetchall()
            return [dict(row) for row in rows]
        if action == "review_reset_request":
            status = "APPROVED" if p["approve"] else "REJECTED"
            cursor = db.execute("UPDATE password_reset_requests SET status=?,reviewed_at=?,reviewed_by=? WHERE id=? AND status='PENDING'",
                                (status,stamp,p["actor_id"],p["request_id"]))
            if not cursor.rowcount:
                raise ValueError("Password reset request is no longer pending")
            row = db.execute("SELECT u.email,u.username,r.user_id FROM password_reset_requests r JOIN users u ON u.id=r.user_id WHERE r.id=?",
                             (p["request_id"],)).fetchone()
            if p["approve"]:
                db.execute("INSERT INTO password_reset_tokens(token_hash,request_id,expires_at) VALUES(?,?,?)",
                           (p["token_hash"],p["request_id"],p["expires_at"]))
            _audit(db,"password_reset_approved" if p["approve"] else "password_reset_rejected",p["actor_id"],row["user_id"])
            return dict(row)
        if action == "consume_reset_token":
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT t.request_id,r.user_id FROM password_reset_tokens t JOIN password_reset_requests r ON r.id=t.request_id JOIN users u ON u.id=r.user_id WHERE t.token_hash=? AND t.expires_at>? AND t.consumed_at IS NULL AND r.status='APPROVED' AND u.locked_at IS NULL AND u.deleted_at IS NULL",
                             (p["token_hash"],stamp)).fetchone()
            if not row:
                raise ValueError("Reset link is invalid or expired")
            changed = db.execute("UPDATE password_reset_tokens SET consumed_at=? WHERE token_hash=? AND consumed_at IS NULL",
                                 (stamp,p["token_hash"]))
            if not changed.rowcount:
                raise ValueError("Reset link has already been used")
            db.execute("UPDATE users SET password_salt=?,password_hash=?,must_change_password=0 WHERE id=?",
                       (p["password_salt"],p["password_hash"],row["user_id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?",(row["user_id"],))
            db.execute("UPDATE users SET last_logout_at=? WHERE id=?",(stamp,row["user_id"]))
            db.execute("UPDATE password_reset_requests SET status='COMPLETED' WHERE id=?",(row["request_id"],))
            _audit(db,"password_reset_completed",subject_id=row["user_id"])
            return {"ok":True}
        if action == "list_users":
            rows = db.execute("SELECT u.id,u.username,u.email,u.role,u.locked_at,u.deleted_at,u.created_at,u.last_seen_at,u.last_logout_at, (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.expires_at>?) AS active_sessions FROM users u ORDER BY u.created_at",
                              (stamp,)).fetchall()
            result=[]
            from datetime import datetime,timezone,timedelta
            threshold=(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat(timespec="seconds")
            for row in rows:
                item=dict(row); item["online"]=bool(item["active_sessions"] and item["last_seen_at"] and item["last_seen_at"]>=threshold and not item["locked_at"] and not item["deleted_at"])
                result.append(item)
            return result
        if action == "lock_user":
            db.execute("BEGIN IMMEDIATE")
            target=db.execute("SELECT id,role FROM users WHERE id=? AND deleted_at IS NULL",(p["user_id"],)).fetchone()
            if not target: raise ValueError("Account not found")
            if target["role"]=="ADMIN" and db.execute("SELECT COUNT(*) FROM users WHERE role='ADMIN' AND locked_at IS NULL AND deleted_at IS NULL").fetchone()[0]<=1: raise ValueError("Cannot lock the last active ADMIN")
            db.execute("UPDATE users SET locked_at=? WHERE id=?",(stamp,p["user_id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?",(p["user_id"],))
            db.execute("UPDATE users SET last_logout_at=? WHERE id=?",(stamp,p["user_id"]))
            db.execute("UPDATE api_tokens SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",(stamp,p["user_id"]))
            db.execute("UPDATE password_reset_requests SET status='REJECTED',reviewed_at=? WHERE user_id=? AND status='PENDING'",(stamp,p["user_id"]))
            db.execute("UPDATE api_token_requests SET status='REJECTED',reviewed_at=?,reviewed_by=? WHERE user_id=? AND status='PENDING'",(stamp,p["actor_id"],p["user_id"]))
            _audit(db,"user_locked",p["actor_id"],p["user_id"])
            return {"ok":True}
        if action == "unlock_user":
            cursor=db.execute("UPDATE users SET locked_at=NULL WHERE id=? AND deleted_at IS NULL",(p["user_id"],))
            if not cursor.rowcount: raise ValueError("Account not found")
            _audit(db,"user_unlocked",p["actor_id"],p["user_id"])
            return {"ok":True}
        if action == "delete_user":
            db.execute("BEGIN IMMEDIATE")
            target=db.execute("SELECT role FROM users WHERE id=? AND deleted_at IS NULL",(p["user_id"],)).fetchone()
            if not target: raise ValueError("Account not found")
            if target["role"]=="ADMIN" and db.execute("SELECT COUNT(*) FROM users WHERE role='ADMIN' AND deleted_at IS NULL AND locked_at IS NULL").fetchone()[0]<=1: raise ValueError("Cannot delete the last active ADMIN")
            db.execute("UPDATE users SET deleted_at=?,locked_at=? WHERE id=?",(stamp,stamp,p["user_id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?",(p["user_id"],))
            db.execute("UPDATE users SET last_logout_at=? WHERE id=?",(stamp,p["user_id"]))
            db.execute("UPDATE api_tokens SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",(stamp,p["user_id"]))
            db.execute("UPDATE password_reset_requests SET status='REJECTED',reviewed_at=?,reviewed_by=? WHERE user_id=? AND status='PENDING'",(stamp,p["actor_id"],p["user_id"]))
            db.execute("UPDATE api_token_requests SET status='REJECTED',reviewed_at=?,reviewed_by=? WHERE user_id=? AND status='PENDING'",(stamp,p["actor_id"],p["user_id"]))
            _audit(db,"user_soft_deleted",p["actor_id"],p["user_id"])
            return {"ok":True}
        if action == "request_api_token":
            if p.get("scope")!="log:read": raise ValueError("Only log:read tokens are available")
            cursor=db.execute("INSERT INTO api_token_requests(user_id,name,scope,status,requested_at) VALUES(?,?,?,'PENDING',?)",
                              (p["user_id"],p["name"],p["scope"],stamp))
            _audit(db,"api_token_requested",subject_id=p["user_id"],detail='{"scope":"log:read"}')
            return {"id":cursor.lastrowid}
        if action == "list_api_token_requests":
            rows=db.execute("SELECT r.id,r.user_id,u.username,r.name,r.scope,r.status,r.requested_at,r.reviewed_at FROM api_token_requests r JOIN users u ON u.id=r.user_id ORDER BY r.requested_at DESC LIMIT 200").fetchall()
            return [dict(row) for row in rows]
        if action == "list_user_token_requests":
            rows=db.execute("SELECT id,name,scope,status,requested_at,reviewed_at FROM api_token_requests WHERE user_id=? ORDER BY requested_at DESC LIMIT 100",(p["user_id"],)).fetchall()
            return [dict(row) for row in rows]
        if action == "review_api_token_request":
            status="APPROVED" if p["approve"] else "REJECTED"
            if p["approve"] and not db.execute("SELECT 1 FROM api_token_requests r JOIN users u ON u.id=r.user_id WHERE r.id=? AND u.locked_at IS NULL AND u.deleted_at IS NULL",(p["request_id"],)).fetchone():
                raise ValueError("Account is locked or deleted")
            cursor=db.execute("UPDATE api_token_requests SET status=?,reviewed_at=?,reviewed_by=? WHERE id=? AND status='PENDING'",
                              (status,stamp,p["actor_id"],p["request_id"]))
            if not cursor.rowcount: raise ValueError("API token request is no longer pending")
            row=db.execute("SELECT user_id,name,scope FROM api_token_requests WHERE id=?",(p["request_id"],)).fetchone()
            _audit(db,"api_token_approved" if p["approve"] else "api_token_rejected",p["actor_id"],row["user_id"])
            return dict(row)
        if action == "claim_api_token":
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT user_id,name,scope FROM api_token_requests WHERE id=? AND user_id=? AND status='APPROVED'",(p["request_id"],p["user_id"])).fetchone()
            if not row: raise ValueError("No approved token is available")
            db.execute("INSERT INTO api_tokens VALUES(?,?,?,?,?,?,NULL,NULL)",(p["token_hash"],p["request_id"],row["user_id"],row["name"],row["scope"],stamp))
            db.execute("UPDATE api_token_requests SET status='CLAIMED' WHERE id=?",(p["request_id"],))
            _audit(db,"api_token_claimed",subject_id=row["user_id"])
            return {"ok":True}
        if action == "list_api_tokens":
            rows=db.execute("SELECT token_hash,name,scope,created_at,last_used_at,revoked_at FROM api_tokens WHERE user_id=? ORDER BY created_at DESC",(p["user_id"],)).fetchall()
            return [dict(row) for row in rows]
        if action == "revoke_api_token":
            cursor=db.execute("UPDATE api_tokens SET revoked_at=? WHERE token_hash=? AND user_id=? AND revoked_at IS NULL",(stamp,p["token_hash"],p["user_id"]))
            if not cursor.rowcount: raise ValueError("Active API token not found")
            _audit(db,"api_token_revoked",p.get("actor_id",p["user_id"]),p["user_id"])
            return {"ok":True}
        if action == "authenticate_api_token":
            row=db.execute("SELECT t.user_id,t.scope,u.locked_at,u.deleted_at FROM api_tokens t JOIN users u ON u.id=t.user_id WHERE t.token_hash=? AND t.revoked_at IS NULL",(p["token_hash"],)).fetchone()
            if not row or row["locked_at"] or row["deleted_at"]: return None
            db.execute("UPDATE api_tokens SET last_used_at=? WHERE token_hash=?",(stamp,p["token_hash"]))
            return {"user_id":row["user_id"],"scope":row["scope"]}
        if action == "list_all_api_tokens":
            rows=db.execute("SELECT t.token_hash,t.user_id,u.username,t.name,t.scope,t.created_at,t.last_used_at,t.revoked_at FROM api_tokens t JOIN users u ON u.id=t.user_id ORDER BY t.created_at DESC LIMIT 500").fetchall()
            return [dict(row) for row in rows]
        if action == "admin_revoke_api_token":
            cursor=db.execute("UPDATE api_tokens SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",(stamp,p["token_hash"]))
            if not cursor.rowcount: raise ValueError("Active API token not found")
            row=db.execute("SELECT user_id FROM api_tokens WHERE token_hash=?",(p["token_hash"],)).fetchone()
            _audit(db,"api_token_revoked",p["actor_id"],row["user_id"])
            return {"ok":True}
        if action == "record_audit":
            _audit(db,p["event"],p.get("actor_id"),p.get("subject_id"))
            return {"ok":True}
        if action == "audit":
            rows=db.execute("SELECT a.id,a.action,a.detail,a.created_at,u.username AS actor,s.username AS subject FROM auth_audit a LEFT JOIN users u ON u.id=a.actor_id LEFT JOIN users s ON s.id=a.subject_id ORDER BY a.id DESC LIMIT 200").fetchall()
            return [dict(row) for row in rows]
        raise ValueError("Unknown auth action")
