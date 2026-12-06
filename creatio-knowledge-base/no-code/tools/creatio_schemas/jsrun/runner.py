"""Run working-copy client schemas in Node and compare case expectations."""

import json
import shutil
import subprocess
from pathlib import Path

HARNESS = Path(__file__).with_name("harness.js")


def equal(expected, actual) -> bool:
    """Compare JSON values, treating booleans and numbers as distinct."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        return expected.keys() == actual.keys() and all(equal(value, actual[key]) for key, value in expected.items())
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(equal(a, b) for a, b in zip(expected, actual))
    return isinstance(expected, bool) == isinstance(actual, bool) and expected == actual


def differences(expected: dict, actual: dict, path: str = "") -> list[str]:
    failures = []
    for key, value in expected.items():
        name = f"{path}.{key}" if path else key
        if key not in actual:
            failures.append(f"{name} expected {json.dumps(value)}, got <missing>")
            continue
        got = actual[key]
        if not path and key in ("attributes", "set") and isinstance(value, dict) and isinstance(got, dict):
            failures.extend(differences(value, got, name))
        elif not path and key == "requests" and isinstance(value, list) and len(value) == len(got) and all(
            isinstance(entry, dict) for entry in value
        ):
            for index, (entry, recorded) in enumerate(zip(value, got)):
                failures.extend(differences(entry, recorded, f"requests[{index}]"))
        elif not equal(value, got):
            failures.append(f"{name} expected {json.dumps(value)}, got {json.dumps(got)}")
    return failures


def run_cases(body: Path, kind: str, target: str, case_file: Path, raw: bool, position: int = 1) -> int:
    """Run each case in a fresh Node process and return 1 if any case fails."""
    node = shutil.which("node")
    if not node:
        raise RuntimeError("node not found: install Node.js or add it to PATH")
    cases = json.loads(case_file.read_text(encoding="utf-8-sig"))
    cases = cases if isinstance(cases, list) else [cases]
    if not cases or any(not isinstance(case, dict) or not isinstance(case.get("expect"), dict) for case in cases):
        raise ValueError("expected a case object or a nonempty list of cases with an expect object")
    if position < 1:
        raise ValueError("handler position must be at least 1")
    source = body.read_text(encoding="utf-8-sig")
    results = []
    failed = False
    for index, case in enumerate(cases, 1):
        name = case.get("name", f"case {index}")
        payload = dict(source=source, file=body.name, kind=kind, target=target, position=position, input=case)
        try:
            process = subprocess.run([node, str(HARNESS)], input=json.dumps(payload), capture_output=True,
                                     text=True, encoding="utf-8", timeout=30)
            output = (json.loads(process.stdout) if process.returncode == 0
                      else {"error": process.stderr.strip() or f"Node exited with code {process.returncode}"})
        except subprocess.TimeoutExpired:
            output = {"error": "Node did not finish within 30 seconds"}
        except ValueError:
            output = {"error": "Node returned no JSON output"}
        errors = [output["error"]] if "error" in output else differences(case["expect"], output)
        failed |= bool(errors)
        results.append(output)
        if not raw:
            summary = "; ".join(error.partition("\n")[0] for error in errors)
            print(f"FAIL {name}: {summary}" if errors else f"ok {name}")
    if raw:
        print(json.dumps(results, indent=2))
    return int(failed)
