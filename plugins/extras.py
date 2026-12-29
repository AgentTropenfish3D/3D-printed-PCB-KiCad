import json, math, os, re, subprocess, tempfile, zipfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from build123d import Axis, Color, Compound, Face, Wire, Vector, Solid, export_stl
import geometry as g

DEPTH = 0.2
STORE = Path(os.environ.get("APPDATA", str(Path.home()))) / "pcb3d_settings.json"
HIDDEN = STORE.with_name("pcb3d_hidden.json")
NAMED = {"green": "#14592d", "red": "#a01a1a", "blue": "#143c8c", "purple": "#4b1e6e", "black": "#141414",
         "white": "#f0f0f0", "yellow": "#c8b414"}


def parse_gerber(text):
    """Returns primitives: (kind, points, width, component reference)."""
    unit = 10 ** int((re.search(r"FSLAX\d(\d)", text) or [0, 6])[1])
    sizes = {m[1]: float(m[2]) for m in re.finditer(r"%ADD(\d+)C,([\d.]+)", text)}
    pos, width, mode, region, prims, ref = (0.0, 0.0), 0, 1, None, [], ""
    text = re.sub(r"%TO\.C,([^*]*)\*%", r"G04 #@! TO.C,\1*", text)
    text = re.sub(r"%TD[^*]*\*%", "G04 #@! TD*", text)
    for cmd in re.sub(r"%[^%]*%", "", text).replace("\n", "").split("*"):
        if cmd.startswith("G04"):
            if "TO.C," in cmd:
                ref = cmd.split("TO.C,", 1)[1]
            elif "#@! TD" in cmd:
                ref = ""
            continue
        if "G36" in cmd:
            region = []
        elif "G37" in cmd:
            if region and len(region) > 2:
                prims.append(("poly", region, 0, ref))
            region = None
        for code in ("01", "02", "03"):
            if cmd.startswith("G" + code):
                mode = int(code)
        sel = re.fullmatch(r"(?:G54)?D(\d\d+)", cmd)
        if sel:
            width = sizes.get(sel[1], 0)
        op = re.search(r"D0?([123])$", cmd)
        if not op or sel:
            continue
        v = {k: int(n) / unit for k, n in re.findall(r"([XYIJ])(-?\d+)", cmd)}
        end = (v.get("X", pos[0]), v.get("Y", pos[1]))
        if op[1] == "1":
            points = [pos, end]
            if mode != 1:
                cx, cy = pos[0] + v.get("I", 0), pos[1] + v.get("J", 0)
                a = math.atan2(pos[1] - cy, pos[0] - cx)
                sweep = (math.atan2(end[1] - cy, end[0] - cx) - a) % math.tau or math.tau
                if mode == 2:
                    sweep -= math.tau
                r = math.dist(pos, (cx, cy))
                n = max(2, int(abs(sweep) * 8))
                points = [(cx + r * math.cos(a + sweep * i / n), cy + r * math.sin(a + sweep * i / n))
                          for i in range(n + 1)]
            if region is not None:
                region += points if not region else points[1:]
            elif width:
                prims += [("line", [p, q], width, ref) for p, q in zip(points, points[1:])]
        elif op[1] == "2" and region is not None:
            region = [end]
        elif op[1] == "3" and width:
            prims.append(("dot", [end], width, ref))
        pos = end
    return prims


def bounds(prim):
    _, pts, w, _ = prim
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs) - w / 2, min(ys) - w / 2, max(xs) + w / 2, max(ys) + w / 2]


def group(prims, side, gap=0.25):
    """Joins touching strokes, so one label or one outline is one clickable item."""
    boxes = [bounds(p) for p in prims]
    parent = list(range(len(prims)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(prims)), key=lambda i: boxes[i][0])
    for n, i in enumerate(order):
        a = boxes[i]
        for j in order[n + 1:]:
            b = boxes[j]
            if b[0] > a[2] + gap:
                break
            if prims[i][3] == prims[j][3] and b[1] <= a[3] + gap and a[1] <= b[3] + gap:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(prims)):
        groups.setdefault(find(i), []).append(i)
    items = []
    for members in groups.values():
        x0 = min(boxes[i][0] for i in members)
        y0 = min(boxes[i][1] for i in members)
        x1 = max(boxes[i][2] for i in members)
        y1 = max(boxes[i][3] for i in members)
        items.append({"key": f"{side}:{x0:.2f}:{y0:.2f}:{x1:.2f}:{y1:.2f}", "side": side,
                      "center": ((x0 + x1) / 2, (y0 + y1) / 2), "prims": [prims[i] for i in members]})
    return items


def faces_of(item):
    for kind, pts, w, _ in item["prims"]:
        if kind == "line":
            yield g.slot(pts[0], pts[1], w)
        elif kind == "dot":
            yield g.circle(pts[0], w)
        else:
            yield g.polygon(pts)


def rect(shape):
    b = shape.bounding_box()
    return (b.min.X, b.min.Y, b.max.X, b.max.Y)


def touches(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def solids_of(shape):
    if shape is None:
        return []
    if isinstance(shape, (list, tuple)):
        return [s for part in shape for s in solids_of(part)]
    return list(shape.solids())


def kicad_colors(text):
    out = {"cboard": "#14592d", "csilk": "#f0f0f0"}
    for key, layer in (("cboard", "Mask"), ("csilk", "SilkS")):
        m = re.search(r'\(layer "[FB]\.%s"[^\n]*?(?:\n(?!\s*\(layer)[^\n]*?)*?\(color "([^"]+)"\)' % layer, text)
        if m:
            value = m[1]
            out[key] = value[:7].lower() if value.startswith("#") else NAMED.get(value.lower(), out[key])
    return out


def slicers():
    roots = [Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ]
    if "LOCALAPPDATA" in os.environ:
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    found = {}
    for name, pattern in (("Bambu Studio", "Bambu Studio/bambu-studio.exe"), ("OrcaSlicer", "OrcaSlicer/orca-slicer.exe"),
                          ("PrusaSlicer", "Prusa3D/PrusaSlicer/prusa-slicer.exe"), ("Cura", "UltiMaker Cura*/UltiMaker-Cura.exe")):
        for root in roots:
            for exe in root.glob(pattern):
                found[name] = str(exe)
    return found


def describe(text):
    """Names for the lists: references of footprints with a 3D model, and labelled points on the silkscreen."""
    refs, anchors = [], []
    at = r'\(at (-?[\d.]+) (-?[\d.]+)(?: (-?[\d.]+))?'
    for block in re.findall(r"^\t\(footprint.*?^\t\)", text, re.M | re.S):
        place = re.search(r"^\t\t" + at, block, re.M)
        ref = re.search(r'\(property "Reference" "([^"]*)"', block)
        if not place or not ref:
            continue
        ref = ref[1]
        x, y, angle = float(place[1]), float(place[2]), math.radians(float(place[3] or 0))
        if "(model " in block:
            refs.append(ref)
        anchors.append((x, -y, ref + " outline", 1))
        for prop in re.findall(r"^\t\t\(property .*?^\t\t\)", block, re.M | re.S):
            spot, value = re.search(at, prop), re.match(r'\t\t\(property "[^"]*" "([^"]*)"', prop)
            if spot and value and value[1] and '.SilkS"' in prop and "(hide yes)" not in prop:
                px, py = float(spot[1]), float(spot[2])
                anchors.append((x + px * math.cos(angle) + py * math.sin(angle),
                                -(y - px * math.sin(angle) + py * math.cos(angle)), value[1] + " label", 0))
    for block in re.findall(r"^\t\(gr_text .*?^\t\)", text, re.M | re.S):
        spot, value = re.search(at, block), re.match(r'\t\(gr_text "([^"]*)"', block)
        if spot and value and '.SilkS"' in block:
            anchors.append((float(spot[1]), -float(spot[2]), "Text: " + value[1][:24], 0))
    return sorted(set(refs)), anchors


def name_of(item, anchors):
    x0, y0, x1, y1 = (float(v) for v in item["key"].split(":")[1:])
    inside = [a for a in anchors if x0 - .3 <= a[0] <= x1 + .3 and y0 - .3 <= a[1] <= y1 + .3]
    cx, cy = item["center"]
    if inside:  # texts before outlines, then the one closest to the middle
        return min(inside, key=lambda a: (a[3], math.dist((a[0], a[1]), (cx, cy))))[2]
    near = [a for a in anchors if a[3] == 1]
    if near:
        return "Drawing near " + min(near, key=lambda a: math.dist((a[0], a[1]), (cx, cy)))[2].rsplit(" ", 1)[0]
    return "Drawing"


class Extras:
    def __init__(self, kicad, log, src, data, project):
        self.kicad, self.log, self.project = kicad, log, str(project)
        self.slicers = slicers()
        self.colors = kicad_colors("")
        self.hidden = set(self._all_hidden().get(self.project, []))
        self.hidden_parts = set(self._all_hidden().get(self.project + "#parts", []))
        self.refs = []
        self.load(src, data)

    def _all_hidden(self):
        try:
            return json.loads(HIDDEN.read_text())
        except (OSError, ValueError):
            return {}

    def hide(self, keys, hidden, parts=False):
        chosen = self.hidden_parts if parts else self.hidden
        if keys is None:
            chosen.clear()
        elif hidden:
            chosen.update(keys)
        else:
            chosen.difference_update(keys)
        everything = self._all_hidden()
        everything[self.project + ("#parts" if parts else "")] = sorted(chosen)
        HIDDEN.write_text(json.dumps(everything))

    def load(self, src, data):
        """Reads both silkscreen layers from the board file src."""
        self.items, self.cache = [], {}
        outline, copper, holes, _ = data
        # rectangles around everything that can cut a silkscreen: board edge in short pieces, and holes
        self.borders = [rect(f) for f in holes]
        for edge in outline:
            n = max(1, int(edge.length))
            pts = [edge.position_at(i / n) for i in range(n + 1)]
            self.borders += [(min(p.X, q.X) - .05, min(p.Y, q.Y) - .05, max(p.X, q.X) + .05, max(p.Y, q.Y) + .05)
                             for p, q in zip(pts, pts[1:])]
        self.area = rect(Compound(children=list(outline)))
        self.copper = [(rect(f), f) for f in copper]
        self.mask = g.build(outline, [], holes, DEPTH, 0)
        try:
            text = Path(src).read_text(encoding="utf-8")
            self.colors = kicad_colors(text)
            self.refs, anchors = describe(text)
            cli = self.kicad.get_kicad_binary_path("kicad-cli")
            tmp = Path(tempfile.mkdtemp())

            def plot(side):  # both sides run at the same time
                folder = tmp / side
                folder.mkdir()
                r = subprocess.run([cli, "pcb", "export", "gerbers", "--no-protel-ext", "-l", side + ".Silkscreen",
                                    "-o", str(folder) + os.sep, str(src)], capture_output=True, text=True,
                                   timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                return side, list(folder.glob("*.gbr")), r

            with ThreadPoolExecutor() as pool:
                for side, files, r in pool.map(plot, "FB"):
                    if not files:
                        self.log.append(f"Silkscreen {side} missing: {r.stderr}{r.stdout}")
                    prims = [p for f in files for p in parse_gerber(f.read_text(encoding="utf-8"))]
                    self.items += group(prims, side)
            for item in self.items:
                item["name"] = name_of(item, anchors) + ("" if item["side"] == "F" else " (back)")
        except Exception as e:
            self.log.append(f"Silkscreen missing: {e}")

    def at_edge(self, box):
        a = self.area
        return (box[0] < a[0] or box[1] < a[1] or box[2] > a[2] or box[3] > a[3]
                or any(touches(box, b) for b in self.borders))

    def solids(self, item, fused):
        """Silkscreen item from z=0 to DEPTH, cut off at the board edge and holes.
        The slow boolean operations only run for the export (fused) or for strokes near an edge."""
        key = (item["key"], fused)
        if key not in self.cache:
            prisms, near = [], []
            for f in faces_of(item):
                (near if self.at_edge(rect(f)) else prisms).append(Solid.extrude(f, Vector(0, 0, DEPTH)))
            for prism in near:
                prisms += [s for s in solids_of(prism.intersect(self.mask)) if s.volume > 1e-6]
            if fused and len(prisms) > 1:
                prisms = solids_of(prisms[0].fuse(*prisms[1:]))
            self.cache[key] = prisms
        return self.cache[key]

    def on_traces(self, item):
        for face in faces_of(item):
            box = rect(face)
            if any(touches(box, b) and face.distance_to(copper) < 1e-6 for b, copper in self.copper):
                return True
        return False

    def state(self):
        saved = json.loads(STORE.read_text()) if STORE.is_file() else {}
        return {"saved": saved, "colors": self.colors, "slicers": list(self.slicers),
                "refs": self.refs, "hiddenParts": sorted(self.hidden_parts)}

    def preview(self, q, copper_bottom):
        plate = float(q["plate"])
        items = []
        for item in self.items:
            front = item["side"] == "F"
            key = ("mesh", item["key"])
            if key not in self.cache:
                pos = []
                for solid in self.solids(item, False):
                    vertices, triangles = solid.tessellate(0.05, 0.4)
                    pos += [round(c, 3) for t in triangles for i in t
                            for c in (vertices[i].X, vertices[i].Y, vertices[i].Z)]
                self.cache[key] = (pos, self.on_traces(item))
            pos, on = self.cache[key]
            if pos:
                items.append({"key": item["key"], "name": item.get("name", "Drawing"), "front": front, "hidden": item["key"] in self.hidden,
                              "z": round(plate - DEPTH + 0.01, 3) if front else -0.01,
                              "overlap": on and front != copper_bottom, "pos": pos})
        return {"items": items}

    def printed(self, q, printed, copper_bottom):
        printed.color = Color(q.get("cboard", self.colors["cboard"]))
        if not q.get("silk"):
            return [printed]
        plate = float(q["plate"])
        inks = []
        for item in self.items:
            if item["key"] in self.hidden:
                continue
            z = plate - DEPTH if item["side"] == "F" else 0
            for solid in self.solids(item, True):
                ink = solid.moved(g.at(z))
                if copper_bottom:
                    ink = ink.rotate(Axis.Y, 180).moved(g.at(plate))
                inks.append(ink)
        if not inks:
            return [printed]
        base = printed.cut(*inks)
        base.color = printed.color
        ink = Compound(children=inks)
        ink.color = Color(q.get("csilk", self.colors["csilk"]))
        return [base, ink]

    def write_3mf(self, parts, q, path):
        names = ("cboard", "csilk")
        colors = "".join(f'<m:color color="{q.get(n, self.colors[n])}"/>' for n in names[:len(parts)])
        objects = ""
        for i, part in enumerate(parts):
            vertices, triangles = part.tessellate(0.02)
            v = "".join(f'<vertex x="{p.X:.4f}" y="{p.Y:.4f}" z="{p.Z:.4f}"/>' for p in vertices)
            t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in triangles)
            objects += f'<object id="{i + 2}" type="model" pid="1" pindex="{i}"><mesh><vertices>{v}</vertices><triangles>{t}</triangles></mesh></object>'
        refs = "".join(f'<component objectid="{i + 2}"/>' for i in range(len(parts)))
        model = ('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" '
                 'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
                 'xmlns:m="http://schemas.microsoft.com/3dmanufacturing/material/2015/02">'
                 f'<resources><m:colorgroup id="1">{colors}</m:colorgroup>{objects}'
                 f'<object id="10" type="model"><components>{refs}</components></object></resources>'
                 '<build><item objectid="10"/></build></model>')
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
            z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Target="/3D/3dmodel.model" Id="r0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
            z.writestr("3D/3dmodel.model", model)

    def open_slicer(self, name, path):
        if name in self.slicers:
            subprocess.Popen([self.slicers[name], str(path)])
        else:
            os.startfile(str(path))
