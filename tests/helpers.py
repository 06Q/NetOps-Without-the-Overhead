"""Offline stand-ins for the bits of Ansible the templates/parsers rely on."""
import ast
import ipaddress
import json
import re
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _ipaddr(value, query=None):
    iface = ipaddress.ip_interface(value)
    if query == "address":
        return str(iface.ip)
    if query == "netmask":
        return str(iface.netmask)
    return str(iface)


def _regex_findall(value, pattern, ignorecase=False, multiline=False):
    flags = (re.I if ignorecase else 0) | (re.M if multiline else 0)
    return re.findall(pattern, str(value), flags)


def make_env(**kw):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True,
                             keep_trailing_newline=True, **kw)
    env.filters["ansible.utils.ipaddr"] = _ipaddr
    env.filters["regex_escape"] = re.escape
    env.filters["regex_findall"] = _regex_findall
    env.filters["to_json"] = json.dumps
    env.filters["zip"] = lambda a, *b: list(zip(a, *b))
    env.filters["combine"] = lambda a, *b: {**a, **{k: v for d in b for k, v in d.items()}}
    env.globals["lookup"] = lambda *a, **k: "test-secret"
    return env


def render_value(env, value, ctx):
    if isinstance(value, str) and ("{{" in value or "{%" in value):
        out = env.from_string(value).render(**ctx)
        stripped = out.strip()
        if out in ("True", "False"):  # Ansible converts these too
            return out == "True"
        if stripped[:1] in "[{":
            try:  # Ansible's templar does the same: python literal first, then YAML/JSON
                return ast.literal_eval(stripped)
            except (ValueError, SyntaxError):
                try:
                    return yaml.safe_load(stripped)
                except yaml.YAMLError:
                    pass
        return out
    if isinstance(value, dict):
        return {k: render_value(env, v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render_value(env, v, ctx) for v in value]
    return value


def load_data():
    ctx = {}
    for f in sorted((ROOT / "data").glob("*.yml")):
        ctx.update(yaml.safe_load(f.read_text()))
    return ctx


def build_context(hostname):
    """Data + inventory/group_vars/all.yml + vendor group_vars, rendered for one host."""
    env = make_env()
    ctx = load_data()
    device = next(d for d in ctx["devices"] if d["hostname"] == hostname)
    ctx.update(playbook_dir=str(ROOT / "playbooks"), inventory_hostname=hostname,
               vendor=device["vendor"], role=device["role"])
    gv = ROOT / "inventory" / "group_vars"
    raw = yaml.safe_load((gv / "all.yml").read_text())
    raw.update(yaml.safe_load((gv / f"{device['vendor']}.yml").read_text()))
    pending = dict(raw)
    for _ in range(5):  # resolve vars that depend on each other
        for k, v in list(pending.items()):
            try:
                ctx[k] = render_value(env, v, ctx)
                del pending[k]
            except jinja2.UndefinedError:
                pass
    if pending:
        raise RuntimeError(f"unresolved vars: {list(pending)}")
    return ctx
