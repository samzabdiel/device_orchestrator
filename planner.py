"""Goal -> validated DAG of atomic tasks."""
import datetime, json, os, re
from graphlib import TopologicalSorter, CycleError
from capabilities import REGISTRY, HAS_LLM, llm, parse_json

REF = re.compile(r"\{\{\s*(\w+)\.(\w+)\s*\}\}")

PROMPT = """You plan tasks for a phone/PC agent. Reply with only JSON:
{"tasks":[{"id":"t1","capability":"...","args":{},"depends_on":[],"when":null}]}
Rules:
- One capability per task. Independent tasks share no dependency so they run in parallel.
- Use earlier output as "{{t1.field}}", only fields listed for that capability.
- "when" is null, "{{t1.field}}" or "!{{t1.field}}". A task whose dependency is skipped is also skipped.
- Never invent names, numbers or addresses: look them up or use user.ask.
- Use llm.extract to choose from or pull values out of raw results.
- Tell the user the outcome with notify.user, including the failure case.

Capabilities (name(inputs) -> outputs):
"""

def validate(tasks):
    ids = [t["id"] for t in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate task ids")
    by_id = {t["id"]: t for t in tasks}
    for t in tasks:
        cap = REGISTRY.get(t["capability"])
        if not cap:
            raise ValueError(f"unknown capability {t['capability']}")
        args = t.setdefault("args", {})
        required = {i for i in cap.inputs if not i.endswith("?")}
        allowed = {i.rstrip("?") for i in cap.inputs}
        if required - set(args) or set(args) - allowed:
            raise ValueError(f"{t['id']}: {cap.name} takes {cap.inputs}")
        refs = REF.findall(json.dumps([args, t.get("when")]))
        t["depends_on"] = sorted(set(t.get("depends_on") or []) | {r[0] for r in refs})
        if set(t["depends_on"]) - set(ids):
            raise ValueError(f"{t['id']}: unknown dependency")
        for src, field in refs:
            source = by_id[src]
            outputs = REGISTRY[source["capability"]].outputs
            if outputs == ["*"]:
                outputs = source["args"].get("fields", [])
            if field not in outputs:
                raise ValueError(f"{t['id']}: {src} has no output '{field}'")
    try:
        list(TopologicalSorter({t["id"]: t["depends_on"] for t in tasks}).static_order())
    except CycleError as e:
        raise ValueError(f"cycle: {e.args[1]}")
    return tasks

def T(id, capability, deps=(), when=None, **args):
    return {"id": id, "capability": capability, "args": args, "depends_on": list(deps), "when": when}

DEMO = [
    T("t1", "memory.recall", query="dentist preference"),
    T("t2", "maps.search", query="dentist near me"),
    T("t3", "calendar.find_free", date="{date}"),
    T("t4", "llm.extract", instruction="Pick the best dentist", data=["{{t1.facts}}", "{{t2.places}}"], fields=["name", "phone"]),
    T("t5", "phone.call", ["t3"], number="{{t4.phone}}", objective="Book a dentist appointment on {date}",
      details="Free slots: {{t3.free_slots}}"),
    T("t6", "calendar.create_event", when="{{t5.booked}}", title="Dentist: {{t4.name}}", start="{date} {{t5.time}}"),
    T("t7", "reminder.create", ["t6"], text="Dentist at {{t5.time}}", at="{date} 08:00"),
    T("t8", "notify.user", ["t6"], message="Booked {{t4.name}} on {date} at {{t5.time}}"),
    T("t9", "notify.user", when="!{{t5.booked}}", message="Could not book {{t4.name}}"),
]

SCENARIOS = {
    "make a dentist appointment for saturday": DEMO,
    "email my latest resume to priya": [
        T("t1", "files.search", query="resume"), T("t2", "contacts.lookup", name="Priya"),
        T("t3", "llm.write", instruction="Write a short cover email to Priya"),
        T("t4", "email.send", to="{{t2.email}}", subject="My resume", body="{{t3.text}}", attachments="{{t1.paths}}"),
        T("t5", "notify.user", ["t4"], message="Resume sent to Priya")],
    "plan my morning and message my team": [
        T("t1", "calendar.list", date="{date}"), T("t2", "email.search", query="unread"),
        T("t3", "location.current"),
        T("t4", "maps.directions", origin="{{t3.address}}", destination="Office"),
        T("t5", "llm.write", instruction="Summarise my morning", data=["{{t1.events}}", "{{t2.emails}}", "{{t4.leave_at}}"]),
        T("t6", "chat.send", app="Slack", to="team", body="{{t5.text}}"),
        T("t7", "alarm.set", ["t4"], time="{{t4.leave_at}}", label="Leave for office")],
    "research electric scooters and save a report": [
        T("t1", "llm.research", question="Good electric scooters in India: price and range"),
        T("t2", "web.search", query="electric scooter running cost India"),
        T("t3", "llm.write", instruction="Write a short comparison report", data=["{{t1.report}}", "{{t2.results}}"]),
        T("t4", "document.create", title="Scooter report", content="{{t3.text}}"),
        T("t5", "notify.user", message="Report saved at {{t4.path}}")],
}

def plan(goal, attempts=3):
    today = datetime.date.today()
    demo = SCENARIOS.get(goal.strip().lower()) or (DEMO if not HAS_LLM and "dentist" in goal.lower() else None)
    if demo:
        sat = today + datetime.timedelta((5 - today.weekday()) % 7 or 7)
        return validate(json.loads(json.dumps(demo).replace("{date}", sat.isoformat())))
    if not HAS_LLM:
        raise ValueError("Set GROQ_API_KEY to plan your own goals, or pick an example.")
    system = PROMPT + "\n".join(f"{c.name}({', '.join(c.inputs)}) -> {', '.join(c.outputs)}: {c.description}"
                                for c in REGISTRY.values())
    prompt = f"Today is {today:%A %Y-%m-%d}.\nGoal: {goal}"
    for _ in range(attempts):
        reply = llm(system, prompt)
        try:
            return validate(parse_json(reply)["tasks"])
        except (ValueError, KeyError, TypeError) as e:
            prompt += f"\n\nYour plan:\n{reply}\nwas rejected: {e}. Fix it."
    raise RuntimeError("Could not produce a valid plan")
