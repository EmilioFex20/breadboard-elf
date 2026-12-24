"""Dangerous or wrong plans that the checker must reject."""
import copy, json
from pathlib import Path
import bench

GOOD = json.loads((Path(__file__).parent / "example-plan.json").read_text())


def R(ohms, a, b):
    return {"id": 9, "type": "resistor", "ohms": ohms, "from": a, "to": b, "why": "test", "source": "test"}


def bad(change):
    p = copy.deepcopy(GOOD)
    change(p, {c["id"]: c for c in p["connections"]})
    return bench.check(p)[0]


def drop(*ids):
    return lambda p, c: p.update(connections=[x for x in p["connections"] if x["id"] not in ids])


CASES = {
    "echo straight to the ESP32": (lambda p, c: (drop(2, 3)(p, c), c[4].update({"to": "I42"})), "DANGER"),
    "swapped resistors": (lambda p, c: (c[2].update(ohms=2000), c[3].update(ohms=1000)), "too low"),
    "divider without its ground leg": (drop(3), "DANGER"),
    "5V joined to GND": (lambda p, c: c[6].update({"to": "I41"}), "SHORT CIRCUIT"),
    "no ground": (drop(1), "GND is not connected"),
    "trig on an input-only pin": (lambda p, c: c[5].update({"from": "J30"}), "Trig needs"),
    "flash pin": (lambda p, c: c[5].update({"from": "J17"}), "reserved"),
    "boot pin": (lambda p, c: c[5].update({"from": "J21"}), "Avoid"),
    "hole already taken by a leg": (lambda p, c: c[6].update({"to": "J44"}), "already holds"),
    "sensor powered from 3V3": (lambda p, c: c[6].update({"from": "J33"}), "VCC is not connected"),
    "5V to GND through 0.1 ohm": (lambda p, c: p["connections"].append(R(0.1, "J16", "I16")), "between 220"),
    "5V to 3V3 through a resistor": (lambda p, c: p["connections"].append(R(300, "G44", "J33")), "supplies"),
    "5V to Trig through a resistor": (lambda p, c: p["connections"].append(R(1000, "H43", "H44")), "DANGER"),
    "5V to an unused pin through a resistor": (lambda p, c: p["connections"].append(R(10000, "H44", "J27")), "DANGER"),
    "tiny divider": (lambda p, c: (c[2].update(ohms=1), c[3].update(ohms=2)), "between 220"),
    "placement not confirmed": (lambda p, c: p.update(placement_confirmed_by_user=False), "not confirmed"),
    "no reason given": (lambda p, c: c[1].update(why=""), "needs a reason"),
}


def test_good_plan():
    assert bench.check(GOOD)[0] == []


MALFORMED = {
    "repeated ids": lambda p: p["connections"][1].update(id=1),
    "pin sheet from another path": lambda p: p["placement"][0].update(part="/tmp/esp32-fake"),
    "sensor missing": lambda p: p["placement"].pop(),
}


def stopped(change):
    p = copy.deepcopy(GOOD)
    change(p)
    try:
        bench.check(p)
    except SystemExit:
        return True
    return False


def test_malformed_plans():
    assert all(stopped(c) for c in MALFORMED.values())


def test_bad_plans():
    for name, (change, expected) in CASES.items():
        out = bad(change)
        assert any(expected in x for x in out), (name, out)


if __name__ == "__main__":
    fails = 0
    results = [("good plan passes", bench.check(GOOD)[0] == [], "")]
    for name, (change, expected) in CASES.items():
        out = bad(change)
        results.append((name, any(expected in x for x in out), next((x for x in out if expected in x), out[:1] or "accepted!")))
    results += [(name, stopped(c), "stopped") for name, c in MALFORMED.items()]
    for name, ok, why in results:
        fails += not ok
        print("ok   " if ok else "FAIL ", name, "|", why)
    print(f"{len(results) - fails} of {len(results)} passed")
    raise SystemExit(bool(fails))
