#!/usr/bin/env python3
"""Run the pure set_fact logic of the task files offline against known inputs.
   (Mini task-runner: renders `vars` + `set_fact` with Jinja; no Ansible needed.)"""
import sys
import yaml

from helpers import ROOT, build_context, make_env, render_value

env = make_env()
env.filters["difference"] = lambda a, b: [x for x in a if x not in b]
env.filters["to_nice_yaml"] = lambda v, indent=2: yaml.safe_dump(v, indent=indent, sort_keys=False)
env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")


def run(taskfile, ctx, only=None):
    for t in yaml.safe_load((ROOT / "tasks" / taskfile).read_text()):
        if "ansible.builtin.set_fact" not in t or (only and only not in t["name"]):
            continue
        local = dict(ctx)
        for k, v in (t.get("vars") or {}).items():
            local[k] = render_value(env, v, local)
        for k, v in t["ansible.builtin.set_fact"].items():
            ctx[k] = render_value(env, v, local)
    return ctx


fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     got  {got!r}\n     want {want!r}"))


def health_ctx(host="core-01", **health):
    c = build_context(host)
    base = dict(cpu=30, memory=50, interfaces_down=0, ospf_neighbors=1, bgp_established=1)
    base.update(health)
    c.update(reachable=True, collect_ok=True, device_health=base)
    return c


# --- VLAN drift: the example from the design doc (VLAN 40 is unauthorized) ---
ctx = build_context("core-01")
ctx["_vlans"] = {"gathered": [
    {"vlan_id": 1, "name": "default"}, {"vlan_id": 10, "name": "USERS"}, {"vlan_id": 20, "name": "SERVERS"},
    {"vlan_id": 30, "name": "VOICE"}, {"vlan_id": 40, "name": "TEMP"}, {"name": "no-id-vlan"}]}
run("common/normalise_vlans.yml", ctx)
check("normalise: drops entries without id", [v["id"] for v in ctx["actual_vlans"]], [1, 10, 20, 30, 40])
run("common/vlan_drift.yml", ctx)
check("drift: unauthorized", [int(x) for x in ctx["vlan_drift"]["unauthorized"]], [40])
check("drift: missing", ctx["vlan_drift"]["missing"], [])

ctx["_vlans"] = {"gathered": [{"vlan_id": 10, "name": "USER"}, {"vlan_id": 20, "name": "SERVERS"}, {"vlan_id": 1002, "name": "x"}]}
run("common/normalise_vlans.yml", ctx)
run("common/vlan_drift.yml", ctx)
check("drift: missing 30", [int(x) for x in ctx["vlan_drift"]["missing"]], [30])
check("drift: ignored reserved vlan", ctx["vlan_drift"]["unauthorized"], [])
check("drift: rename detected", ctx["vlan_drift"]["renamed"], ["VLAN 10 is named USER, expected USERS"])

# --- health status ---
c = health_ctx(); run("common/report.yml", c)
check("status OK", c["report"]["status"], "OK")
c = health_ctx(memory=61, interfaces_down=2, ospf_neighbors=2); run("common/report.yml", c)
check("status WARNING (2 interfaces down)", (c["report"]["status"], c["report"]["issues"]), ("WARNING", ["2 managed interface(s) down"]))
c = health_ctx(bgp_established=0); run("common/report.yml", c)
check("status WARNING (BGP missing)", c["report"]["status"], "WARNING")
c = health_ctx(cpu=95); run("common/report.yml", c)
check("status CRITICAL (cpu)", c["report"]["status"], "CRITICAL")
c = build_context("core-01"); c.update(reachable=False); run("common/report.yml", c)
check("status CRITICAL (unreachable)", (c["report"]["status"], c["report"]["issues"]), ("CRITICAL", ["device unreachable"]))
# --- per-command collection: one bad command must not hide the rest ---
c = build_context("core-01")
c["_cmd"] = {"results": [
    {"item": {"key": "interfaces", "value": "show ip interface brief"}, "stdout": ["Gi1 up up"], "failed": False},
    {"item": {"key": "vlans", "value": "show vlan brief"}, "failed": True, "msg": "% Ambiguous command"},
    {"item": {"key": "cpu", "value": "show cpu"}, "stdout": ["five seconds: 5%/0%"], "failed": False}]}
run("common/record_collection.yml", c)
check("record: outputs per command", c["outputs"], {"interfaces": "Gi1 up up", "vlans": "", "cpu": "five seconds: 5%/0%"})
check("record: failed commands listed", c["collect_errors"], ["show vlan brief"])
check("record: ok when at least one command worked", c["collect_ok"], True)
c["_cmd"] = {"results": [{"item": {"key": "vlans", "value": "show vlan brief"}, "failed": True, "msg": "x"}]}
run("common/record_collection.yml", c)
check("record: not ok when every command failed", c["collect_ok"], False)
c = health_ctx(); c["collect_errors"] = ["show vlan brief"]; run("common/report.yml", c)
check("status WARNING (a command failed)", (c["report"]["status"], c["report"]["issues"]), ("WARNING", ["command(s) failed: show vlan brief"]))
sys.exit(1 if fails else 0)
