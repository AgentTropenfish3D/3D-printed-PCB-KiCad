"""Reine 3D-Geometrie. Alle Maße in mm, Y zeigt nach oben."""
import math
from build123d import Edge, Face, Wire, Vector, Solid, export_step


def _v(p):
    return Vector(p[0], p[1], 0)


def circle(c, d):
    return Face(Wire([Edge.make_circle(d / 2).translate(_v(c))]))


def slot(a, b, w):
    """Gerade mit runden Enden (Leiterbahn oder Langloch)."""
    a, b = _v(a), _v(b)
    if (b - a).length < 1e-4:
        return circle((a.X, a.Y), w)
    u = (b - a).normalized()
    n = Vector(-u.Y, u.X, 0) * (w / 2)
    u = u * (w / 2)
    return Face(Wire([
        Edge.make_line(a + n, b + n),
        Edge.make_three_point_arc(b + n, b + u, b - n),
        Edge.make_line(b - n, a - n),
        Edge.make_three_point_arc(a - n, a - u, a + n),
    ]))


def polygon(points):
    return Face(Wire.make_polygon([_v(p) for p in points], close=True))


def rectangle(p, q, r=0):
    """Kanten eines Rechtecks, optional mit Eckenradius r."""
    x0, x1 = sorted((p[0], q[0]))
    y0, y1 = sorted((p[1], q[1]))
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    if r <= 1e-4:
        return polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]).edges()
    k = r * (1 - math.cos(math.pi / 4))
    edges = []

    def line(a, b):
        if math.dist(a, b) > 1e-6:
            edges.append(Edge.make_line(_v(a), _v(b)))

    def arc(a, m, b):
        edges.append(Edge.make_three_point_arc(_v(a), _v(m), _v(b)))

    line((x0 + r, y0), (x1 - r, y0))
    arc((x1 - r, y0), (x1 - k, y0 + k), (x1, y0 + r))
    line((x1, y0 + r), (x1, y1 - r))
    arc((x1, y1 - r), (x1 - k, y1 - k), (x1 - r, y1))
    line((x1 - r, y1), (x0 + r, y1))
    arc((x0 + r, y1), (x0 + k, y1 - k), (x0, y1 - r))
    line((x0, y1 - r), (x0, y0 + r))
    arc((x0, y0 + r), (x0 + k, y0 + k), (x0 + r, y0))
    return edges


def drill(center, dx, dy, angle):
    """Rundloch oder Langloch, angle in Grad gegen den Uhrzeigersinn."""
    if abs(dx - dy) < 1e-4:
        return circle(center, dx)
    half = abs(dx - dy) / 2
    a = math.radians(angle + (0 if dx > dy else 90))
    ox, oy = half * math.cos(a), half * math.sin(a)
    cx, cy = center
    return slot((cx - ox, cy - oy), (cx + ox, cy + oy), min(dx, dy))


def build(outline_edges, copper, holes, plate_h, copper_h):
    wires = Wire.combine(outline_edges)
    if not wires or not all(w.is_closed for w in wires):
        raise ValueError("Platinenumriss (Edge.Cuts) ist nicht geschlossen.")
    wires = sorted(wires, key=lambda w: Face(w).area, reverse=True)

    def prism(face, z, h):
        return Solid.extrude(face.translate((0, 0, z)), Vector(0, 0, h))

    body = prism(Face(wires[0]), 0, plate_h)
    if copper:
        body = body.fuse(*[prism(f, plate_h, copper_h) for f in copper])
    cuts = [prism(f, -1, plate_h + copper_h + 2) for f in holes]
    cuts += [prism(Face(w), -1, plate_h + copper_h + 2) for w in wires[1:]]
    if cuts:
        body = body.cut(*cuts)
    return body.clean()


def save(body, path):
    export_step(body, str(path))
