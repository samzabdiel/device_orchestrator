"""Web API for the visual Device Orchestrator dashboard."""
import queue, threading, uuid, time
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from langgraph.types import Command
from capabilities import HAS_LLM, REGISTRY
from planner import SCENARIOS
from orchestrator import build
from federation import router as federation_router, register_nexus_tools

ROOT = Path(__file__).resolve().parent
api, RUNS = FastAPI(title="Device Orchestrator", version="2.1"), {}
api.include_router(federation_router)
register_nexus_tools()
slots = threading.Semaphore(4)

class Goal(BaseModel):
    goal: str = Field(min_length=3, max_length=300)
    delay: float = Field(1.5, ge=0, le=5)

def work(run, goal, delay):
    def emit(**event):
        event.setdefault("time", datetime.now(timezone.utc).isoformat())
        run["events"].append(event)
        run["updated"] = time.time()
    graph = build()
    config = {"configurable": {"thread_id": run["id"], "emit": emit, "delay": delay}, "recursion_limit": 100}
    data = {"goal": goal, "results": {}}
    run["status"] = "running"
    emit(type="phase", phase="planning", message="Turning your goal into a dependency-aware task plan.")
    try:
        while data is not None:
            waiting = None
            for chunk in graph.stream(data, config, stream_mode="updates"):
                if "plan" in chunk:
                    emit(type="plan", tasks=chunk["plan"]["tasks"])
                    emit(type="phase", phase="execution", message="Plan validated. Checking dependencies and approvals.")
                if "gate" in chunk:
                    for tid, result in chunk["gate"].get("results", {}).items():
                        emit(type="status", id=tid, **result)
                if "__interrupt__" in chunk:
                    waiting = chunk["__interrupt__"][0].value
            data = None
            if waiting:
                emit(type="ask", asks=waiting)
                run["status"] = "waiting"
                data = Command(resume=run["answers"].get(timeout=300))
                run["status"] = "running"
        run["status"] = "completed"
        emit(type="phase", phase="completed", message="All planned tasks have reached a final state.")
        emit(type="end")
    except queue.Empty:
        run["status"] = "timed_out"
        emit(type="error", message="Timed out waiting for your answer.")
    except Exception as exc:
        run["status"] = "failed"
        emit(type="error", message=f"{type(exc).__name__}: {str(exc)[:500]}")
    finally:
        run["finished"] = time.time()
        slots.release()

@api.get("/")
def home():
    return FileResponse(ROOT / "index.html")

@api.get("/federation/refresh")
def federation_refresh():
    return {"registered_nexus_capabilities": register_nexus_tools()}

@api.get("/info")
def info():
    return {"llm": HAS_LLM, "examples": list(SCENARIOS), "version": "2.1", "simulation_default": True,
            "capabilities": [{"name": c.name, "device": c.device, "inputs": c.inputs, "outputs": c.outputs,
                              "risk": c.risk, "description": c.description} for c in REGISTRY.values()]}

@api.post("/run")
def start(goal: Goal):
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "All execution slots are busy. Try again shortly.")
    rid = uuid.uuid4().hex
    run = {"id": rid, "events": [], "answers": queue.Queue(), "status": "queued", "created": time.time()}
    RUNS[rid] = run
    while len(RUNS) > 50:
        oldest = next(iter(RUNS))
        if RUNS[oldest]["status"] in ("running", "waiting", "queued"):
            break
        RUNS.pop(oldest)
    threading.Thread(target=work, args=(run, goal.goal, goal.delay), daemon=True).start()
    return {"id": rid}

@api.get("/events/{rid}")
def events(rid: str, after: int = 0):
    if rid not in RUNS:
        raise HTTPException(404, "Run not found")
    run = RUNS[rid]
    return {"events": run["events"][after:], "total": len(run["events"]), "status": run["status"]}

@api.get("/runs/{rid}")
def run_info(rid: str):
    if rid not in RUNS:
        raise HTTPException(404, "Run not found")
    r = RUNS[rid]
    return {"id": rid, "status": r["status"], "created": r["created"], "finished": r.get("finished"), "event_count": len(r["events"])}

@api.post("/answer/{rid}")
def answer(rid: str, answers: dict[str, str]):
    if rid not in RUNS:
        raise HTTPException(404, "Run not found")
    if RUNS[rid]["status"] != "waiting":
        raise HTTPException(409, "This run is not waiting for approval.")
    RUNS[rid]["answers"].put(answers)
    return {"accepted": True}
