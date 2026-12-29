import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from kipy import KiCad
from kipy.board_types import (ArcTrack, BoardArc, BoardCircle, BoardPolygon,
                              BoardRectangle, BoardSegment, Track)
from kipy.proto.board.board_types_pb2 import BoardLayer

import geometry as g
from extras import Extras, STORE, rect, solids_of, touches
from winfront import open_in_front
from build123d import (Axis, Compound, Edge, Location, Plane, Vector,
                       export_stl, import_step, Face, Solid, Wire)

LAYER = "auto"


def run(board, log):
    tracks = board.get_tracks()
    straight = [t for t in tracks if isinstance(t, Track)]
    if LAYER == "auto":
        back = sum(t.layer == BoardLayer.BL_B_Cu for t in tracks)
        front = sum(t.layer == BoardLayer.BL_F_Cu for t in tracks)
        layer = BoardLayer.BL_B_Cu if back > front else BoardLayer.BL_F_Cu
    else:
        layer = BoardLayer.BL_B_Cu if LAYER == "B" else BoardLayer.BL_F_Cu
    bottom = layer == BoardLayer.BL_B_Cu
    log.append("Layer: " + ("B.Cu" if bottom else "F.Cu"))
    sx = 1

    def pt(v):
        return (sx * v.x / 1e6, -v.y / 1e6)

    def vec(v):
        return Vector(*pt(v), 0)

    def line(a, b):
        return Edge.make_line(vec(a), vec(b))

    def arc(s, m, e):
        return Edge.make_three_point_arc(vec(s), vec(m), vec(e))

    outline = []
    for s in board.get_shapes():
        if s.layer != BoardLayer.BL_Edge_Cuts:
            continue
        if isinstance(s, BoardSegment):
            outline.append(line(s.start, s.end))
        elif isinstance(s, BoardArc):
            outline.append(arc(s.start, s.mid, s.end))
        elif isinstance(s, BoardCircle):
            r = s.radius() / 1e6
            outline.append(Edge.make_circle(r).translate(vec(s.center)))
        elif isinstance(s, BoardRectangle):
            outline += g.rectangle(pt(s.top_left), pt(s.bottom_right),
                                   s._graphic_proto.rectangle.corner_radius.value_nm / 1e6)
        else:
            log.append(f"WARNING: outline shape {type(s).__name__} not supported yet.")

    copper, holes = [], []
    for t in straight:
        if t.layer == layer:
            copper.append(g.slot(pt(t.start), pt(t.end), t.width / 1e6))

    pads = list(board.get_pads())
    polys = board.get_pad_shapes_as_polygons(pads, layer) if pads else []
    for poly in polys:
        if poly is None:
            continue
        points = []
        for node in poly.outline.nodes:
            if node.has_point:
                points.append(pt(node.point))
            elif node.has_arc:
                points += [pt(node.arc.start), pt(node.arc.mid), pt(node.arc.end)]
        points = [p for i, p in enumerate(points) if p != points[i - 1]]
        if len(points) >= 3:
            copper.append(g.polygon(points))

    def add_hole(item):
        d = item.padstack.drill.diameter
        if d.x > 0:
            angle = item.padstack.angle.degrees
            holes.append(g.drill(pt(item.position), d.x / 1e6, (d.y or d.x) / 1e6,
                                 angle))

    for pad in pads:
        add_hole(pad)
    for via in board.get_vias():
        layers = via.padstack.copper_layers
        if layers:
            copper.append(g.circle(pt(via.position), layers[0].size.x / 1e6))
        add_hole(via)

    arcs = sum(isinstance(t, ArcTrack) and t.layer == layer for t in tracks)
    if arcs:
        log.append(f"WARNING: {arcs} arc tracks are not exported yet.")
    if board.get_zones():
        log.append("WARNING: zones are not exported yet.")
    log.append(f"{len(copper)} copper shapes, {len(holes)} holes")

    if not outline:
        raise ValueError("No board outline found on Edge.Cuts.")
    return outline, copper, holes, bottom


@contextlib.contextmanager
def live_board(board, log):
    """Path to a temporary copy of the board as it is in the editor, saved or not."""
    folder = Path(board.get_project().path)
    original = folder / board.name
    copy = folder / "_3dpcb_live.kicad_pcb"
    try:
        copy.write_text(board.get_as_string(), encoding="utf-8")
        project = original.with_suffix(".kicad_pro")
        if project.is_file():
            shutil.copy(project, copy.with_suffix(".kicad_pro"))
        src = copy
    except Exception:
        log.append("Using the saved file:\n" + traceback.format_exc())
        src = original
    try:
        yield src
    finally:
        for f in folder.glob("_3dpcb_live.*"):
            f.unlink(missing_ok=True)


def fingerprint(board):
    return hashlib.sha1(board.get_as_string().encode()).hexdigest()


def footprint_key(text):
    """Changes only when footprints or their 3D models change."""
    found = []
    for block in re.findall(r"^\t\(footprint.*?^\t\)", text, re.M | re.S):
        found.append("".join(re.findall(r'^\t(?:\(footprint|\t\((?:at|layer)\b|\t\(property "Reference").*$', block, re.M)))
        found += re.findall(r"^\t\t\(model.*?^\t\t\)", block, re.M | re.S)
    return hashlib.sha1(("".join(found) or text).encode()).hexdigest()


def export_parts(cli, src, log, fmt="glb", only=None):
    try:
        out = Path(tempfile.mkdtemp()) / f"parts.{fmt}"
        chosen = [] if only is None else ["--component-filter", ",".join(only)]
        r = subprocess.run([cli, "pcb", "export", fmt, *chosen, "--no-board-body", "--subst-models",
                            "--force", "-o", str(out), str(src)], capture_output=True, text=True,
                           timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.exists():
            return out.read_bytes()
        log.append("Components missing: " + r.stderr + r.stdout)
    except Exception:
        log.append(traceback.format_exc())
    return b""


def settings(data, q):
    bottom = data[3] != bool(q.get("swap"))
    return float(q["plate"]), float(q["height"]), bottom


def make(data, q):
    """The exact solid, needed for the export only."""
    outline, copper, holes, _ = data
    plate, height, bottom = settings(data, q)
    body = g.build(outline, copper, holes, plate, height)
    view = body
    if bottom:
        view = body.mirror(Plane.XY).translate((0, 0, plate))
    printed = body.mirror(Plane.YZ) if bottom else body
    return view, printed


def preview_mesh(data, q):
    """Same look as make(), but without joining the traces, which is much faster."""
    outline, copper, holes, _ = data
    plate, height, bottom = settings(data, q)
    board = g.build(outline, [], holes, plate, height)
    cuts = list(holes) + [Face(w) for w in sorted(Wire.combine(outline), key=lambda w: Face(w).area)[:-1]]
    cuts = [(rect(f), Solid.extrude(f.translate((0, 0, plate - 1)), Vector(0, 0, height + 2))) for f in cuts]
    parts = [board]
    for face in copper:
        prism = Solid.extrude(face.translate((0, 0, plate)), Vector(0, 0, height))
        near = [c for box, c in cuts if touches(box, rect(face))]
        parts += solids_of(prism.cut(*near)) if near else [prism]
    view = Compound(children=parts)
    if bottom:
        view = view.mirror(Plane.XY).translate((0, 0, plate))
    return view


def with_components(data, q, printed, step_file):
    plate = float(q["plate"])
    bottom = data[3] != bool(q.get("swap"))
    imported = import_step(str(step_file))
    parts = []
    for part in list(imported.children) or [imported]:
        if part.bounding_box().max.Z > 2:
            part = part.moved(Location((0, 0, plate - 1.6)))
        if bottom:
            part = part.rotate(Axis.Y, 180).moved(Location((0, 0, plate)))
        parts.append(part)
    return Compound(children=[printed, *parts])


def open_window(url):
    for var in ("ProgramFiles(x86)", "ProgramFiles"):
        edge = Path(os.environ.get(var, "")) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1200,900",
                              "--disable-features=Translate"])
            return
    webbrowser.open(url)


def serve(data, parts, target, name, log, step_parts, fx, reload, stamp):
    page = (Path(__file__).parent / "view.html").read_bytes()

    saved = [target / f"{name}_3dpcb.step"]
    current = {"data": data, "parts": parts, "stamp": stamp(), "built": {}}

    class Handler(BaseHTTPRequestHandler):
        def send(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/changed":
                try:
                    changed = stamp() != current["stamp"]
                except Exception:  # KiCad is busy or closed: ask again later
                    changed = False
                self.send(json.dumps({"changed": changed}).encode(), "application/json")
            elif self.path == "/favicon.png":
                self.send((Path(__file__).parent / "favicon.png").read_bytes(), "image/png")
            elif self.path == "/state":
                self.send(json.dumps(fx.state()).encode(), "application/json")
            elif self.path.split("?")[0] == "/parts.glb":
                self.send(current["parts"], "model/gltf-binary")
            else:
                self.send(page, "text/html; charset=utf-8")

        def do_POST(self):
            try:
                if self.headers.get("Content-Type") != "application/json":
                    return self.send_error(403)
                q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/open":
                    open_in_front(saved[0].parent)
                    return self.send(b"ok", "text/plain")
                if self.path == "/settings":
                    STORE.write_text(json.dumps(q))
                    return self.send(b"ok", "text/plain")
                if self.path == "/reload":
                    new_stamp = stamp()
                    new_data, new_parts = reload()
                    current.update(data=new_data, parts=new_parts, stamp=new_stamp, built={})
                    return self.send(b"ok", "text/plain")
                if self.path == "/hide":
                    fx.hide(q.get("keys"), q.get("hidden"), q.get("parts", False))
                    return self.send(b"ok", "text/plain")
                data = current["data"]
                copper_bottom = settings(data, q)[2]
                if self.path == "/silk":
                    return self.send(json.dumps(fx.preview(q, copper_bottom)).encode(), "application/json")
                if self.path == "/mesh":
                    tmp = Path(tempfile.mkdtemp()) / "v.stl"
                    export_stl(preview_mesh(data, q), str(tmp), tolerance=0.02, angular_tolerance=0.3)
                    return self.send(tmp.read_bytes(), "model/stl")
                key = settings(data, q)
                if key not in current["built"]:
                    current["built"] = {key: make(data, q)}
                printed = current["built"][key][1]
                # a copy, because the export changes its colour
                printed = copy.copy(printed)
                if self.path == "/slicer":
                    out = target / f"{name}_3dpcb.3mf"
                    fx.write_3mf(fx.printed(q, printed, copper_bottom), q, out)
                    fx.open_slicer(q.get("slicer"), out)
                    saved[0] = out
                    self.send(str(out).encode(), "text/plain; charset=utf-8")
                elif self.path == "/save":
                    out = target / f"{name}_3dpcb.step"
                    shapes = fx.printed(q, printed, copper_bottom)
                    printed = Compound(children=shapes) if len(shapes) > 1 else shapes[0]
                    only = None
                    if fx.hidden_parts:
                        only = [r for r in fx.refs if r not in fx.hidden_parts]
                    if q.get("components") and only != []:
                        raw = step_parts(only)
                        if not raw:
                            raise ValueError("No components exported")
                        tmp = Path(tempfile.mkdtemp()) / "parts.step"
                        tmp.write_bytes(raw)
                        out = target / f"{name}_3dpcb_components.step"
                        printed = with_components(data, q, printed, tmp)
                    g.save(printed, out)
                    saved[0] = out
                    self.send(str(out).encode(), "text/plain; charset=utf-8")
                else:
                    self.send_error(404)
            except Exception as ex:
                log.append(traceback.format_exc())
                self.send_error(500, explain=str(ex))

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 1800
    idle = []
    server.handle_timeout = lambda: idle.append(1)
    open_window(f"http://127.0.0.1:{server.server_port}/")
    while not idle:
        server.handle_request()


def main():
    log, target = [], Path.home()
    try:
        kicad = KiCad()
        board = kicad.get_board()
        target = Path(board.get_project().path)
        cache = {}

        def read_board():
            """Board geometry, silkscreen and components; components are only exported again if needed."""
            data = run(board, log)
            cli = kicad.get_kicad_binary_path("kicad-cli")
            with live_board(board, log) as src, ThreadPoolExecutor() as pool:
                key = footprint_key(src.read_text(encoding="utf-8"))
                job = None
                if cache.get("key") != key:
                    job = pool.submit(export_parts, cli, src, log)
                if "fx" in cache:
                    cache["fx"].load(src, data)
                else:
                    cache["fx"] = Extras(kicad, log, src, data, target / board.name)
                if job:
                    cache["parts"] = job.result()
                    cache["key"] = key if cache["parts"] else None
            return data, cache["parts"]

        data, parts = read_board()
        (target / "3dpcb_log.txt").write_text("\n".join(log), encoding="utf-8")

        def step_parts(only):
            with live_board(board, log) as src:
                return export_parts(kicad.get_kicad_binary_path("kicad-cli"), src, log, "step", only)

        serve(data, parts, target, Path(board.name).stem, log, step_parts, cache["fx"],
              read_board, lambda: fingerprint(board))
    except Exception:
        log.append(traceback.format_exc())
    (target / "3dpcb_log.txt").write_text("\n".join(log), encoding="utf-8")


if __name__ == "__main__":
    main()
