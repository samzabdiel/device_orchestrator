"""LangGraph runtime: plan -> gate -> run (parallel) -> gate -> ... -> end"""
import itertools, json, random, sys, time
from typing import Annotated, TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, Command, interrupt
from langgraph.checkpoint.memory import InMemorySaver
from capabilities import REGISTRY, HANDLERS, execute
from planner import plan, REF

class State(TypedDict, total=False):
    goal: str
    tasks: list
    batch: list
    wave: int
    results: Annotated[dict, lambda a, b: {**a, **b}]

def resolve(value, results):
    if isinstance(value, dict):
        return {k: resolve(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, results) for v in value]
    if not isinstance(value, str):
        return value
    get = lambda m: results[m[1]]["output"][m[2]]
    whole = REF.fullmatch(value)
    return get(whole) if whole else REF.sub(lambda m: str(get(m)), value)

def plan_node(state):
    tasks = plan(state["goal"])
    print("\nPLAN")
    for t in tasks:
        print(f"  {t['id']:4}{t['capability']:24}after {t['depends_on']} {t.get('when') or ''}")
    return {"tasks": tasks}

def gate(state):
    """Pick ready tasks, skip dead branches, and pause for the human if needed."""
    old, new, ready = state.get("results", {}), {}, []
    changed = True
    while changed:
        changed = False
        done = {**old, **new}
        for t in state["tasks"]:
            tid, deps = t["id"], t["depends_on"]
            if tid in done or any(r["id"] == tid for r in ready) or not all(d in done for d in deps):
                continue
            try:
                if any(done[d]["status"] != "done" for d in deps):
                    new[tid] = {"status": "skipped"}
                elif (w := t.get("when")) and bool(resolve(w.lstrip("!"), done)) == w.startswith("!"):
                    new[tid] = {"status": "skipped"}
                else:
                    ready.append({"id": tid, "capability": t["capability"], "args": resolve(t["args"], done)})
                    continue
            except KeyError as e:
                new[tid] = {"status": "failed", "error": f"missing output {e}"}
            changed = True

    asks = [r for r in ready if r["capability"] == "user.ask" or REGISTRY[r["capability"]].risk == "confirm"]
    if asks:
        answers = interrupt(asks)          # node re-runs from the top on resume
        for a in asks:
            reply = answers.get(a["id"], "")
            if a["capability"] == "user.ask":
                new[a["id"]] = {"status": "done", "output": {"answer": reply}}
            elif reply.strip().lower() != "y":
                new[a["id"]] = {"status": "failed", "error": "denied by user"}
    wave = state.get("wave", 0) + 1
    batch = [{**r, "wave": wave} for r in ready if r["id"] not in new]
    return {"batch": batch, "wave": wave if batch else wave - 1, "results": new}

def route(state):
    if state["batch"]:
        return [Send("run", task) for task in state["batch"]]
    return "gate" if len(state["results"]) < len(state["tasks"]) else END

clock = itertools.count(1)    # one shared counter records the true start/finish order

def run(task, config):
    opts = config.get("configurable", {})
    emit = opts.get("emit", lambda **e: None)
    start = next(clock)
    emit(type="status", id=task["id"], status="running", args=task["args"])
    time.sleep(opts.get("delay", 0) * random.uniform(0.6, 1.8))     # simulated latency
    # Only retry safe actions: retrying a payment or message could do it twice.
    tries = 3 if REGISTRY[task["capability"]].risk == "safe" else 1
    for i in range(tries):
        try:
            result = {"status": "done", "output": execute(task["capability"], task["args"])}
            break
        except Exception as e:
            result = {"status": "failed", "error": str(e)}
    mode = "real" if task["capability"] in HANDLERS else "simulated"
    result.update(start=start, end=next(clock), wave=task["wave"], args=task["args"], mode=mode)
    emit(type="status", id=task["id"], **result)
    return {"results": {task["id"]: result}}

def report(tasks, results):
    print("\nEXECUTION LOG (same wave = ran in parallel)")
    ran = sorted((t for t in tasks if "start" in results[t["id"]]), key=lambda t: results[t["id"]]["start"])
    for t in ran:
        r = results[t["id"]]
        print(f"\n  wave {r['wave']} | {t['id']} {t['capability']} | {r['status']} ({r['mode']})")
        print(f"    waited for: {', '.join(t['depends_on']) or 'nothing'}")
        print(f"    input:  {json.dumps(r['args'])}")
        print(f"    output: {json.dumps(r.get('output', r.get('error')))}")
    print("\nNOT EXECUTED OR ANSWERED BY YOU")
    for t in tasks:
        if t not in ran:
            r = results[t["id"]]
            print(f"  {t['id']} {t['capability']}: {r['status']} {r.get('error', '')}")
    bad = [f"{d} -> {t['id']}" for t in ran for d in t["depends_on"]
           if results[d].get("end", 0) > results[t["id"]]["start"]]
    print("\nORDER CHECK:", f"FAILED {bad}" if bad else "passed, every task started after its dependencies finished")

def build():
    g = StateGraph(State)
    g.add_node("plan", plan_node)
    g.add_node("gate", gate)
    g.add_node("run", run)
    g.add_edge(START, "plan")
    g.add_edge("plan", "gate")
    g.add_conditional_edges("gate", route, ["run", "gate", END])
    g.add_edge("run", "gate")
    return g.compile(checkpointer=InMemorySaver())

def main():
    goal = " ".join(sys.argv[1:]) or "make a dentist appointment for saturday"
    app, config = build(), {"configurable": {"thread_id": "1"}, "recursion_limit": 100}
    state = app.invoke({"goal": goal, "results": {}}, config)
    while "__interrupt__" in state:
        answers = {}
        for a in state["__interrupt__"][0].value:
            if a["capability"] == "user.ask":
                answers[a["id"]] = input(f"\n? {a['args']['question']} ")
            else:
                answers[a["id"]] = input(f"\nAllow {a['capability']} {json.dumps(a['args'])}? [y/N] ")
        state = app.invoke(Command(resume=answers), config)
    report(state["tasks"], state["results"])

if __name__ == "__main__":
    main()
