"""Exportiert Umriss + Kupfer einer Lage als STEP (KiCad 10, IPC-API)."""
import json
import os
import subprocess
import tempfile
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from kipy import KiCad
from kipy.board_types import (ArcTrack, BoardArc, BoardCircle, BoardPolygon,
                              BoardRectangle, BoardSegment, Track)
from kipy.proto.board.board_types_pb2 import BoardLayer

import geometry as g
from winfront import open_in_front
from build123d import (Axis, Compound, Edge, Location, Plane, Vector, export_stl,
                      import_step)

# ---- Einstellungen ----
LAGE = "auto"  # "auto", "F" oder "B"


def run(board, log):
    tracks = board.get_tracks()
    straight = [t for t in tracks if isinstance(t, Track)]
    if LAGE == "auto":
        back = sum(t.layer == BoardLayer.BL_B_Cu for t in tracks)
        front = sum(t.layer == BoardLayer.BL_F_Cu for t in tracks)
        layer = BoardLayer.BL_B_Cu if back > front else BoardLayer.BL_F_Cu
    else:
        layer = BoardLayer.BL_B_Cu if LAGE == "B" else BoardLayer.BL_F_Cu
    bottom = layer == BoardLayer.BL_B_Cu
    log.append("Lage: " + ("B.Cu" if bottom else "F.Cu"))
    sx = 1  # KiCad-Draufsicht; gedreht wird erst beim Export

    def pt(v):  # nm, Y nach unten -> mm, Y nach oben
        return (sx * v.x / 1e6, -v.y / 1e6)

    def vec(v):
        return Vector(*pt(v), 0)

    def line(a, b):
        return Edge.make_line(vec(a), vec(b))

    def arc(s, m, e):
        return Edge.make_three_point_arc(vec(s), vec(m), vec(e))

    # Umriss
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
            log.append(f"WARNUNG: Umriss-Form {type(s).__name__} noch nicht unterstützt.")

    copper, holes = [], []
    for t in straight:
        if t.layer == layer:
            copper.append(g.slot(pt(t.start), pt(t.end), t.width / 1e6))

    pads = list(board.get_pads())
    polys = board.get_pad_shapes_as_polygons(pads, layer) if pads else []
    # Die Liste enthält nur Pads mit Form auf dieser Lage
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
            # Beim Umdrehen wird der Winkel gespiegelt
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
        log.append(f"WARNUNG: {arcs} Bogen-Leiterbahnen fehlen noch (Schritt 2).")
    if board.get_zones():
        log.append("WARNUNG: Zonen werden noch nicht exportiert (Schritt 2).")
    log.append(f"{len(copper)} Kupferformen, {len(holes)} Löcher")

    if not outline:
        raise ValueError("Kein Umriss auf Edge.Cuts gefunden.")
    return outline, copper, holes, bottom


def components(kicad, board, log, fmt="glb"):
    """Bauteile als GLB über kicad-cli (liest die gespeicherte Datei)."""
    try:
        cli = kicad.get_kicad_binary_path("kicad-cli")
        src = Path(board.get_project().path) / board.name
        out = Path(tempfile.mkdtemp()) / f"parts.{fmt}"
        r = subprocess.run([cli, "pcb", "export", fmt, "--no-board-body", "--subst-models",
                            "--force", "-o", str(out), str(src)], capture_output=True, text=True,
                           timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.exists():
            return out.read_bytes()
        log.append("Bauteile fehlen: " + r.stderr + r.stdout)
    except Exception:
        log.append(traceback.format_exc())
    return b""


def make(data, q):
    """Liefert (Vorschau, Druckmodell)."""
    outline, copper, holes, bottom = data
    if q.get("swap"):  # Kupfer auf die andere Plattenseite, XY bleibt gleich
        bottom = not bottom
    plate, height = float(q["plate"]), float(q["height"])
    body = g.build(outline, copper, holes, plate, height)
    view = body
    if bottom:  # Kupfer liegt in echt unter der Platte
        view = body.mirror(Plane.XY).translate((0, 0, plate))
    printed = body.mirror(Plane.YZ) if bottom else body
    return view, printed


def with_components(data, q, printed, step_file):
    """Druckmodell plus Bauteile aus der KiCad-STEP zu einer Baugruppe."""
    plate = float(q["plate"])
    bottom = data[3] != bool(q.get("swap"))
    imported = import_step(str(step_file))
    parts = []
    for part in list(imported.children) or [imported]:
        if part.bounding_box().max.Z > 2:  # sitzt oben auf der 1,6-mm-Platine
            part = part.moved(Location((0, 0, plate - 1.6)))
        if bottom:  # gleiche Drehung wie die Platte, Kupfer nach oben
            part = part.rotate(Axis.Y, 180).moved(Location((0, 0, plate)))
        parts.append(part)
    return Compound(children=[printed, *parts])


def open_window(url):
    """Eigenes Fenster ohne Adressleiste (Edge App-Modus), sonst Standardbrowser."""
    for var in ("ProgramFiles(x86)", "ProgramFiles"):
        edge = Path(os.environ.get(var, "")) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1100,800"])
            return
    webbrowser.open(url)


def serve(data, parts, target, name, log, step_parts):
    page = (Path(__file__).parent / "view.html").read_bytes()

    saved = [target / f"{name}_3dpcb.step"]

    class Handler(BaseHTTPRequestHandler):
        def send(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/parts.glb":
                self.send(parts, "model/gltf-binary")
            else:
                self.send(page, "text/html; charset=utf-8")

        def do_POST(self):
            try:
                if self.headers.get("Content-Type") != "application/json":
                    return self.send_error(403)
                q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/open":  # Ordner im Standard-Dateimanager
                    open_in_front(saved[0].parent)
                    return self.send(b"ok", "text/plain")
                view, printed = make(data, q)
                if self.path == "/save":
                    out = target / f"{name}_3dpcb.step"
                    if q.get("components"):
                        raw = step_parts()
                        if not raw:
                            raise ValueError("Keine Bauteile exportiert")
                        tmp = Path(tempfile.mkdtemp()) / "parts.step"
                        tmp.write_bytes(raw)
                        out = target / f"{name}_3dpcb_bauteile.step"
                        printed = with_components(data, q, printed, tmp)
                    g.save(printed, out)
                    saved[0] = out
                    self.send(str(out).encode(), "text/plain; charset=utf-8")
                else:
                    tmp = Path(tempfile.mkdtemp()) / "v.stl"
                    export_stl(view, str(tmp))
                    self.send(tmp.read_bytes(), "model/stl")
            except Exception as ex:
                log.append(traceback.format_exc())
                self.send_error(500, explain=str(ex))

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 1800  # nach 30 min ohne Anfrage beenden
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
        data = run(board, log)
        parts = components(kicad, board, log)
        (target / "3dpcb_log.txt").write_text("\n".join(log), encoding="utf-8")
        serve(data, parts, target, Path(board.name).stem, log,
              lambda: components(kicad, board, log, "step"))
    except Exception:
        log.append(traceback.format_exc())
    (target / "3dpcb_log.txt").write_text("\n".join(log), encoding="utf-8")


if __name__ == "__main__":
    main()
