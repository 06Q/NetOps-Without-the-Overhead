# Device capabilities

Not every device type can configure or validate every feature: a router has no VLAN database, an
access switch does not run BGP, a firewall has neither. The playbooks check this first, so they never
push or check something the device cannot do.

## How it works

1. `data/capabilities.yml` lists the features each **device type** supports
   (`base, vlans, interfaces, ospf, bgp, mac_table`).
2. The device type is the `device_type` var if set, else the group the device's role belongs to in
   `inventory/groups.yml` (`routers` / `switches` / `firewalls`). `by_role` can override per role.
3. `tasks/common/capability_check.yml` runs in `configure.yml`, `provision.yml`, `validate.yml` and `troubleshoot.yml` and sets:

| Variable | Meaning |
|---|---|
| `device_type` | router, switch, l3_switch, firewall |
| `effective_features` | what this device can configure and validate |
| `unsupported_features` | features this run asks for that the device cannot do |
| `na_features` | features that do not apply to this device (N/A in the report) |

4. Tasks are gated with `when: "'vlans' in effective_features"`. `templates/interfaces.j2` leaves out
   access/trunk ports where VLANs are unsupported, `templates/routing.j2` leaves out OSPF/BGP where
   unsupported, and the `collect.yml` tasks do not send show commands the type cannot run.

## Modes

- **skip** (default): unsupported work is skipped with a message; the rest of the run continues.
- **strict**: `-e capability_mode=strict` stops the run when a selected tag asks for something the device
  cannot do, e.g. `configure.yml --tags vlans -e capability_mode=strict` fails on routers.
  `validate.yml` is read-only, so strict never applies to it.
- An unknown device type stops the run with a clear message. `python scripts/inventory.py --verify`
  reports the same problem before any run.

## Per-device tweaks

In `data/devices.yml` (`vars:` are copied into `inventory/hosts.yml`) or `host_vars`:

```yaml
vars:
  device_type: l3_switch      # a switch that also routes
  capability_exclude: [bgp]   # this one device does not do BGP
  manage_vlans: false         # older switch, e.g. router with a switch module: removes vlans
```

Vendor or platform limits go under `platform_unsupported` in `data/capabilities.yml`; keys can be a vendor (`cisco`) or a platform (`asa`, `veos`). A new device type
is one new line under `by_type`; no playbook changes.

## Current lab

| Device | Role | Type | Features |
|---|---|---|---|
| core-01 | core | router | base, interfaces, ospf, bgp |
| edge-01 | edge | router | base, interfaces, ospf, bgp |
| dist-01 | distribution | l3_switch (devices.yml `vars`) | base, vlans, interfaces, ospf, mac_table |
| fw-01 | firewall | firewall, platform asa | none (blocked until ASA templates exist) |
