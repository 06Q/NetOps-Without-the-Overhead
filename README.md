# network-automation

Multi-vendor (Cisco IOS-XE, Juniper Junos, Arista EOS) network automation built on
**data -> templates -> Ansible -> Git**.

You describe *intent* ("VLAN 10 is called USERS") in YAML. Vendor-specific commands live only in
`templates/<vendor>/` and `tasks/<vendor>/`.

```
network-automation/
├── data/            SOURCE OF TRUTH: devices, vlans, interfaces, routing, capabilities (no vendor commands)
├── inventory/       hosts.yml (GENERATED from data/devices.yml) + groups.yml (hand-written, sets the device TYPE)
│   └── group_vars/  all.yml (services, thresholds, secrets via env), routers/switches, per-vendor connection + show commands
├── templates/       <vendor>/{vlans,interfaces,base,routing}.j2
├── tasks/           common/ (vendor-neutral logic) and <vendor>/ (push, backup, collect, gather_vlans)
├── playbooks/       provision, configure, backup, validate, troubleshoot
├── scripts/         inventory.py  (devices.yml -> inventory)
├── backups/         running configs, one file per device, tracked in Git
├── reports/         troubleshoot/validate output (git-ignored)
└── tests/           offline tests + CI-friendly checks
```

## Setup

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
ansible-galaxy collection install -r requirements.yml
```

### Secrets
Credentials are read from the environment; nothing secret is stored in the repo.

```bash
export NET_USER=automation
export NET_PASSWORD=...
export NET_ENABLE_PASSWORD=...      # Cisco/Arista enable (empty if you log in at privilege 15)
export NET_SNMP_COMMUNITY=...       # needed for base config
export NET_TACACS_KEY=...           # only if aaa_enabled: true
```
For anything beyond a lab, move these into `ansible-vault` and set `ansible_password` etc. in a vaulted vars file.

## Daily workflow

```bash
# 1. edit data/*.yml  (add a device? then:  python scripts/inventory.py --write)
git diff                                              # review the intent change
ansible-playbook playbooks/configure.yml --check --diff
ansible-playbook playbooks/configure.yml              # preflight -> capability check -> backup -> change -> validate
git add -A && git commit
```

| Playbook | Purpose |
|---|---|
| `provision.yml` | New device: capability check, backup, base config (NTP/DNS/syslog/SNMP/AAA), VLANs (where supported), validate |
| `configure.yml` | Desired state: `--tags base,vlans,interfaces,routing`, `--limit host`, `-e rollout_batch=2` |
| `backup.yml` | `backups/<host>.cfg`; `-e git_commit_backups=true` commits them |
| `validate.yml` | Reachability, **VLAN drift**, health; fails on drift / CRITICAL |
| `troubleshoot.yml` | Universal health report per device in `reports/` |

Drift example (`validate.yml`): `⚠ VLAN 40 is unauthorized`. Reserved VLANs are ignored via `drift_ignore_vlans`.

Troubleshoot report (`reports/core-01.yml`):
```yaml
device: core-01
status: WARNING
health: {reachable: true, cpu: 32, memory: 61}
interfaces: {down: 2}
routing: {ospf_neighbors: 2, bgp_neighbors: 4}
issues: [2 managed interface(s) down]
```
Status rules: CRITICAL = unreachable / collection failed / CPU or memory over `*_crit`;
WARNING = over `*_warn`, a managed interface down, or fewer BGP sessions up than `data/routing.yml` declares.
Thresholds live in `inventory/group_vars/{all,routers,switches}.yml`.

## Device capabilities (what each device type can configure / validate)
Not every device type can do every job: a router has no VLAN database, an access switch does not run BGP, a
firewall has neither. `data/capabilities.yml` lists the features each type supports
(`base, vlans, interfaces, ospf, bgp, mac_table`) and `tasks/common/capability_check.yml` runs near the start of
`configure`, `provision`, `validate` and `troubleshoot`. It sets:

| Variable | Meaning |
|---|---|
| `device_type` | `device_type` var if set, else the group the role sits under in `inventory/groups.yml` (`routers` / `switches` / `firewalls`) |
| `effective_features` | what this device can configure and validate (role or type, minus vendor/platform/per-host limits) |
| `unsupported_features` | features this run asks for that the device cannot do |
| `na_features` | features that do not apply to this device (shown as N/A in the report) |

Tasks are gated with `when: "'vlans' in effective_features"`; the vendor `interfaces.j2` / `routing.j2` templates
leave out access/trunk ports and OSPF/BGP the device cannot do; and show commands the type cannot run (e.g.
`show vlan` on a router) are not sent, so they no longer show up as "command(s) failed".

- **skip (default):** unsupported work is skipped with a message and the rest of the run continues.
- **strict:** `-e capability_mode=strict` stops the run when a selected tag asks for something the device cannot do,
  e.g. `configure.yml --tags vlans -e capability_mode=strict` fails on routers. (`validate` / `troubleshoot` are
  read-only, so strict never applies to them.)
- **Unknown type:** the run stops with a clear message. `python scripts/inventory.py --verify` reports it before any run.

Current lab: `core-01`, `edge-01` = router; `dist-01` = `l3_switch` (set in `data/devices.yml`, because it routes);
`fw-01` (Cisco ASA) = firewall with `asa: [base, interfaces]` blocked in `platform_unsupported`, because the cisco
templates are IOS syntax and use `cisco.ios` modules. Delete that line once ASA templates/tasks exist.

Per-device tweaks go in `data/devices.yml` under `vars:` (copied into `hosts.yml`) or in `inventory/host_vars/`:
`device_type: l3_switch`, `capability_exclude: [bgp]`, `manage_vlans: false`. A new device type is one new line
under `by_type`. See `docs/capabilities.md`.

## Safety built in
- Preflight reachability + credential checks before touching anything.
- Backup before every change (`check_mode: false`, so it also runs in `--check`).
- `serial` rollout (one device at a time) and `max_fail_percentage: 0`: a failure stops the rollout.
- `save_when: modified` on Cisco/Arista; Junos commits with a comment.
- AAA is **off** by default (`aaa_enabled: false`); test it on a lab device first.
- `no_log` on base-config tasks (they contain SNMP/TACACS secrets).

## Adding a vendor
1. `group_vars/<vendor>.yml`: `ansible_network_os`, connection, `show_commands`.
2. `templates/<vendor>/{vlans,interfaces,base,routing}.j2`.
3. `tasks/<vendor>/{vlans,interfaces,base,routing,backup,gather_vlans,collect}.yml`
   (copy an existing vendor; `collect.yml` must set `collect_ok`, `outputs`, `device_health`).
4. Add sample `show` output for the vendor to `tests/test_parsers.py`, then run it.

## Tests (no devices or Ansible needed)
```bash
python scripts/inventory.py --verify   # hosts.yml matches devices.yml; every device resolves to a device type
python tests/test_capabilities.py         # capability check, N/A reporting, templates, real-device types
python tests/render_templates.py --show   # render every template for every lab device; checks device-type rules and `defaults: true` on Cisco tasks
python tests/test_parsers.py              # health regexes vs. sample show output
python tests/test_logic.py                # drift detection + status rules
```
CI (`.github/workflows/ci.yml`) runs these plus yamllint, ansible-lint and `--syntax-check`.

## Known limitations / things to verify on your gear
- **Not yet run against real devices.** Templates, parsers and logic are tested offline against sample
  output; module options and show-command output vary by platform and software version. Try a lab device first.
- Health parsers are regex-based. For richer data, swap in `ansible.netcommon.cli_parse` with ntc-templates/Genie.
- `junos_vlans` / `ios_vlans` / `eos_vlans` assume L2 VLAN support; routers are now skipped by the capability check
  (a router with a switch module still needs `device_type: l3_switch` or `manage_vlans: false`).
- The capability matrix is only as good as `data/capabilities.yml`: review it against your real gear.
- `routing.yml` tasks run when OSPF *or* BGP is supported; the templates use `routing_ospf` / `routing_bgp` to leave out the unsupported half.
- Secrets in configs: Cisco/Arista store TACACS keys/SNMP communities in a form that may not diff cleanly, and
  backups contain the running config. Keep the repo private; consider scrubbing before commit.
- Junos eBGP needs import/export policies to actually advertise routes; the template only builds sessions.
- Junos: consider `confirm: 5` + `confirm_commit` for commit-confirmed safety.
- Interface errors are not collected yet (only up/down); add vendor `show_commands` + parsers to extend.

## Roadmap
Phases 1-7 from the design: foundation, inventory, configuration, provisioning, validation, operations
(backup / troubleshoot / drift), GitOps (CI included; add branch protection + required review).
Later, replace `data/*.yml` with NetBox / Nautobot / ServiceNow via a dynamic inventory + vars plugin;
the templates and tasks don't change.
