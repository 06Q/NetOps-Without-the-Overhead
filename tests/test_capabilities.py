#!/usr/bin/env python3
"""Offline tests for tasks/common/capability_check.yml (and its effect on report.yml).
   Needs only data/capabilities.yml; no devices, Ansible or other data files."""
import copy
import sys
import yaml

from helpers import ROOT, make_env, render_value

env = make_env()
env.filters["difference"] = lambda a, b: [x for x in a if x not in b]
env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")
env.filters["dict2items"] = lambda d: [{"key": k, "value": v} for k, v in d.items()]
env.filters["flatten"] = lambda l: [y for x in l for y in (x if isinstance(x, list) else [x])]

CAPS = yaml.safe_load((ROOT / "data" / "capabilities.yml").read_text())["capabilities"]
FEATURE_TAGS = {"base": ["base"], "vlans": ["vlans"], "interfaces": ["interfaces"], "routing": ["ospf", "bgp"]}


def run(taskfile, ctx):
    for t in yaml.safe_load((ROOT / "tasks" / taskfile).read_text()):
        if "ansible.builtin.set_fact" not in t:
            continue
        local = dict(ctx)
        for k, v in (t.get("vars") or {}).items():
            local[k] = render_value(env, v, local)
        for k, v in t["ansible.builtin.set_fact"].items():
            ctx[k] = render_value(env, v, local)
    return ctx


def host(groups=("routers",), role="core", vendor="cisco", tags=("all",), caps=None, platform="iosxe", **extra):
    ctx = dict(capabilities=copy.deepcopy(caps or CAPS), group_names=list(groups), role=role, platform=platform,
               vendor=vendor, ansible_run_tags=list(tags), inventory_hostname="h1")
    ctx.update(extra)
    return run("common/capability_check.yml", ctx)


fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     got  {got!r}\n     want {want!r}"))


# --- what each device type can do ---
r = host(("routers",))
check("router: effective", r["effective_features"], ["base", "interfaces", "ospf", "bgp"])
check("router: VLANs / MAC table not applicable", r["na_features"], ["vlans", "mac_table"])
check("router: VLAN + MAC show commands skipped", r["skipped_command_keys"], ["vlans", "mac_table"])

r = host(("switches",))
check("switch: effective", r["effective_features"], ["base", "vlans", "interfaces", "mac_table"])
check("switch: OSPF/BGP not applicable", r["na_features"], ["ospf", "bgp"])

r = host(("switches",), device_type="l3_switch")
check("device_type override: l3_switch runs OSPF but not BGP", (r["device_type"], r["na_features"]), ("l3_switch", ["bgp"]))

r = host(("firewalls",))
check("firewall: no VLANs, routing or MAC table", r["effective_features"], ["base", "interfaces"])

# --- per-device and per-platform limits ---
check("manage_vlans: false removes vlans (core-01 case)",
      host(("switches",), manage_vlans=False)["effective_features"], ["base", "interfaces", "mac_table"])
check("capability_exclude removes a feature",
      host(("routers",), capability_exclude=["bgp"])["effective_features"], ["base", "interfaces", "ospf"])
c = copy.deepcopy(CAPS); c["platform_unsupported"]["juniper"] = ["ospf"]
check("platform_unsupported removes a feature for that vendor only",
      (host(("routers",), vendor="juniper", caps=c)["effective_features"], host(("routers",), vendor="cisco", caps=c)["effective_features"]),
      (["base", "interfaces", "bgp"], ["base", "interfaces", "ospf", "bgp"]))
c = copy.deepcopy(CAPS); c["platform_unsupported"]["veos"] = ["mac_table"]
check("platform_unsupported also matches the platform name",
      (host(("switches",), vendor="arista", platform="veos", caps=c)["effective_features"],
       host(("switches",), vendor="arista", platform="eos", caps=c)["effective_features"]),
      (["base", "vlans", "interfaces"], ["base", "vlans", "interfaces", "mac_table"]))
c = copy.deepcopy(CAPS); c["by_role"] = {"lab-edge": ["base", "interfaces"]}
check("by_role wins over by_type", host(("routers",), role="lab-edge", caps=c)["effective_features"], ["base", "interfaces"])
r = host(("servers",))
check("unknown device type has no features (the fail task stops the run)", (r["device_type"], r["effective_features"]), ("unknown", []))

# --- what a run asks for ---
check("--tags all on a router: VLANs unsupported",
      host(("routers",), feature_tags=FEATURE_TAGS)["unsupported_features"], ["vlans"])
check("--tags all on a switch: routing unsupported",
      host(("switches",), feature_tags=FEATURE_TAGS)["unsupported_features"], ["ospf", "bgp"])
check("--tags vlans on a router: only VLANs wanted, so only VLANs unsupported",
      host(("routers",), tags=("vlans",), feature_tags=FEATURE_TAGS)["unsupported_features"], ["vlans"])
check("--tags routing on a router: nothing unsupported",
      host(("routers",), tags=("routing",), feature_tags=FEATURE_TAGS)["unsupported_features"], [])
check("--tags vlans on a switch: nothing unsupported",
      host(("switches",), tags=("vlans",), feature_tags=FEATURE_TAGS)["unsupported_features"], [])
check("wanted_features=[] (read-only run): never unsupported",
      host(("routers",), wanted_features=[])["unsupported_features"], [])
check("provision on a router: base ok, VLANs unsupported",
      host(("routers",), wanted_features=["base", "vlans"])["unsupported_features"], ["vlans"])

# --- report: N/A instead of misleading zeros / false BGP warnings ---
def report_ctx(**kw):
    c = dict(vendor="cisco", role="access", inventory_hostname="sw1", reachable=True, collect_ok=True,
             collect_errors=[], host_bgp={"neighbors": [{"ip": "10.0.0.1"}]},
             health_thresholds=dict(cpu_warn=70, cpu_crit=90, mem_warn=70, mem_crit=90),
             device_health=dict(cpu=10, memory=20, interfaces_down=0, ospf_neighbors=0, bgp_established=0))
    c.update(kw)
    return run("common/report.yml", c)

sw = host(("switches",))
c = report_ctx(effective_features=sw["effective_features"], na_features=sw["na_features"], device_type=sw["device_type"])
rep = c["report"]
check("report: switch shows OSPF/BGP as N/A", (rep["routing"]["ospf_neighbors"], rep["routing"]["bgp_neighbors"]), ("N/A", "N/A"))
check("report: no false 'BGP 0/1' warning on a switch", (rep["status"], rep["issues"]), ("OK", []))
check("report: lists what is not applicable", (rep["device_type"], rep["not_applicable"]), ("switch", ["ospf", "bgp"]))
rt = host(("routers",))
c = report_ctx(effective_features=rt["effective_features"], na_features=rt["na_features"], device_type=rt["device_type"])
check("report: router still warns when BGP sessions are missing", c["report"]["status"], "WARNING")
c = report_ctx()  # playbook that has not run the capability check yet: old behaviour
check("report: without a capability check it behaves as before", c["report"]["status"], "WARNING")

# --- templates only emit config the device type supports (all three vendors) ---
def render(vendor, name, **ctx):
    return env.from_string((ROOT / "templates" / vendor / name).read_text()).render(**ctx)


IFACES = [{"name": "Fa0/1", "mode": "access", "access_vlan": 10},
          {"name": "Fa0/2", "mode": "trunk", "allowed_vlans": [10, 20]},
          {"name": "Fa1/0", "mode": "routed", "ip": "10.1.0.1/30"}]
VLAN_TOKEN = {"cisco": "switchport access vlan 10", "arista": "switchport access vlan 10",
              "juniper": "interface-mode access"}
ROUTED_TOKEN = {"cisco": "ip address 10.1.0.1 255.255.255.252", "arista": "ip address 10.1.0.1/30",
                "juniper": "family inet address 10.1.0.1/30"}
OSPF = {"process_id": 1, "router_id": "1.1.1.1", "areas": [{"id": 0, "interfaces": ["Fa1/0"]}]}
BGP = {"asn": 65001, "router_id": "1.1.1.1", "neighbors": [{"ip": "10.1.0.2", "remote_as": 65002}]}
OSPF_TOKEN = {"cisco": "router ospf 1", "arista": "router ospf 1", "juniper": "protocols ospf"}
BGP_TOKEN = {"cisco": "router bgp 65001", "arista": "router bgp 65001", "juniper": "protocols bgp"}

for v in ("cisco", "arista", "juniper"):
    sw = render(v, "interfaces.j2", host_interfaces=IFACES, effective_features=["base", "vlans", "interfaces"])
    rt = render(v, "interfaces.j2", host_interfaces=IFACES, effective_features=["base", "interfaces", "ospf", "bgp"])
    old = render(v, "interfaces.j2", host_interfaces=IFACES)
    check(f"{v} interfaces: VLAN-capable type gets access/trunk config", VLAN_TOKEN[v] in sw, True)
    check(f"{v} interfaces: router skips access/trunk with a note", (VLAN_TOKEN[v] in rt, "skipped: VLANs are not supported" in rt), (False, True))
    check(f"{v} interfaces: router keeps its routed port", ROUTED_TOKEN[v] in rt, True)
    check(f"{v} interfaces: no capability check = old behaviour", VLAN_TOKEN[v] in old, True)

    both = render(v, "routing.j2", host_ospf=OSPF, host_bgp=BGP)
    no_bgp = render(v, "routing.j2", host_ospf=OSPF, host_bgp=BGP, routing_ospf=True, routing_bgp=False)
    no_ospf = render(v, "routing.j2", host_ospf=OSPF, host_bgp=BGP, routing_ospf=False, routing_bgp=True)
    none = render(v, "routing.j2", host_ospf=OSPF, host_bgp=BGP, routing_ospf=False, routing_bgp=False)
    check(f"{v} routing: both by default", (OSPF_TOKEN[v] in both, BGP_TOKEN[v] in both), (True, True))
    check(f"{v} routing: BGP left out where unsupported", (OSPF_TOKEN[v] in no_bgp, BGP_TOKEN[v] in no_bgp), (True, False))
    check(f"{v} routing: OSPF left out where unsupported", (OSPF_TOKEN[v] in no_ospf, BGP_TOKEN[v] in no_ospf), (False, True))
    check(f"{v} routing: nothing emitted when neither is supported", none.strip(), "")

# --- scripts/inventory.py: the lookup the playbooks use, applied to the REAL data/ and inventory/ ---
import importlib.util
spec = importlib.util.spec_from_file_location("inv", ROOT / "scripts" / "inventory.py")
inv = importlib.util.module_from_spec(spec); spec.loader.exec_module(inv)
devices = inv.load_devices()
check("real data: every device in data/devices.yml resolves to a device type", inv.capability_problems(devices), [])
bad = inv.capability_problems([{"hostname": "X1", "role": "mystery"}])
check("inventory: unknown role is reported", (len(bad), "X1" in bad[0], "mystery" in bad[0]), (1, True, True))
check("inventory: device_type var resolves it",
      inv.capability_problems([{"hostname": "X1", "role": "mystery", "vars": {"device_type": "l3_switch"}}]), [])
check("inventory: bad device_type is reported",
      len(inv.capability_problems([{"hostname": "X1", "role": "core", "vars": {"device_type": "toaster"}}])), 1)

# --- what the playbooks will actually decide for each real device ---
gtypes = inv.group_types()
GROUPS = {"router": "routers", "switch": "switches", "firewall": "firewalls"}
def real(hostname):
    d = next(x for x in devices if x["hostname"] == hostname)
    dt = (d.get("vars") or {}).get("device_type")
    grp = GROUPS[gtypes[f"role_{d['role']}"]]
    extra = {"device_type": dt} if dt else {}
    return host((grp,), role=d["role"], vendor=d["vendor"], platform=d["platform"], **extra)

r = real("core-01")
check("core-01 (router): OSPF + BGP, no VLANs", (r["device_type"], r["effective_features"]), ("router", ["base", "interfaces", "ospf", "bgp"]))
r = real("dist-01")
check("dist-01 (l3_switch): VLANs + OSPF, no BGP", (r["device_type"], r["effective_features"]), ("l3_switch", ["base", "vlans", "interfaces", "ospf", "mac_table"]))
r = real("edge-01")
check("edge-01 (router): resolves through role_edge", r["device_type"], "router")
r = real("fw-01")
check("fw-01 (cisco ASA): nothing pushed with IOS modules", (r["device_type"], r["effective_features"]), ("firewall", []))
check("fw-01: every optional show command is skipped", r["skipped_command_keys"], ["vlans", "mac_table", "ospf", "bgp"])

sys.exit(1 if fails else 0)
