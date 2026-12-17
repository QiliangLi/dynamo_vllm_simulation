"""Select the original customer connector or optional A2 observers at import time."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

HERE = Path(__file__).resolve().parent
DEFAULT_OD = Path("/vllm-workspace/vllm/vllm/distributed/kv_transfer/kv_connector/v1/od_kv_storage")
SIDE = "_a2_customer"
MARKER = b"# A2_OD_CUSTOMER_SELECTOR_V2"
PRE_PD_FIX = {
    "_a2_customer/adapter/worker.py": "c5140a67e666e4bc0ccde6a2c3dac019088ac17f39d69ea53a0710bbbc45e3ac",
    "_a2_customer/adapter/scheduler.py": "9c6aabbffe6d9d5e6ed976d8ec46871d5967d7a1a39aadaa78ff7a5ab98f5b05",
}
PD_FIXED_WORKER = "c03dec5910e8706090e302fac14c8d99b3d3867a05d4015ad801cd29456ccd52"
PROBE = "_a2_customer/adapter/od_timeline.py"
GET_ONLY_PROBE = "8aca99eca13be6474392488ce0a922ddb8b7471cfb10b9f0b23c69b8f3cee6f1"


def check_payload(base, *, allow_upgrade=False):
    manifest = json.loads((HERE / "manifest.json").read_bytes())
    upgrades = []
    for name, digest in manifest["files"].items():
        if base != HERE and not name.startswith(SIDE + "/"):
            continue
        if allow_upgrade and name == PROBE and not (base / name).exists():
            upgrades.insert(0, name)
            continue
        data = (base / name).read_bytes()
        current = hashlib.sha256(data).hexdigest()
        if current != digest:
            if allow_upgrade and (current == PRE_PD_FIX.get(name) or
                                  (name == PROBE and current == GET_ONLY_PROBE) or
                                  (name == "_a2_customer/adapter/worker.py" and current == PD_FIXED_WORKER)):
                upgrades.append(name)
                continue
            raise ValueError(f"Source mismatch: {base / name}")
        if name.endswith(".py"):
            compile(data, name, "exec")
    print("OD source", manifest["commit"], "verified")
    return upgrades


def registrations(data):
    result = {}
    for node in ast.walk(ast.parse(data)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register_connector" and len(node.args) == 3
                and all(isinstance(arg, ast.Constant) for arg in node.args)):
            name, module, cls = (arg.value for arg in node.args)
            if name in ("OdKvStorageConnector", "MockConnector"):
                result[name] = (module, cls)
    return result


def factory_addition(data):
    wanted = registrations((HERE / "reference/factory.py").read_bytes())
    current = registrations(data)
    missing = []
    for name, pair in wanted.items():
        if name not in current:
            missing.append(f"    KVConnectorFactory.register_connector({name!r}, {pair[0]!r}, {pair[1]!r})\n")
        elif current[name] != pair:
            raise ValueError(f"Conflicting factory registration for {name}: {current[name]}")
    if not missing:
        return b""
    return (b"\n" + MARKER + b"\nimport os as _a2_os\n"
            b'if _a2_os.environ.get("OD_INFLIGHT_ADAPT") in ("customer", "paired", "1"):\n'
            + "".join(missing).encode())


def write(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        f.write(data)
    if target.exists():
        shutil.copymode(target, f.name)
    else:
        os.chmod(f.name, 0o644)
    os.replace(f.name, target)


def install(od, action):
    side = od / SIDE
    entry = od / "__init__.py"
    factory = od.parent.parent / "factory.py"
    print("OD", od)
    if action == "rollback":
        state = json.loads((side / "backup.json").read_bytes())
        restore = []
        for path in (factory, entry):
            if path.name not in state:
                continue
            info = state[path.name]
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != info["installed"]:
                raise ValueError(f"Manual edits since installation. Preserved {path}")
            restore.append((path, info))
        for path, info in restore:
            if info["existed"]:
                write(path, (side / (path.name + ".before")).read_bytes())
            else:
                path.unlink()
        print("ROLLBACK_OK. Private files are inactive. Restart with OD_INFLIGHT_ADAPT=0.")
        return

    check_payload(HERE)
    init = entry.read_bytes() if entry.exists() else b""
    original = factory.read_bytes()
    if MARKER in init:
        upgrades = check_payload(od, allow_upgrade=True)
        state = json.loads((side / "backup.json").read_bytes())
        for path in (factory, entry):
            if path.name in state and hashlib.sha256(path.read_bytes()).hexdigest() != state[path.name]["installed"]:
                raise ValueError(f"Changed since installation: {path}")
        if upgrades:
            for name in upgrades:
                print("UPGRADE", od / name)
                if action == "apply":
                    write(od / name, (HERE / name).read_bytes())
            if action == "apply":
                check_payload(od)
            print("UPGRADED" if action == "apply" else "PREFLIGHT_OK")
        else:
            print("ALREADY_INSTALLED")
        return
    if MARKER in original or any(not isinstance(n, (ast.Pass, ast.Expr)) or
            (isinstance(n, ast.Expr) and not isinstance(n.value, ast.Constant))
            for n in ast.parse(init).body):
        raise ValueError("Existing OD package initialization needs review before switching paths.")
    if side.exists() and not (side / "backup.json").is_file():
        raise ValueError(f"Unmanaged directory {side}, left untouched.")
    updates = {entry: init + b"\n" + (HERE / "selector.py").read_bytes()}
    extra = factory_addition(original)
    if extra:
        updates[factory] = original + extra
    for path, data in updates.items():
        compile(data, str(path), "exec")
        print("PLAN", path)
    if action == "check":
        print("PREFLIGHT_OK")
        return
    shutil.copytree(HERE / SIDE, side, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    check_payload(od)
    state = {}
    for path, data in updates.items():
        if path.exists():
            shutil.copy2(path, side / (path.name + ".before"))
        state[path.name] = dict(existed=path.exists(), installed=hashlib.sha256(data).hexdigest())
    write(side / "backup.json", json.dumps(state).encode())
    changed = []
    try:
        for path, data in updates.items():
            write(path, data)
            changed.append(path)
    except OSError:
        for path in changed:
            if state[path.name]["existed"]:
                write(path, (side / (path.name + ".before")).read_bytes())
            else:
                path.unlink()
        raise
    print("INSTALLED. OD_INFLIGHT_ADAPT=customer | paired | 0 (default: 0)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--od", type=Path, default=DEFAULT_OD)
    mode = parser.add_mutually_exclusive_group(required=True)
    for action in ("check", "apply", "rollback"):
        mode.add_argument("--" + action, action="store_const", const=action, dest="action")
    args = parser.parse_args()
    install(args.od.resolve(), args.action)
