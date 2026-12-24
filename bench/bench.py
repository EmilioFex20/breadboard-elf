#!/usr/bin/env python3
"""Breadboard Elf: map a breadboard photo, check a wiring plan, draw it on the photo.

  bench.py map     --photo photos/parts.jpg
  bench.py check   --plan plan.json
  bench.py draw    --photo photos/parts.jpg --plan plan.json [--step N]
  bench.py compare --before a.jpg --after b.jpg --plan plan.json --step N
  bench.py gate    --photo ... --plan ...      (run by a person, outside the sandbox)
"""
import argparse, hashlib, heapq, itertools, json, os, sys
from pathlib import Path
import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
ROWS = 63
COLS = {c: x for c, x in zip("ABCDEFGHIJ", (0, 1, 2, 3, 4, 7, 8, 9, 10, 11))}
HOLES = [(c, r) for r in range(1, ROWS + 1) for c in COLS]
GRID = np.float32([(COLS[c], r) for c, r in HOLES])
# Board outline in hole units (left power rail included): top-left, top-right, bottom-right, bottom-left.
OUTLINE = np.float32([(-5.0, -0.4), (12.6, -0.4), (12.6, 64.6), (-5.0, 64.6)])
COLOR = {"red": (40, 40, 230), "black": (40, 40, 40), "yellow": (0, 215, 255), "green": (80, 190, 60),
         "blue": (230, 120, 30), "orange": (0, 140, 255), "white": (240, 240, 240)}


def die(msg):
    print(f"ERROR: {msg}")
    sys.exit(1)


def project(H, pts):
    return cv2.perspectiveTransform(np.float32(pts).reshape(-1, 1, 2), H).reshape(-1, 2)


# ---------- 1. photo -> hole map (classic vision, no model) ----------
def find_holes(gray):
    """Black-hat morphology: keeps small dark spots on a lighter surface."""
    k = max(9, int(max(gray.shape) / 100) | 1)
    hat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    mask = (hat > 45).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(mask)
    ok = [i for i in range(1, n) if 12 < st[i, 4] < k * k and max(st[i, 2], st[i, 3]) < 2.6 * min(st[i, 2], st[i, 3])]
    return np.float32(cen[ok])


def board_corners(img):
    """Outline of the cream-colored board on a grayer table, ignoring parts that stick out."""
    # k: side of the square kernel. Wider than a hole (up to about 22 px at this scale), odd so it has a center.
    k = max(img.shape) // 90 | 1
    # b channel of LAB (blue to yellow), not brightness: flash glare on the table is as bright as the board, but gray.
    b = cv2.medianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2LAB)[..., 2], 9)
    b = cv2.morphologyEx(b, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))  # fills the holes, so the board is one blob
    t, _ = cv2.threshold(b, 0, 255, cv2.THRESH_OTSU)
    mask = cv2.morphologyEx((b > t).astype(np.uint8), cv2.MORPH_OPEN, np.ones((k, k), np.uint8))  # drops thin wires
    n, lb, st, _ = cv2.connectedComponentsWithStats(mask)
    if n < 2:
        return None
    blob = (lb == 1 + int(np.argmax(st[1:, 4]))).astype(np.uint8)
    h, w = blob.shape
    best = None
    for ang in np.arange(-15, 15.1, 0.5):  # the angle with the sharpest side edges
        prof = cv2.warpAffine(blob, cv2.getRotationMatrix2D((w / 2, h / 2), float(ang), 1), (w, h)).sum(0).astype(float)
        sharp = np.abs(np.diff(prof)).max()
        if best is None or sharp > best[0]:
            best = (sharp, float(ang))
    M = cv2.getRotationMatrix2D((w / 2, h / 2), best[1], 1)
    turned = cv2.warpAffine(blob, M, (w, h))
    xs = np.flatnonzero(turned.sum(0) > turned.sum(0).max() * 0.55)
    ys = np.flatnonzero(turned[:, xs[0]:xs[-1]].mean(1) > 0.6)
    if len(xs) < 20 or len(ys) < 20:
        return None
    box = np.float32([(xs[0], ys[0]), (xs[-1], ys[0]), (xs[-1], ys[-1]), (xs[0], ys[-1])])
    return cv2.transform(box[None], cv2.invertAffineTransform(M))[0].astype(np.float32)


# Power rail holes come in groups of five, so the gaps tell the rows apart (printed letters look like holes).
RAIL_X = (-3.880000114440918, -2.859999895095825)
RAIL = np.float32([(x, r) for r in range(3, 62) if (r - 3) % 6 != 5 for x in RAIL_X])
RAIL_GAP = np.float32([(x, r) for r in [2, 62, *range(8, 62, 6)] for x in RAIL_X])
# No holes left of A, in the center channel, or right of J. Tells the columns apart.
COL_GAP = np.float32([(x, r) for r in range(1, ROWS + 1) for x in (-1, 5, 6, 12)])


def score(H, holes, pitch):
    """Matched holes, minus holes found where the board has none. Catches a map shifted by one row or column."""
    hit = lambda pts: int((np.linalg.norm(holes[None] - project(H, pts)[:, None], axis=2).min(1) < pitch * 0.25).sum())
    return hit(GRID) + hit(RAIL) - 4 * hit(RAIL_GAP) - 2 * hit(COL_GAP)


def refine(H, holes, rounds=12):
    best = None
    for i in range(rounds):
        q = project(H, GRID)
        pitch = np.linalg.norm(q[0] - q[10])
        d = np.linalg.norm(holes[None] - q[:, None], axis=2)
        j = d.argmin(1)
        near = d[np.arange(len(q)), j] < pitch * (0.45 if i < 6 else 0.25)
        if near.sum() < 60:
            return None
        H2, _ = cv2.findHomography(GRID[near], holes[j[near]], cv2.RANSAC, pitch * 0.15)
        if H2 is None:
            return None
        H = H2
        best = near
    err = np.linalg.norm(project(H, GRID[best]) - holes[j[best]], axis=1)
    return H, int(best.sum()), float(np.median(err)), float(pitch)


def fit_board(img, corners=None):
    """corners: pixel positions of holes A1, J1, A63 and J63, for photos too angled to find the outline."""
    scale = 2212 / max(img.shape[:2])
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    if corners is None:
        outline = board_corners(small)
        base = None if outline is None else cv2.getPerspectiveTransform(OUTLINE, outline)
    else:
        base = cv2.getPerspectiveTransform(np.float32([(0, 1), (11, 1), (0, ROWS), (11, ROWS)]), np.float32(corners) * scale)
    if base is None:
        die("No breadboard found. Take the photo from above, row 1 at the top, on a darker table.")
    holes = find_holes(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    found = {}
    for dr in np.arange(-2.5, 2.6, 0.5):  # the outline is rough on angled photos, so try starts all around it
        for dx in np.arange(-3, 3.1, 0.5):
            r = refine(base @ np.float32([[1, 0, dx], [0, 1, dr], [0, 0, 1]]), holes)
            if r:
                # name each solution by where hole A1 and J63 land, so equal maps count once
                key = tuple(np.round(project(r[0], [(0, 1), (11, ROWS)]).ravel() / (r[3] * 0.5)).astype(int))
                sc = score(r[0], holes, r[3])
                if key not in found or sc > found[key][0]:
                    found[key] = (sc, r)
    ranked = sorted(found.values(), key=lambda v: -v[0])
    if not ranked or ranked[0][1][1] < 250 or ranked[0][1][2] > ranked[0][1][3] * 0.12:
        die("Could not lock onto the hole grid. Take the photo again: whole board, straight down, even light."
            " Or pass the pixel positions of holes A1, J1, A63 and J63 with --corners.")
    best = ranked[0][1]
    a1 = project(best[0], [(0, 1), (11, ROWS)])
    rival = [v for v in ranked[1:] if np.linalg.norm(project(v[1][0], [(0, 1), (11, ROWS)]) - a1, axis=1).max() > best[3] * 0.6]
    if rival and ranked[0][0] - rival[0][0] < 8:
        die("Two different maps fit this photo. Take it again with rows 1 and 63 clearly visible.")
    H, n, err, pitch = best
    S = np.float32([[1 / scale, 0, 0], [0, 1 / scale, 0], [0, 0, 1]])
    q = project(H, GRID)
    seen = np.linalg.norm(holes[None] - q[:, None], axis=2).min(1) < pitch * 0.3
    return S @ H, {"holes_matched": n, "median_error_px": round(err, 2), "pitch_px": round(pitch, 1)}, seen


def flat(img, H, x0, r0, x1, r1, px):
    """Straightened crop of the board, px pixels per hole."""
    T = np.float32([[px, 0, -x0 * px], [0, px, -r0 * px], [0, 0, 1]])
    return cv2.warpPerspective(img, T @ np.linalg.inv(H), (int((x1 - x0) * px), int((r1 - r0) * px)), flags=cv2.INTER_CUBIC)


# ---------- 2. electrical check (rules, no model) ----------
def parse(hole):
    c, r = hole[:1].upper(), hole[1:]
    if c not in COLS or not r.isdigit() or not 1 <= int(r) <= ROWS:
        die(f"'{hole}' is not a hole on this board")
    return c, int(r)


def strip(hole):
    c, r = parse(hole)
    return f"{'L' if c in 'ABCDE' else 'R'}{r}"


KNOWN = ("esp32-devkitc-v4", "hc-sr04")


def validate(plan):
    """Stops on anything the drawing or the check could misread."""
    try:
        parts = [p["part"] for p in plan["placement"]]
        if sorted(parts) != sorted(KNOWN):
            die(f"The plan must place exactly one of each supported part: {', '.join(KNOWN)}")
        for p in plan["placement"]:
            if p["part"].startswith("esp32"):
                r = p["usb_row"]
                if p["usb_toward"] not in ("row1", "row63") or type(r) is not int or not 1 <= r + (18 if p["usb_toward"] == "row1" else -18) <= ROWS:
                    die("ESP32 placement is not valid")
                if COLS[p["right_col"]] - COLS[p["left_col"]] != 9:
                    die("The ESP32 pin columns must be 0.9 inch apart, for example B and I")
            elif type(p["gnd_row"]) is not int or type(p["vcc_row"]) is not int or abs(p["gnd_row"] - p["vcc_row"]) != 3:
                die("The sensor needs four rows in a line, from gnd_row to vcc_row")
        ids = [c["id"] for c in plan["connections"]]
        if not ids or len(ids) > 12 or any(type(i) is not int for i in ids) or len(set(ids)) != len(ids):
            die("Connection ids must be different whole numbers, 12 at most")
        for c in plan["connections"]:
            parse(c["from"]), parse(c["to"]), c["type"]
    except (KeyError, TypeError, AttributeError) as e:
        die(f"plan.json is incomplete or malformed: {e!r}")


def fingerprint(plan):
    """Short code for the wiring itself: placement plus connections."""
    core = {"placement": plan["placement"], "connections": [{k: c.get(k) for k in ("id", "type", "from", "to", "ohms", "color")} for c in plan["connections"]]}
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:8]


def load_parts(plan):
    """Returns pins {hole: (part, pin)}, body rectangles in hole units and part data."""
    validate(plan)
    pins, bodies, data = {}, [], {}
    for p in plan["placement"]:
        name = p["part"]
        f = HERE / "parts" / f"{name}.json"
        if not f.exists():
            die(f"No verified pin sheet for '{name}'. Known: {', '.join(x.stem for x in (HERE / 'parts').glob('*.json'))}")
        d = data[name] = json.loads(f.read_text())
        if name.startswith("esp32"):
            down = p["usb_toward"] == "row1"
            left, right = (d["from_usb"]["boot_side"], d["from_usb"]["en_side"]) if down else (d["from_usb"]["en_side"], d["from_usb"]["boot_side"])
            step = 1 if down else -1
            for i in range(19):
                r = p["usb_row"] + step * i
                pins[f"{p['left_col']}{r}"] = ("esp32", left[i])
                pins[f"{p['right_col']}{r}"] = ("esp32", right[i])
            a, b = sorted((p["usb_row"] - 2.4 * step, p["usb_row"] + 18.9 * step))
            bodies.append((COLS[p["left_col"]] - 0.6, a, COLS[p["right_col"]] + 0.6, b))
            bodies.append((3, 0, 8, a) if down else (3, b, 8, ROWS + 1))  # keep the USB cable path free
        else:
            step = 1 if p["vcc_row"] > p["gnd_row"] else -1
            for i, pin in enumerate(d["pins_from_gnd"]):
                pins[f"{p['col']}{p['gnd_row'] + step * i}"] = ("sensor", pin)
            mid = (p["gnd_row"] + p["vcc_row"]) / 2
            bodies.append((COLS[p["col"]] + 0.4, mid - 9, COLS[p["col"]] + 8, mid + 11))
    for h in pins:
        parse(h)
    return pins, bodies, data


def solve(nodes, res, fixed):
    """Node voltages of a resistor network. Nodes with no path to a known voltage are left out."""
    known, grow = set(fixed), True
    while grow:
        grow = False
        for a, b, _ in res:
            if (a in known) != (b in known):
                known |= {a, b}
                grow = True
    free = [n for n in nodes if n in known and n not in fixed]
    volts = dict(fixed)
    if free:
        A, y = np.zeros((len(free), len(free))), np.zeros(len(free))
        for a, b, o in res:
            for m, k in ((a, b), (b, a)):
                if m in free:
                    i = free.index(m)
                    A[i, i] += 1 / o
                    if k in fixed:
                        y[i] += fixed[k] / o
                    else:
                        A[i, free.index(k)] -= 1 / o
        volts.update(zip(free, map(float, np.linalg.solve(A, y))))
    return volts


def check(plan):
    pins, bodies, data = load_parts(plan)
    esp = next(d for n, d in data.items() if n.startswith("esp32"))
    sen = data["hc-sr04"]
    bad, good = [], []

    def rule(ok, yes, no):
        (good if ok else bad).append(yes if ok else no)

    if plan.get("placement_confirmed_by_user") is not True:
        bad.append("Placement is not confirmed. Ask the user to check the part rows on the real board")
    parent = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            x = parent[x]
        return x

    used, resistors = {}, []
    for c in plan["connections"]:
        tag = f"#{c['id']}"
        for h in (c["from"], c["to"]):
            col, r = parse(h)
            h = f"{col}{r}"
            if h in pins:
                bad.append(f"{tag}: {h} already holds a leg of the {pins[h][0]}. Use another hole of the same row")
            if any(x0 <= COLS[col] <= x1 and y0 <= r <= y1 for x0, y0, x1, y1 in bodies):
                bad.append(f"{tag}: {h} is under a part")
            if h in used:
                bad.append(f"{tag}: {h} is already used by #{used[h]}")
            used[h] = c["id"]
        if not c.get("why") or not c.get("source"):
            bad.append(f"{tag}: needs a reason (why) and a source")
        a, b = strip(c["from"]), strip(c["to"])
        if a == b:
            bad.append(f"{tag}: both ends are in the same row, so it does nothing")
        if c["type"] == "wire":
            parent[root(a)] = root(b)
        elif c["type"] == "resistor":
            o = c.get("ohms")
            if type(o) not in (int, float) or not 220 <= o <= 1_000_000:
                bad.append(f"{tag}: resistor must be between 220 ohms and 1M")
            else:
                resistors.append((a, b, float(c["ohms"])))
        else:
            bad.append(f"{tag}: unknown type {c['type']}")

    nets = {}
    for h, (part, pin) in pins.items():
        nets.setdefault(root(strip(h)), []).append((part, pin))
    net = lambda part, pin: next(k for k, v in nets.items() if (part, pin) in v)
    gnd, vcc, echo, trig = (net("sensor", p) for p in ("GND", "VCC", "Echo", "Trig"))
    esp_on = lambda n: [p for part, p in nets.get(n, []) if part == "esp32"]

    rule("GND" in esp_on(gnd), "Sensor GND reaches ESP32 GND", "Sensor GND is not connected to ESP32 GND")
    rule("5V" in esp_on(vcc), "Sensor VCC reaches the 5V pin", "Sensor VCC is not connected to the ESP32 5V pin")
    for n, v in nets.items():
        names = [p for part, p in v if part == "esp32"]
        kinds = {p for p in names if p in ("5V", "3V3", "GND")}
        if len(kinds) > 1:
            bad.append(f"SHORT CIRCUIT: {' and '.join(sorted(kinds))} are joined")
        if len({p for p in names if p != "GND"}) > 1 or (kinds and set(names) - kinds):
            bad.append(f"ESP32 pins joined together: {', '.join(sorted(set(names)))}")
        s = [p for part, p in v if part == "sensor"]
        if len(s) > 1:
            bad.append(f"Sensor pins joined together: {', '.join(sorted(s))}")
    touched = {root(strip(h)) for h in used}
    for n in touched:
        for p in esp_on(n):
            if p in esp["never_connect"]:
                bad.append(f"ESP32 {p} is reserved. Do not connect it")
            if p in esp["avoid"]:
                bad.append(f"Avoid ESP32 {p}: {esp['avoid'][p]}")
    io = [p for p in esp_on(trig) if p.startswith("IO")]
    rule(len(io) == 1 and io[0] not in esp["input_only"], f"Trig is driven by {io[0] if io else '-'}, which can be an output",
         "Trig needs exactly one ESP32 pin that can be an output")

    # Solve every resistor net with Echo low/high and Trig released/low/high.
    supply = {}
    for n, v in nets.items():
        for name, volts in (("GND", 0.0), ("5V", 5.0), ("3V3", 3.3)):
            if ("esp32", name) in v:
                supply[n] = volts
    res = [(root(a), root(b), o) for a, b, o in resistors]
    for a_, b_, _ in res:
        if a_ in supply and b_ in supply:
            bad.append("A resistor joins two supplies (5V, 3V3 or GND) directly. This circuit does not need that")
    nodes = sorted({n for a, b, _ in res for n in (a, b)} | set(nets))
    worst, echo_seen = {}, {}
    for echo_v, trig_v in itertools.product((0.0, sen["echo_high_v"]), (None, 0.0, 3.3)):
        fixed = {**supply, gnd: 0.0}
        fixed.setdefault(echo, echo_v)
        if trig_v is not None:
            fixed.setdefault(trig, trig_v)
        volts = solve(nodes, res, fixed)
        for a_, b_, o in res:
            if a_ in volts and b_ in volts and abs(volts[a_] - volts[b_]) / o > 0.012:
                bad.append(f"A {o:g} ohm resistor would carry {abs(volts[a_] - volts[b_]) / o * 1000:.0f} mA. The limit here is 12 mA")
        for n, v in nets.items():
            for part, p in v:
                if part == "esp32" and p not in ("5V", "3V3", "GND") and n in volts:
                    worst[p] = max(worst.get(p, 0), volts[n])
                    if n != trig and echo_v and volts[n] > 0:
                        echo_seen[p] = max(echo_seen.get(p, 0), volts[n])
    for p, v in worst.items():
        if v > esp["input_max_v"]:
            bad.append(f"DANGER: up to {v:.2f} V would reach ESP32 {p}. The limit here is {esp['input_max_v']} V. Add a voltage divider")
    linked, todo = {echo}, [echo]
    while todo:
        n = todo.pop()
        for a_, b_, _ in res:
            for m, k in ((a_, b_), (b_, a_)):
                if m == n and k not in linked and k not in supply and k != gnd:
                    linked.add(k)
                    todo.append(k)
    readers = [p for n in linked for p in esp_on(n)]
    if len(readers) != 1:
        bad.append(f"Echo must reach exactly one ESP32 pin, it reaches {len(readers)}")
    for p in readers:
        v = echo_seen.get(p, 0)
        if v < esp["input_high_min_v"]:
            bad.append(f"Echo reaches {p} at only {v:.2f} V, too low to read as HIGH")
        elif v <= esp["input_max_v"]:
            good.append(f"Echo reaches {p} at {v:.2f} V (nominal), inside the ESP32 limit")
    return list(dict.fromkeys(bad)), good, bodies, pins


# ---------- 3. draw the plan on the user's photo ----------
def route(conns, bodies, pins):
    """Right-angle paths on a half-hole grid that avoid parts, used holes and other wires."""
    X0, X1, Y0, Y1 = -3, 26, 0, 128
    legs = {(COLS[parse(h)[0]] * 2, parse(h)[1] * 2) for h in pins}
    ends = {(COLS[parse(c[k])[0]] * 2, parse(c[k])[1] * 2) for c in conns for k in ("from", "to")}
    wall = {(x, y) for x in range(X0, X1 + 1) for y in range(Y0, Y1 + 1)
            if any(a <= x / 2 <= c and b <= y / 2 <= d for a, b, c, d in bodies)}
    parts = [c for c in conns if c["type"] == "resistor"]
    wires = sorted((c for c in conns if c["type"] != "resistor"), key=lambda c: abs(parse(c["from"])[1] - parse(c["to"])[1]))
    orders = itertools.permutations(wires) if len(wires) <= 4 else [wires, wires[::-1]]
    return min((lay(parts + list(o), X0, X1, Y0, Y1, legs, ends, wall) for o in orders), key=lambda r: r[0])[1]


def lay(conns, X0, X1, Y0, Y1, legs, ends, wall):
    taken, paths, total = {}, {}, 0
    for c in conns:
        s, t = [(COLS[parse(c[k])[0]] * 2, parse(c[k])[1] * 2) for k in ("from", "to")]
        heap, cost, prev = [(0, s, (0, 0))], {(s, (0, 0)): 0}, {}
        end = None
        while heap:
            g, p, d = heapq.heappop(heap)
            if p == t:
                end = (p, d)
                total += g
                break
            if g > cost.get((p, d), 1e9):
                continue
            for m in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                q = (p[0] + m[0], p[1] + m[1])
                if not (X0 <= q[0] <= X1 and Y0 <= q[1] <= Y1):
                    continue
                w = 1 + (3 if d not in ((0, 0), m) else 0)
                if q != t:
                    w += 400 * (q in wall) + 60 * (q in legs or q in ends) + (30 if q in taken else 0)
                    w += 2 * any((q[0] + i, q[1] + j) in taken for i, j in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                if g + w < cost.get((q, m), 1e9):
                    cost[(q, m)] = g + w
                    prev[(q, m)] = (p, d)
                    heapq.heappush(heap, (g + w, q, m))
        path = []
        while end:
            path.append(end[0])
            end = prev.get(end)
        for p in path:
            taken[p] = c["id"]
        paths[c["id"]] = [(x / 2, y / 2) for x, y in reversed(path)]
    return total, paths


def rounded(path, r=0.42):
    keep = [path[0]] + [b for a, b, c in zip(path, path[1:], path[2:]) if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1])] + [path[-1]]
    pts = [np.array(keep[0], float)]
    for a, b, c in zip(keep, keep[1:], keep[2:]):
        a, b, c = (np.array(v, float) for v in (a, b, c))
        q = min(r, np.linalg.norm(b - a) / 2, np.linalg.norm(c - b) / 2)
        p0, p2 = b + (a - b) / np.linalg.norm(a - b) * q, b + (c - b) / np.linalg.norm(c - b) * q
        pts += [(1 - t) ** 2 * p0 + 2 * t * (1 - t) * b + t * t * p2 for t in np.linspace(0, 1, 8)]
    return np.float32(pts + [np.array(keep[-1], float)])


def text(img, s, xy, size, color, bold=1):
    cv2.putText(img, s, (int(xy[0]), int(xy[1])), cv2.FONT_HERSHEY_SIMPLEX, size, color, bold, cv2.LINE_AA)


def draw(img, H, plan, bodies, pins, step=None, approved=False):
    px = 34
    x0, r0, x1, r1 = -5.6, -1.2, 20.5, 65.4
    board = flat(img, H, x0, r0, x1, r1, px)
    pt = lambda p: np.int32(np.round((np.float32(p) - (x0, r0)) * px * 8))
    conns = plan["connections"]
    paths = route(conns, bodies, pins)
    order = [c for c in conns if step is None or c["id"] <= step]
    for c in order:
        faded = step is not None and c["id"] < step
        layer = board.copy()
        col = COLOR.get(c.get("color", "green"), COLOR["green"])
        line = rounded(paths[c["id"]])
        if c["type"] == "resistor":
            a, b = np.float32(paths[c["id"]][0]), np.float32(paths[c["id"]][-1])
            u = (b - a) / np.linalg.norm(b - a)
            cv2.polylines(layer, [pt([a, b])], False, (90, 90, 90), 5, cv2.LINE_AA, 3)
            m, half = (a + b) / 2, min(1.25, np.linalg.norm(b - a) * 0.33)
            cv2.polylines(layer, [pt([m - u * half, m + u * half])], False, (40, 40, 40), 25, cv2.LINE_AA, 3)
            cv2.polylines(layer, [pt([m - u * half, m + u * half])], False, (150, 200, 230), 20, cv2.LINE_AA, 3)
        else:
            cv2.polylines(layer, [pt(line)], False, (255, 255, 255), 17, cv2.LINE_AA, 3)
            cv2.polylines(layer, [pt(line)], False, col, 11, cv2.LINE_AA, 3)
        for h in (c["from"], c["to"]):
            q = pt((COLS[parse(h)[0]], parse(h)[1]))
            cv2.circle(layer, tuple(map(int, q)), 11 * 8, (255, 255, 255), -1, cv2.LINE_AA, 3)
            cv2.circle(layer, tuple(map(int, q)), 8 * 8, (90, 90, 90) if c["type"] == "resistor" else col, -1, cv2.LINE_AA, 3)
        board = cv2.addWeighted(layer, 0.45 if faded else 1.0, board, 0.55 if faded else 0.0, 0)
    spots = []
    for c in order:
        p = paths[c["id"]]
        if c["type"] == "wire":  # put the number where it hides neither another number nor another wire
            others = np.float32(spots + [v for c2 in order if c2 is not c for v in paths[c2["id"]]] or [(99, 99)])
            q = max(p[2:-2] or p, key=lambda v: min(1.5, np.linalg.norm(others - v, axis=1).min()) - 0.01 * abs(p.index(v) - len(p) / 2))
        else:
            q = (np.float32(p[0]) + p[-1]) / 2
        spots.append(tuple(map(float, q)))
        q = tuple(map(int, pt(q)))
        cv2.circle(board, q, 15 * 8, (30, 30, 30), -1, cv2.LINE_AA, 3)
        w = cv2.getTextSize(str(c["id"]), cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)[0][0]
        text(board, str(c["id"]), (q[0] / 8 - w / 2, q[1] / 8 + 8), 0.7, (255, 255, 255), 2)
    rows = [(c, y) for c, y in zip(conns, range(170, 5000, 128))]
    panel = np.full((board.shape[0], 760, 3), 250, np.uint8)
    text(panel, "Wiring plan", (36, 66), 1.3, (30, 30, 30), 3)
    tone = (70, 140, 30) if approved else (0, 110, 200)
    text(panel, f"Approved at the gate. Code {fingerprint(plan)}" if approved else f"DRAFT, not approved. Code {fingerprint(plan)}", (36, 108), 0.72, tone, 2)
    for c, y in rows:
        on = step is None or c["id"] <= step
        ink = (30, 30, 30) if on else (190, 190, 190)
        cv2.circle(panel, (60, y + 12), 22, COLOR.get(c.get("color", ""), (90, 90, 90)) if on else (215, 215, 215), -1, cv2.LINE_AA)
        num = (30, 30, 30) if c.get("color") in ("yellow", "white") else (255, 255, 255)
        w = cv2.getTextSize(str(c["id"]), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 2)[0][0]
        text(panel, str(c["id"]), (60 - w / 2, y + 21), 0.8, num, 2)
        kind = "wire" if c["type"] == "wire" else f"{c['ohms'] / 1000:g}k resistor"
        text(panel, f"{c['from']} to {c['to']}  ({kind})", (104, y + 10), 0.9, ink, 2)
        text(panel, c.get("label", ""), (104, y + 46), 0.72, ink, 1)
    return np.hstack([board, panel])


def pin_labels(plan, pins):
    """Labels made from the verified pin sheets, not from the agent's text."""
    row = {}
    for h, (part, pin) in pins.items():
        row[strip(h)] = f"{'ESP32' if part == 'esp32' else 'sensor'} {pin}"
    for c in plan["connections"]:
        a, b = (row.get(strip(c[k]), f"row {parse(c[k])[1]}") for k in ("from", "to"))
        c["label"] = f"{a} to {b}"


def ask_person(plan, pins):
    """The agent's claims are not shown. The person reads the real board and types what is there."""
    if not sys.stdin.isatty():
        die("The gate needs a person at a terminal")
    if os.environ.get("OPENSHELL_SANDBOX") or HERE.is_relative_to("/sandbox") or ".openclaw" in HERE.parts:
        die("Run the gate from your own copy of the repo, outside the agent's workspace")
    esp, sen = (next(p for p in plan["placement"] if p["part"] == k) for k in KNOWN)
    print("\nLook at the real board, not at the picture. Type what you see.\n")
    qs = [("Row number of the ESP32 pin closest to the USB port: ", {str(esp["usb_row"])}),
          ("Column letter of the ESP32 pins on the A side: ", {esp["left_col"]})]
    for pin, r in (("GND", sen["gnd_row"]), ("VCC", sen["vcc_row"])):
        qs.append((f"Row number of the sensor leg printed {pin}: ", {str(r)}))
    qs.append(("Column letter of the sensor legs: ", {sen["col"]}))
    used = {strip(c[k]) for c in plan["connections"] for k in ("from", "to")}
    same = {"5V": {"5V", "VIN", "V5"}, "3V3": {"3V3", "3.3V"}, "GND": {"GND", "G"}}
    for h, (part, pin) in pins.items():
        if part == "esp32" and strip(h) in used:
            want = same.get(pin, {pin, *(pin.replace("IO", x) for x in ("", "G", "D", "P", "GPIO"))})
            qs.append((f"Text printed on the ESP32 at the pin in row {h[1:]}, {'A' if h[0] in 'ABCDE' else 'J'} side: ", want))
    for q, want in qs:
        if input(q).strip().upper().replace(" ", "") not in want:
            die("That does not match the plan. NOT APPROVED. Tell the agent what the board really shows")


def read_img(path):
    img = cv2.imread(str(path))
    return img if img is not None else die(f"Cannot open photo {path}")


def show(bad, good):
    for g in good:
        print(f"  ok    {g}")
    for b in bad:
        print(f"  FAIL  {b}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["map", "check", "draw", "compare", "gate"])
    for a in ("--photo", "--plan", "--before", "--after"):
        ap.add_argument(a, type=Path)
    ap.add_argument("--corners", type=float, nargs=8, metavar="PX",
                    help="x y of holes A1, J1, A63, J63 in the photo (the --after photo for compare)")
    ap.add_argument("--step", type=int)
    ap.add_argument("--out", type=Path, default=Path("out"))
    a = ap.parse_args()
    need = {"map": ["photo"], "check": ["plan"], "draw": ["photo", "plan"], "compare": ["before", "after", "plan", "step"], "gate": ["photo", "plan"]}
    for n in need[a.cmd]:
        if getattr(a, n) is None:
            die(f"{a.cmd} needs --{n}")
    a.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(a.plan.read_text()) if a.plan else None
    corners = np.float32(a.corners).reshape(4, 2) if a.corners else None

    if a.cmd == "map":
        img = read_img(a.photo)
        H, info, seen = fit_board(img, corners)
        rows = {}
        for (c, r), s in zip(HOLES, seen):
            if not s:
                rows.setdefault(r, []).append(c)
        print(json.dumps(info))
        print("Holes that are hidden or covered, by row:")
        for r, cs in rows.items():
            print(f"  {r}: {''.join(cs)}")
        view = flat(img, H, -5.6, -1.2, 16, 65.4, 26)
        for r in range(1, ROWS + 1):
            if r % 5 == 0:
                text(view, str(r), (3, (r + 1.2) * 26 + 6), 0.55, (0, 0, 220), 2)
            for x in COLS.values():
                cv2.circle(view, (int((x + 5.6) * 26), int((r + 1.2) * 26)), 3, (0, 200, 0), 1, cv2.LINE_AA)
        cv2.imwrite(str(a.out / "map.png"), view)
        print(f"Saved {a.out / 'map.png'}. Raised parts look shifted by up to one row, so confirm rows with the user.")
        return
    bad, good, bodies, pins = check(plan)
    if a.cmd == "check":
        show(bad, good)
        print("PLAN PASSES" if not bad else "PLAN REJECTED")
        sys.exit(bool(bad))
    if a.cmd in ("draw", "gate"):
        if bad:
            show(bad, good)
            die("Plan rejected, nothing drawn")
        pin_labels(plan, pins)
        if a.cmd == "gate":
            show(bad, good)
            ask_person(plan, pins)
        img = read_img(a.photo)
        H, info, _ = fit_board(img, corners)
        name = "approved.png" if a.cmd == "gate" else ("plan.png" if a.step is None else f"step-{a.step}.png")
        cv2.imwrite(str(a.out / name), draw(img, H, plan, bodies, pins, a.step, a.cmd == "gate"))
        if a.cmd == "gate":
            (a.out / "approved.json").write_text(json.dumps(plan, indent=2, ensure_ascii=False))
            print(f"\nGATE: plan approved, code {fingerprint(plan)}. Build it unpowered and follow only this picture.")
        print(f"Saved {a.out / name}")
        return
    c = next((c for c in plan["connections"] if c["id"] == a.step), None) or die(f"No step {a.step}")
    tiles = []
    for h in (c["from"], c["to"]):
        x, r = COLS[parse(h)[0]], parse(h)[1]
        pair = []
        for f in (a.before, a.after):
            im = read_img(f)
            t = flat(im, fit_board(im, corners if f == a.after else None)[0], x - 4, r - 4, x + 4, r + 4, 60)
            cv2.circle(t, (240, 240), 26, (0, 0, 255), 2, cv2.LINE_AA)
            text(t, f"{h} {'before' if f == a.before else 'after'}", (10, 30), 0.9, (0, 0, 255), 2)
            pair.append(t)
        tiles.append(np.hstack(pair))
    f = a.out / f"compare-{a.step}.png"
    cv2.imwrite(str(f), np.vstack(tiles))
    print(f"Plan code {fingerprint(plan)}. It must match the code on the approved picture.")
    print(f"Saved {f}. Look at it: is the new wire in the circled hole at both ends? If you cannot tell, ask for a closer photo.")


if __name__ == "__main__":
    main()
