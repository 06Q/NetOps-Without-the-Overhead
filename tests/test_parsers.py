#!/usr/bin/env python3
"""Offline tests for the health parsers in tasks/<vendor>/collect.yml.
   Feeds sample `show` output into the 'derive health metrics' task and checks the numbers.
   No devices or Ansible needed.  Run from anywhere: python tests/test_parsers.py"""
import sys
import yaml

from helpers import ROOT, build_context, make_env, render_value

env = make_env()
env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     got  {got!r}\n     want {want!r}"))


def health(vendor, host, outputs, ctx=None):
    """Run the 'derive health metrics' task of a vendor against fake command outputs."""
    ctx = ctx or build_context(host)
    ctx["outputs"] = outputs
    tasks = yaml.safe_load((ROOT / "tasks" / vendor / "collect.yml").read_text())
    task = next(t for t in tasks if "derive health metrics" in t["name"])
    local = dict(ctx)
    for k, v in task["vars"].items():
        local[k] = render_value(env, v, local)
    out = {k: render_value(env, v, local) for k, v in task["ansible.builtin.set_fact"]["device_health"].items()}
    return {k: int(v) for k, v in out.items()}  # Ansible turns these into ints; plain Jinja leaves strings


# ---------------- Cisco IOS / IOS-XE (core-01: Gi0/1-3/3 are the managed ports in the lab) ----------------
# core-01 is only managed on the interfaces listed in data/interfaces.yml, so we pick those names dynamically.
ctx = build_context("core-01")
managed = ctx["managed_interfaces"]
SHOW_IF = "Interface              IP-Address      OK? Method Status                Protocol\n"
SHOW_IF += "GigabitEthernet0/0     192.168.123.12  YES NVRAM  up                    up\n"
for name in managed:
    SHOW_IF += f"{name:<22} unassigned       YES unset  administratively down down\n"
SHOW_IF += "GigabitEthernet3/3     unassigned      YES unset  down                  down\n"  # unmanaged: must be ignored

CISCO = dict(
    cpu="CPU utilization for five seconds: 12%/3%; one minute: 9%; five minutes: 8%",
    memory="Processor Pool Total:  200000000 Used:  100000000 Free:  100000000",
    interfaces=SHOW_IF,
    ospf="Neighbor ID  Pri  State  Dead Time  Address  Interface\n10.255.0.3  1  FULL/DR  00:00:33  10.1.1.2  Gi0/1\n",
    bgp=("BGP router identifier 10.255.0.1, local AS number 65001\n"
         "Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd\n"
         "10.1.0.2        4        65002      10      10        5    0    0 00:05:00        3\n"),
)
h = health("cisco", "core-01", CISCO)
check("cisco: cpu from 'five seconds' line", h["cpu"], 12)
check("cisco: memory percent = used/total", h["memory"], 50)
check("cisco: only MANAGED interfaces that are down are counted", h["interfaces_down"], len(managed))
check("cisco: OSPF FULL neighbour counted", h["ospf_neighbors"], 1)
check("cisco: established BGP neighbour (numeric prefix count) counted", h["bgp_established"], 1)

CISCO_BAD = dict(CISCO, bgp=CISCO["bgp"].replace("00:05:00        3", "never    Active"), ospf="")
h = health("cisco", "core-01", CISCO_BAD)
check("cisco: BGP in Active state is not counted", h["bgp_established"], 0)
check("cisco: no OSPF output means 0 neighbours", h["ospf_neighbors"], 0)

up = SHOW_IF.replace("administratively down down", "up                    up  ")
h = health("cisco", "core-01", dict(CISCO, interfaces=up))
check("cisco: managed interfaces all up -> 0 down", h["interfaces_down"], 0)

# ---------------- Arista EOS (dist-01) ----------------
ctx = build_context("dist-01")
managed = ctx["managed_interfaces"]
ARISTA_IF = "Interface              IP Address            Status     Protocol         MTU\n"
for name in managed:
    ARISTA_IF += f"{name:<22} 10.1.1.2/30           up         up              1500\n"
ARISTA_IF += "Ethernet99              unassigned            down       down            1500\n"  # unmanaged
ARISTA = dict(
    cpu="%Cpu(s):  3.1 us,  1.0 sy,  0.0 ni, 95.0 id,  0.5 wa,  0.0 hi,  0.4 si,  0.0 st",
    memory="Total memory:   4000000 kB\nFree memory:    1000000 kB",
    interfaces=ARISTA_IF,
    ospf="Neighbor ID  Instance  VRF  Pri State  Dead Time  Address  Interface\n10.255.0.1  1  default  1  FULL/DR  00:00:35  10.1.1.1  Ethernet1\n",
    bgp="BGP summary information for VRF default\nNeighbor  V  AS  MsgRcvd  MsgSent  InQ OutQ Up/Down State  PfxRcd PfxAcc\n10.1.0.2  4  65002  5  5  0  0  00:01:00 Estab  1  1\n",
)
h = health("arista", "dist-01", ARISTA)
check("arista: cpu = 100 - idle", h["cpu"], 5)
check("arista: memory = (total-free)/total", h["memory"], 75)
check("arista: unmanaged down port ignored", h["interfaces_down"], 0)
check("arista: OSPF FULL counted", h["ospf_neighbors"], 1)
check("arista: 'Estab' BGP counted", h["bgp_established"], 1)
h = health("arista", "dist-01", dict(ARISTA, interfaces=ARISTA_IF.replace("up         up ", "down       down", 1)))
check("arista: managed port down is counted", h["interfaces_down"], 1)

# ---------------- Juniper (design only: no Juniper device in the lab) ----------------
# There is no Juniper host in data/devices.yml, so reuse core-01's context with Juniper port names.
PORTS = ["ge-0/0/0", "ge-0/0/1"]
ctx = build_context("core-01")
ctx["managed_interfaces"] = PORTS
ctx["managed_interface_regex"] = r"^(?:" + "|".join(PORTS).replace("/", "/") + r")\s.*\sdown"
JUNOS_IF = "Interface   Admin Link Proto Local Remote\n"
for name in PORTS:
    JUNOS_IF += f"{name:<11} up    down inet  10.1.0.2/30\n"
JUNOS = dict(
    cpu="User 3 percent\nIdle 91 percent",
    memory="Memory utilization 42 percent",
    interfaces=JUNOS_IF,
    ospf="Address  Interface  State  ID  Pri  Dead\n10.1.1.1  ge-0/0/0.0  Full  10.255.0.1  128  36\n",
    bgp="Peer  AS  InPkt  OutPkt  OutQ  Flaps Last Up/Dwn State|#Active/Received\n10.1.0.1  65001  9  9  0  0  1:00 Establ\n",
)
h = health("juniper", None, JUNOS, ctx)
check("juniper: cpu = 100 - idle", h["cpu"], 9)
check("juniper: memory percent", h["memory"], 42)
check("juniper: managed ports with link down counted", h["interfaces_down"], 2)
check("juniper: OSPF Full counted", h["ospf_neighbors"], 1)
check("juniper: Establ BGP counted", h["bgp_established"], 1)

sys.exit(1 if fails else 0)
