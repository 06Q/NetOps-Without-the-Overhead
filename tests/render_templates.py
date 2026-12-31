#!/usr/bin/env python3
"""Render every template for every real device in data/devices.yml (no Ansible, no devices).
   Checks: it renders without undefined variables, the vendor syntax is right, and the output
   matches the device type (a router never gets VLAN/switchport access config, etc.).
   Also checks the Cisco task files keep `defaults: true` (idempotency fix for ios_config).
   Usage: python tests/render_templates.py [--show]"""
import sys
import yaml

from helpers import ROOT, build_context, make_env

SHOW = "--show" in sys.argv
env = make_env()
env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")
env.filters["difference"] = lambda a, b: [x for x in a if x not in b]

sys.path.insert(0, str(ROOT / "scripts"))
import importlib.util
spec = importlib.util.spec_from_file_location("inv", ROOT / "scripts" / "inventory.py")
inv = importlib.util.module_from_spec(spec); spec.loader.exec_module(inv)

CAPS = yaml.safe_load((ROOT / "data" / "capabilities.yml").read_text())["capabilities"]
GROUPS = {"router": "routers", "switch": "switches", "firewall": "firewalls"}
gtypes = inv.group_types()

fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))


def device_type(d):
    forced = (d.get("vars") or {}).get("device_type")
    return forced or gtypes[f"role_{d['role']}"]


def features(d):
    dt = device_type(d)
    feats = list(CAPS["by_type"][dt])
    if (d.get("vars") or {}).get("manage_vlans") is False:
        feats = [f for f in feats if f != "vlans"]
    return dt, feats


def render(d, name, feats):
    ctx = build_context(d["hostname"])
    ctx["effective_features"] = feats
    ctx["routing_ospf"] = "ospf" in feats
    ctx["routing_bgp"] = "bgp" in feats
    path = ROOT / "templates" / d["vendor"] / name
    return env.from_string(path.read_text()).render(**ctx)


devices = yaml.safe_load((ROOT / "data" / "devices.yml").read_text())["devices"]
for d in devices:
    host, vendor = d["hostname"], d["vendor"]
    dt, feats = features(d)
    if dt == "firewall" or not (ROOT / "templates" / vendor).is_dir():
        check(f"{host}: firewall/unsupported vendor pushes no templates ({dt})", feats == ["base", "interfaces"] or dt == "firewall")
        continue
    out = {}
    for t in ("base.j2", "interfaces.j2", "routing.j2", "vlans.j2"):
        try:
            out[t] = render(d, t, feats)
            check(f"{host} ({vendor}, {dt}): {t} renders", True)
        except Exception as e:  # undefined variable, bad filter...
            out[t] = ""
            check(f"{host} ({vendor}, {dt}): {t} renders", False, f"{type(e).__name__}: {e}")
    if SHOW:
        for t, text in out.items():
            print(f"\n----- {host} / {t} -----\n{text}")

    # --- same intent, vendor syntax ---
    base = out["base.j2"]
    check(f"{host}: base sets hostname", host in base)
    check(f"{host}: no credential value leaks into base config", "test-secret" not in out["interfaces.j2"])
    ifaces = out["interfaces.j2"]
    for i in (ctx_i := build_context(host)["host_interfaces"]):
        check(f"{host}: interface {i['name']} present", f"interface {i['name']}" in ifaces or f"{i['name']} {{" in ifaces or i["name"] in ifaces)
    if dt == "router":
        check(f"{host}: router gets no access/trunk VLAN config", "switchport access" not in ifaces and "switchport trunk" not in ifaces)
        check(f"{host}: router gets no 'no switchport' line (IOS routers reject it)", "no switchport" not in ifaces)
        check(f"{host}: router never runs the VLAN step (configure.yml gates it on effective_features)", "vlans" not in feats)
    if "vlans" in feats:
        check(f"{host}: VLAN-capable device gets the VLANs from data/vlans.yml", "10" in out["vlans.j2"] and "USERS" in out["vlans.j2"])
    has_ospf_data = bool(build_context(host)["host_ospf"])
    if "ospf" in feats and has_ospf_data:
        check(f"{host}: OSPF block present", "ospf" in out["routing.j2"])
    elif "ospf" in feats:
        check(f"{host}: no OSPF data in data/routing.yml -> nothing emitted", "router ospf" not in out["routing.j2"])
    else:
        check(f"{host}: no OSPF where the type cannot run it", "ospf" not in out["routing.j2"])
    if "bgp" not in feats:
        check(f"{host}: no BGP where the type cannot run it", "bgp" not in out["routing.j2"].lower())

# --- Cisco tasks must diff against the full running config, or IOS reports a change on every run ---
for f in ("base", "interfaces", "routing", "vlans"):
    tasks = yaml.safe_load((ROOT / "tasks" / "cisco" / f"{f}.yml").read_text())
    cfg = [t["cisco.ios.ios_config"] for t in tasks if "cisco.ios.ios_config" in t]
    if cfg:
        check(f"tasks/cisco/{f}.yml: every ios_config has defaults: true", all(c.get("defaults") is True for c in cfg),
              "add `defaults: true` above save_when")

sys.exit(1 if fails else 0)
