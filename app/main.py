"""FastAPI app: customer chat API (streamed with Server-Sent Events) + admin API."""

import json
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .agent import run_turn
from .config import ROOT, settings
from .llm import OpenAICompatibleClient
from .tools import Session

STATIC = ROOT / "static"
MAX_SESSIONS = 1000
RATE_LIMIT = 20  # messages per minute per client IP

GREETING = ("Hi, I'm Nova from ShopNest support. I can track orders, process returns and refunds, "
            "cancel or update orders, and answer policy questions. How can I help?")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="ShopNest Support Agent", version="1.0.0", lifespan=lifespan)
app.state.model = OpenAICompatibleClient()
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_sessions: "OrderedDict[str, Session]" = OrderedDict()
_busy: dict[str, float] = {}  # conversation_id -> time a turn started
BUSY_TIMEOUT = 120
_sessions_guard = threading.Lock()
_hits: dict[str, deque] = defaultdict(deque)
_daily = {"day": "", "count": 0}


# ------------------------------------------------------------------ models
class ChatIn(BaseModel):
    conversation_id: str
    message: str = Field(min_length=1, max_length=2000)


class RatingIn(BaseModel):
    rating: int = Field(ge=1, le=5)


class DecisionIn(BaseModel):
    approve: bool


# ----------------------------------------------------------------- helpers
def _rate_limit(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    q, t = _hits[ip], time.monotonic()
    while q and t - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        raise HTTPException(429, "Too many messages. Please wait a minute.")
    q.append(t)
    if len(_hits) > 10_000:  # forget idle clients so memory stays bounded
        for key in [k for k, v in _hits.items() if not v or t - v[-1] > 60]:
            del _hits[key]

    if settings.daily_message_limit:
        today = db.now().date().isoformat()
        with _sessions_guard:
            if _daily["day"] != today:
                _daily.update(day=today, count=0)
            if _daily["count"] >= settings.daily_message_limit:
                raise HTTPException(429, "The live demo has reached today's message limit. Please try again tomorrow.")
            _daily["count"] += 1


def _get_session(conversation_id: str) -> Session:
    with _sessions_guard:
        s = _sessions.get(conversation_id)
        if s is None:
            raise HTTPException(404, "Conversation not found. Start a new one.")
        _sessions.move_to_end(conversation_id)
        return s


def require_admin(x_admin_token: str = Header(default="")) -> None:
    if x_admin_token != settings.admin_token:
        raise HTTPException(401, "Invalid admin token")


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ------------------------------------------------------------------- pages
@app.get("/", include_in_schema=False)
def chat_page():
    return FileResponse(STATIC / "index.html")


@app.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(STATIC / "admin.html")


@app.get("/api/health")
def health():
    info = {"status": "ok", "model": getattr(app.state.model, "model", "custom"),
            "llm_configured": bool(getattr(app.state.model, "api_key", True))}
    if settings.public_demo:
        info["demo_admin_token"] = settings.admin_token
    return info


# -------------------------------------------------------------- customer API
@app.post("/api/conversations")
def new_conversation():
    cid = uuid.uuid4().hex[:12]
    with db.connect() as conn:
        conn.execute("INSERT INTO conversations (id, started_at) VALUES (?, ?)", (cid, db.iso(db.now())))
    with _sessions_guard:
        _sessions[cid] = Session(conversation_id=cid)
        while len(_sessions) > MAX_SESSIONS:
            old, _ = _sessions.popitem(last=False)
            _busy.pop(old, None)
    return {"conversation_id": cid, "greeting": GREETING}


@app.post("/api/chat")
def chat(body: ChatIn, request: Request):
    _rate_limit(request)
    session = _get_session(body.conversation_id)
    cid = body.conversation_id
    with _sessions_guard:
        started = _busy.get(cid)
        # The timeout frees a conversation whose client disconnected before streaming began.
        if started and time.monotonic() - started < BUSY_TIMEOUT:
            raise HTTPException(409, "Still answering your previous message.")
        _busy[cid] = time.monotonic()

    def stream():
        try:
            for event in run_turn(app.state.model, session, body.message):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        except Exception:  # never leak stack traces to the customer
            yield f"data: {json.dumps({'type': 'error', 'message': 'Something went wrong. Please try again.'})}\n\n"
        finally:
            _busy.pop(cid, None)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/conversations/{conversation_id}/rating")
def rate(conversation_id: str, body: RatingIn):
    with db.connect() as conn:
        cur = conn.execute("UPDATE conversations SET rating = ?, resolved = ? WHERE id = ?",
                           (body.rating, int(body.rating >= 4), conversation_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Conversation not found")
    return {"ok": True}


# ----------------------------------------------------------------- admin API
admin = [Depends(require_admin)]


@app.get("/api/admin/metrics", dependencies=admin)
def metrics():
    with db.connect() as conn:
        c = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(turns),0) turns, COALESCE(SUM(tool_calls),0) tools, "
            "COALESCE(SUM(escalated),0) esc, COALESCE(SUM(customer_id IS NOT NULL),0) verified, "
            "COALESCE(SUM(total_latency_ms),0) lat, AVG(rating) rating, "
            "COALESCE(SUM(prompt_tokens + completion_tokens),0) tokens FROM conversations WHERE turns > 0"
        ).fetchone()
        r = conn.execute(
            "SELECT COALESCE(SUM(status='approved' AND reason != 'cancelled'),0) auto, "
            "COALESCE(SUM(status='pending_review'),0) pending, "
            "COALESCE(SUM(CASE WHEN status='approved' THEN amount END),0) refunded FROM refunds"
        ).fetchone()
        open_tickets = conn.execute("SELECT COUNT(*) FROM tickets WHERE status='open'").fetchone()[0]
        tool_rows = conn.execute(
            "SELECT substr(content, 1, instr(content, '(') - 1) name, COUNT(*) n FROM messages "
            "WHERE role='tool' GROUP BY name ORDER BY n DESC"
        ).fetchall()
    n = c["n"] or 0
    return {
        "conversations": n,
        "messages": c["turns"],
        "automation_rate": round(1 - c["esc"] / n, 3) if n else None,
        "escalation_rate": round(c["esc"] / n, 3) if n else None,
        "verification_rate": round(c["verified"] / n, 3) if n else None,
        "avg_latency_ms": int(c["lat"] / c["turns"]) if c["turns"] else None,
        "avg_tool_calls_per_message": round(c["tools"] / c["turns"], 2) if c["turns"] else None,
        "avg_rating": round(c["rating"], 2) if c["rating"] else None,
        "tokens_used": c["tokens"],
        "refunds_auto_approved": r["auto"],
        "refunds_pending_review": r["pending"],
        "refunded_usd": round(r["refunded"], 2),
        "open_tickets": open_tickets,
        "tool_usage": {row["name"]: row["n"] for row in tool_rows},
    }


@app.get("/api/admin/refunds", dependencies=admin)
def list_refunds(status: str | None = None):
    sql = ("SELECT r.*, c.name customer FROM refunds r JOIN orders o ON o.id = r.order_id "
           "JOIN customers c ON c.id = o.customer_id")
    if status:
        return _rows(sql + " WHERE r.status = ? ORDER BY r.id DESC", (status,))
    return _rows(sql + " ORDER BY r.id DESC")


@app.post("/api/admin/refunds/{refund_id}/decision", dependencies=admin)
def decide_refund(refund_id: int, body: DecisionIn):
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM refunds WHERE id = ?", (refund_id,)).fetchone()
        if r is None:
            raise HTTPException(404, "Refund not found")
        if r["status"] != "pending_review":
            raise HTTPException(409, f"Refund already {r['status']}")
        status = "approved" if body.approve else "rejected"
        conn.execute("UPDATE refunds SET status = ?, decided_at = ?, decided_by = 'admin' WHERE id = ?",
                     (status, db.iso(db.now()), refund_id))
        if body.approve:
            conn.execute("UPDATE orders SET refunded = refunded + ? WHERE id = ?", (r["gross"], r["order_id"]))
        db.audit(conn, None, "admin", f"refund_{status}", f"refund {refund_id} on {r['order_id']}")
    return {"id": refund_id, "status": status}


@app.get("/api/admin/tickets", dependencies=admin)
def list_tickets():
    return _rows("SELECT t.*, c.name customer FROM tickets t LEFT JOIN customers c ON c.id = t.customer_id "
                 "ORDER BY t.status = 'open' DESC, CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 "
                 "WHEN 'normal' THEN 2 ELSE 3 END, t.id DESC")


@app.post("/api/admin/tickets/{ticket_id}/close", dependencies=admin)
def close_ticket(ticket_id: int):
    with db.connect() as conn:
        cur = conn.execute("UPDATE tickets SET status = 'closed' WHERE id = ?", (ticket_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Ticket not found")
        db.audit(conn, None, "admin", "ticket_closed", str(ticket_id))
    return {"id": ticket_id, "status": "closed"}


@app.get("/api/admin/conversations", dependencies=admin)
def list_conversations():
    return _rows("SELECT v.*, c.name customer FROM conversations v LEFT JOIN customers c ON c.id = v.customer_id "
                 "WHERE v.turns > 0 ORDER BY v.started_at DESC LIMIT 100")


@app.get("/api/admin/conversations/{conversation_id}/messages", dependencies=admin)
def conversation_messages(conversation_id: str):
    return _rows("SELECT role, content, at FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,))


@app.post("/api/admin/reset-demo", dependencies=admin)
def reset_demo():
    """Restore the original demo orders so the next visitor gets the same scenarios."""
    db.init_db(reset=True)
    with _sessions_guard:
        _sessions.clear()
        _busy.clear()
    return {"ok": True}


@app.get("/api/admin/audit", dependencies=admin)
def audit_log():
    return _rows("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200")
