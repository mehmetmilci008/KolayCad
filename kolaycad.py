# -*- coding: utf-8 -*-
"""
KolayCAD - AutoCAD tarzı, portable DWG/DXF düzenleyici
PySide6 + ezdxf  |  DWG desteği: ODA File Converter (ücretsiz)
"""
from __future__ import annotations

import glob
import math
import os
import shutil
import sys
import tempfile
import traceback
from collections import defaultdict

os.environ.setdefault("QT_API", "pyside6")

import ezdxf  # noqa: E402
from ezdxf import colors as ezcolors  # noqa: E402
from ezdxf.addons import odafc  # noqa: E402
from ezdxf.addons.drawing import Frontend, RenderContext  # noqa: E402
from ezdxf.addons.drawing.config import Configuration  # noqa: E402
from ezdxf.addons.drawing.pyqt import PyQtBackend  # noqa: E402
from ezdxf.math import Matrix44, Vec2, Vec3, bulge_to_arc  # noqa: E402
from PySide6 import QtCore as qc  # noqa: E402
from PySide6 import QtGui as qg  # noqa: E402
from PySide6 import QtWidgets as qw  # noqa: E402

APP_NAME = "KolayCAD"
APP_VERSION = "1.1"
TOP_KEY = qc.Qt.UserRole + 10
HL_COLOR = qg.QColor("#3d9bff")

DWG_VERSIONS = [
    ("AutoCAD 2018-2025 DWG", "R2018"),
    ("AutoCAD 2013 DWG", "R2013"),
    ("AutoCAD 2010 DWG", "R2010"),
    ("AutoCAD 2007 DWG", "R2007"),
    ("AutoCAD 2004 DWG", "R2004"),
    ("AutoCAD 2000 DWG", "R2000"),
]
ACI_NAMES = [
    (256, "KatmanaGöre"), (1, "Kırmızı"), (2, "Sarı"), (3, "Yeşil"), (4, "Camgöbeği"),
    (5, "Mavi"), (6, "Macenta"), (7, "Beyaz/Siyah"), (8, "Koyu Gri"), (9, "Açık Gri"),
    (0, "BloğaGöre"),
]


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def aci_qcolor(aci: int) -> qg.QColor:
    if aci in (0, 256) or aci is None:
        return qg.QColor("#ffffff")
    try:
        r, g, b = ezcolors.aci2rgb(aci)
        return qg.QColor(r, g, b)
    except Exception:
        return qg.QColor("#ffffff")


def fmt(v: float, dec: int = 3) -> str:
    s = f"{v:.{dec}f}".rstrip("0").rstrip(".")
    return s if s not in ("-0", "") else "0"


# --------------------------------------------------------------------------- ODA
class ODA:
    """ODA File Converter yolunu bulur ve ezdxf'e tanıtır."""

    @staticmethod
    def candidates() -> list[str]:
        base = app_dir()
        c = [
            os.path.join(base, "ODAFileConverter", "ODAFileConverter.exe"),
            os.path.join(base, "ODAFileConverter.exe"),
        ]
        c += glob.glob(os.path.join(base, "ODA*", "ODAFileConverter.exe"))
        c += glob.glob(os.path.join(base, "ODA*", "*", "ODAFileConverter.exe"))
        for pf in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                   os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            c += sorted(glob.glob(os.path.join(pf, "ODA", "*", "ODAFileConverter.exe")), reverse=True)
        return c

    @staticmethod
    def find(settings: qc.QSettings) -> str | None:
        user = settings.value("oda_path", "", str)
        for p in ([user] if user else []) + ODA.candidates():
            if p and os.path.isfile(p):
                return p
        if sys.platform != "win32" and shutil.which("ODAFileConverter"):
            return shutil.which("ODAFileConverter")
        return None

    @staticmethod
    def configure(path: str):
        if sys.platform == "win32":
            ezdxf.options.set("odafc-addon", "win_exec_path", f'"{path}"')
        else:
            ezdxf.options.set("odafc-addon", "unix_exec_path", path)


# ------------------------------------------------------------------ geometry
def is_flipped(e) -> bool:
    """Ekstrüzyon -Z mi? (AYNA komutu yay/daire/çoklu çizgiyi böyle üretir.)"""
    try:
        return float(e.dxf.get("extrusion", (0, 0, 1))[2]) < 0
    except Exception:
        return False


def ocs_xy(e, x, y) -> Vec2:
    """Düzlemsel OCS (±Z) koordinatını WCS 2B'ye çevirir."""
    return Vec2(-x, y) if is_flipped(e) else Vec2(x, y)


def arc_wcs(e):
    """CIRCLE/ARC → (merkez, r, sa, ea) WCS'de, saat yönü tersine. Daire için sa=ea=None."""
    c = Vec2(e.dxf.center)
    flip = is_flipped(e)
    if flip:
        c = Vec2(-c.x, c.y)
    if e.dxftype() == "CIRCLE":
        return c, e.dxf.radius, None, None
    sa, ea = e.dxf.start_angle, e.dxf.end_angle
    if flip:
        sa, ea = 180.0 - ea, 180.0 - sa
    return c, e.dxf.radius, sa % 360, ea % 360


def lw_wcs(e):
    """LWPOLYLINE köşeleri WCS'de: [(x, y, bulge), ...]."""
    pts = list(e.get_points("xyb"))
    if is_flipped(e):
        return [(-x, y, -b) for x, y, b in pts]
    return [(x, y, b) for x, y, b in pts]


def entity_prims(e, depth=0):
    """Snap / kesişim için basit geometri: ('L',a,b) ('C',c,r,sa,ea|None) ('P',p)."""
    out = []
    t = e.dxftype()
    try:
        if t == "LINE":
            out.append(("L", Vec2(e.dxf.start), Vec2(e.dxf.end)))
        elif t in ("CIRCLE", "ARC"):
            out.append(("C", *arc_wcs(e)))
        elif t == "LWPOLYLINE":
            pts = lw_wcs(e)
            n = len(pts)
            segs = n if e.closed else n - 1
            for i in range(segs):
                x1, y1, b = pts[i]
                x2, y2, _ = pts[(i + 1) % n]
                a, c = Vec2(x1, y1), Vec2(x2, y2)
                if abs(b) > 1e-9:
                    center, sa, ea, r = bulge_to_arc(a, c, b)
                    out.append(("C", Vec2(center), r, math.degrees(sa), math.degrees(ea)))
                else:
                    out.append(("L", a, c))
        elif t in ("POINT",):
            out.append(("P", Vec2(e.dxf.location)))
        elif t in ("TEXT", "MTEXT"):
            out.append(("P", Vec2(e.dxf.insert)))
        elif t == "ELLIPSE":
            out.append(("P", Vec2(e.dxf.center)))
            pts = [Vec2(p) for p in e.flattening(0.5)]
            out += [("L", pts[i], pts[i + 1]) for i in range(len(pts) - 1)][:400]
            out.append(("P", pts[0]))
            out.append(("P", pts[-1]))
        elif t == "SPLINE":
            pts = [Vec2(p) for p in e.flattening(0.5)]
            out += [("L", pts[i], pts[i + 1]) for i in range(len(pts) - 1)][:400]
        elif t in ("POLYLINE", "INSERT") and depth < 3:
            if t == "INSERT":
                out.append(("P", Vec2(e.dxf.insert)))
            for ve in e.virtual_entities():
                out += entity_prims(ve, depth + 1)
                if len(out) > 3000:
                    break
    except Exception:
        pass
    return out


def angle_in_arc(ang, sa, ea):
    if sa is None:
        return True
    ang %= 360
    sa %= 360
    ea %= 360
    if sa <= ea:
        return sa - 1e-7 <= ang <= ea + 1e-7
    return ang >= sa - 1e-7 or ang <= ea + 1e-7


def prim_snaps(p):
    k = p[0]
    if k == "L":
        a, b = p[1], p[2]
        return [("end", a), ("end", b), ("mid", a.lerp(b))]
    if k == "P":
        return [("node", p[1])]
    c, r, sa, ea = p[1], p[2], p[3], p[4]
    res = [("cen", c)]
    for q in (0, 90, 180, 270):
        if angle_in_arc(q, sa, ea):
            res.append(("quad", c + Vec2.from_deg_angle(q, r)))
    if sa is not None:
        res.append(("end", c + Vec2.from_deg_angle(sa, r)))
        res.append(("end", c + Vec2.from_deg_angle(ea, r)))
        span = (ea - sa) % 360
        res.append(("mid", c + Vec2.from_deg_angle(sa + span / 2, r)))
    return res


def seg_seg(a, b, c, d):
    r = b - a
    s = d - c
    den = r.x * s.y - r.y * s.x
    if abs(den) < 1e-12:
        return []
    t = ((c - a).x * s.y - (c - a).y * s.x) / den
    u = ((c - a).x * r.y - (c - a).y * r.x) / den
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return [a + r * t]
    return []


def seg_circle(a, b, c, rad, sa, ea):
    d = b - a
    f = a - c
    A = d.dot(d)
    if A < 1e-18:
        return []
    B = 2 * f.dot(d)
    C = f.dot(f) - rad * rad
    disc = B * B - 4 * A * C
    if disc < 0:
        return []
    sq = math.sqrt(disc)
    res = []
    for t in ((-B - sq) / (2 * A), (-B + sq) / (2 * A)):
        if -1e-9 <= t <= 1 + 1e-9:
            p = a + d * t
            if angle_in_arc((p - c).angle_deg, sa, ea):
                res.append(p)
    return res


def circle_circle(c1, r1, s1, e1, c2, r2, s2, e2):
    d = c1.distance(c2)
    if d < 1e-12 or d > r1 + r2 + 1e-9 or d < abs(r1 - r2) - 1e-9:
        return []
    a = (r1 * r1 - r2 * r2 + d * d) / (2 * d)
    h = math.sqrt(max(r1 * r1 - a * a, 0))
    m = c1 + (c2 - c1) * (a / d)
    off = Vec2(-(c2 - c1).y, (c2 - c1).x) * (h / d)
    res = []
    for p in (m + off, m - off):
        if angle_in_arc((p - c1).angle_deg, s1, e1) and angle_in_arc((p - c2).angle_deg, s2, e2):
            res.append(p)
    return res


def prim_intersections(p, q):
    if p[0] == "P" or q[0] == "P":
        return []
    if p[0] == "L" and q[0] == "L":
        return seg_seg(p[1], p[2], q[1], q[2])
    if p[0] == "L":
        return seg_circle(p[1], p[2], *q[1:])
    if q[0] == "L":
        return seg_circle(q[1], q[2], *p[1:])
    return circle_circle(*p[1:], *q[1:])


def nearest_on_prim(p, pt):
    if p[0] == "L":
        a, b = p[1], p[2]
        d = b - a
        L = d.dot(d)
        if L < 1e-18:
            return a
        t = max(0.0, min(1.0, (pt - a).dot(d) / L))
        return a + d * t
    if p[0] == "C":
        c, r, sa, ea = p[1:]
        v = pt - c
        if v.magnitude < 1e-12:
            return None
        ang = v.angle_deg
        if angle_in_arc(ang, sa, ea):
            return c + v.normalize(r)
        return None
    return p[1]


def perp_on_prim(p, base):
    if p[0] == "L":
        a, b = p[1], p[2]
        d = b - a
        L = d.dot(d)
        if L < 1e-18:
            return None
        t = (base - a).dot(d) / L
        if -1e-9 <= t <= 1 + 1e-9:
            return a + d * t
    elif p[0] == "C":
        return nearest_on_prim(p, base)
    return None


def circle_3p(p1, p2, p3):
    ax, ay, bx, by, cx, cy = p1.x, p1.y, p2.x, p2.y, p3.x, p3.y
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    c = Vec2(ux, uy)
    return c, c.distance(p1)


class PointSet:
    """Toleranslı nokta kümesi (ızgara karması)."""

    def __init__(self, tol=1e-5):
        self.g = tol
        self.d = defaultdict(list)

    def _k(self, v):
        return math.floor(v.x / self.g), math.floor(v.y / self.g)

    def add(self, v, data=None):
        self.d[self._k(v)].append((Vec2(v), data))

    def find_all(self, v):
        v = Vec2(v)
        kx, ky = self._k(v)
        res = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q, data in self.d.get((kx + dx, ky + dy), ()):
                    if q.distance(v) <= self.g:
                        res.append(data)
        return res

    def __contains__(self, v):
        return bool(self.find_all(v))


def entity_ends(e):
    """Bağlantı (kontur) tespiti için uç noktalar."""
    t = e.dxftype()
    try:
        if t == "LINE":
            return [Vec2(e.dxf.start), Vec2(e.dxf.end)]
        if t == "ARC":
            c, r, sa, ea = arc_wcs(e)
            return [c + Vec2.from_deg_angle(sa, r), c + Vec2.from_deg_angle(ea, r)]
        if t == "LWPOLYLINE":
            return [Vec2(x, y) for x, y, _ in lw_wcs(e)]
    except Exception:
        pass
    return []


def snap_points(ents) -> PointSet:
    ps = PointSet()
    for e in ents:
        for pr in entity_prims(e):
            for _, q in prim_snaps(pr):
                ps.add(q)
    return ps


# ------------------------------------------------------------------ trim geometry
TRIMMABLE = ("LINE", "ARC", "CIRCLE", "LWPOLYLINE")


class Curve:
    """LINE / ARC / CIRCLE / LWPOLYLINE için WCS'de parametrik eğri.
    Parametre s ∈ [0, n]: tam kısım segment numarası, kesirli kısım segment içi konum.
    Segmentler: ('L', a, b)  veya  ('A', merkez, r, başlangıç_açısı, süpürme_açısı(± derece))."""

    EPS = 1e-7

    def __init__(self, segs, closed, kind):
        self.segs = segs
        self.closed = closed
        self.kind = kind
        self.n = len(segs)

    @staticmethod
    def of(e) -> "Curve | None":
        t = e.dxftype()
        try:
            if t == "LINE":
                a, b = Vec2(e.dxf.start), Vec2(e.dxf.end)
                if a.distance(b) < 1e-12:
                    return None
                return Curve([("L", a, b)], False, t)
            if t in ("ARC", "CIRCLE"):
                c, r, sa, ea = arc_wcs(e)
                if r <= 1e-12:
                    return None
                if t == "CIRCLE":
                    return Curve([("A", c, r, 0.0, 360.0)], True, t)
                span = (ea - sa) % 360 or 360.0
                return Curve([("A", c, r, sa, span)], False, t)
            if t == "LWPOLYLINE":
                pts = lw_wcs(e)
                n = len(pts)
                if n < 2:
                    return None
                segs = []
                cnt = n if e.closed else n - 1
                for i in range(cnt):
                    x1, y1, bl = pts[i]
                    x2, y2, _ = pts[(i + 1) % n]
                    a, b = Vec2(x1, y1), Vec2(x2, y2)
                    if a.distance(b) < 1e-12:
                        continue
                    if abs(bl) > 1e-9:
                        c, _, _, r = bulge_to_arc(a, b, bl)
                        c = Vec2(c)
                        segs.append(("A", c, r, (a - c).angle_deg, math.degrees(4 * math.atan(bl))))
                    else:
                        segs.append(("L", a, b))
                if not segs:
                    return None
                return Curve(segs, bool(e.closed), t)
        except Exception:
            traceback.print_exc()
        return None

    # ---- segment helpers
    @staticmethod
    def seg_point(seg, u) -> Vec2:
        if seg[0] == "L":
            return seg[1].lerp(seg[2], u)
        _, c, r, a0, th = seg
        return c + Vec2.from_deg_angle(a0 + th * u, r)

    @staticmethod
    def seg_prim(seg):
        if seg[0] == "L":
            return seg
        _, c, r, a0, th = seg
        if abs(th) >= 360 - 1e-9:
            return ("C", c, r, None, None)
        return ("C", c, r, a0, a0 + th) if th > 0 else ("C", c, r, a0 + th, a0)

    @staticmethod
    def seg_u(seg, q) -> float:
        if seg[0] == "L":
            a, b = seg[1], seg[2]
            d = b - a
            return (q - a).dot(d) / d.dot(d)
        _, c, r, a0, th = seg
        ang = (q - c).angle_deg
        dd = ((ang - a0) % 360) if th > 0 else ((a0 - ang) % 360)
        if dd > 360 - 1e-7 and abs(th) < 360 - 1e-9:
            dd -= 360
        return dd / abs(th)

    def seg_nearest(self, seg, p):
        """(mesafe, u) - segment üzerindeki en yakın nokta."""
        if seg[0] == "L":
            a, b = seg[1], seg[2]
            u = max(0.0, min(1.0, self.seg_u(seg, p)))
            return a.lerp(b, u).distance(p), u
        _, c, r, a0, th = seg
        if (p - c).magnitude > 1e-12:
            u = self.seg_u(seg, p)
            if -1e-9 <= u <= 1 + 1e-9:
                return abs((p - c).magnitude - r), max(0.0, min(1.0, u))
        d0 = self.seg_point(seg, 0).distance(p)
        d1 = self.seg_point(seg, 1).distance(p)
        return (d0, 0.0) if d0 <= d1 else (d1, 1.0)

    # ---- curve helpers
    def point(self, s) -> Vec2:
        if self.closed:
            s %= self.n
        i = min(max(int(math.floor(s)), 0), self.n - 1)
        return self.seg_point(self.segs[i], s - i)

    def nearest_param(self, p) -> float:
        best = None
        for i, seg in enumerate(self.segs):
            d, u = self.seg_nearest(seg, p)
            if best is None or d < best[0]:
                best = (d, i + u)
        return best[1]

    def cuts(self, cutters) -> list[float]:
        """Kesici geometrilerle (ve kendi ardışık olmayan segmentleriyle) kesişim parametreleri."""
        res = []
        prims = [self.seg_prim(s) for s in self.segs]
        n = self.n
        for i, seg in enumerate(self.segs):
            others = list(cutters)
            if n > 2:
                for j in range(n):
                    adj = {(i - 1) % n, i, (i + 1) % n} if self.closed else {i - 1, i, i + 1}
                    if j not in adj:
                        others.append(prims[j])
            for q in others:
                if q[0] == "P":
                    continue
                for pt in prim_intersections(prims[i], q):
                    u = self.seg_u(seg, pt)
                    if -1e-9 <= u <= 1 + 1e-9:
                        res.append(i + max(0.0, min(1.0, u)))
        if self.closed:
            res = [c % n for c in res]
        res.sort()
        out = []
        for c in res:
            if not out or c - out[-1] > self.EPS:
                out.append(c)
        if self.closed and len(out) > 1 and (out[0] + n) - out[-1] <= self.EPS:
            out.pop()
        return out

    def plan(self, p, cuts):
        """Tıklanan noktaya göre silinecek ve kalacak parametre aralıkları.
        Dönüş: {'remove': (s0, s1), 'keep': [(a, b), ...]}  veya  None (kapalıda <2 kesişim)."""
        sp = self.nearest_param(p)
        n = self.n
        e = self.EPS
        if not self.closed:
            cs = [c for c in cuts if e < c < n - e]
            lo = max((c for c in cs if c < sp), default=None)
            hi = min((c for c in cs if c > sp), default=None)
            keep = []
            if lo is not None:
                keep.append((0.0, lo))
            if hi is not None:
                keep.append((hi, float(n)))
            return {"remove": (lo if lo is not None else 0.0, hi if hi is not None else float(n)), "keep": keep}
        if not cuts:
            return {"remove": (0.0, float(n)), "keep": []}
        if len(cuts) < 2:
            return None
        lo = max((c for c in cuts if c < sp), default=cuts[-1] - n)
        hi = min((c for c in cuts if c > sp), default=cuts[0] + n)
        return {"remove": (lo, hi), "keep": [(hi, lo + n)]}

    def sample(self, s0, s1) -> list[Vec2]:
        """[s0, s1] aralığını önizleme için noktalara böler."""
        pts = [self.point(s0)]
        s = s0
        while s < s1 - 1e-12:
            i = int(math.floor(s + 1e-12))
            e_ = min(i + 1, s1)
            seg = self.segs[i % self.n]
            if seg[0] == "A":
                k = max(2, int(abs(seg[4]) * (e_ - s) / 6))
                for j in range(1, k):
                    pts.append(self.seg_point(seg, (s - i) + (e_ - s) * j / k))
            pts.append(self.seg_point(seg, e_ - i))
            s = e_
        return pts

    def extract(self, s0, s1) -> list[tuple]:
        """[s0, s1] aralığını LWPOLYLINE köşelerine çevirir: [(x, y, bulge), ...]."""
        out = []
        s = s0
        while s < s1 - 1e-12:
            i = int(math.floor(s + 1e-12))
            e_ = min(i + 1, s1)
            seg = self.segs[i % self.n]
            u0, u1 = s - i, e_ - i
            if u1 - u0 > 1e-12:
                pt = self.seg_point(seg, u0)
                b = 0.0 if seg[0] == "L" else math.tan(math.radians(seg[4] * (u1 - u0)) / 4)
                out.append((pt.x, pt.y, b))
            s = e_
        end = self.point(s1)
        out.append((end.x, end.y, 0.0))
        return out


# ------------------------------------------------------------------ backend
class TrackingBackend(PyQtBackend):
    """Her çizilen Qt öğesini üst seviye DXF varlığının handle'ı ile eşler."""

    def __init__(self, scene, index):
        super().__init__(scene)
        self.index = index

    def set_item_data(self, item, entity_handle):
        super().set_item_data(item, entity_handle)
        top = self.entity_stack[0][0] if self.entity_stack else None
        h = top.dxf.handle if top is not None else None
        if h:
            item.setData(TOP_KEY, h)
            self.index[h].append(item)


# ------------------------------------------------------------------ icons
def make_icon(kind: str) -> qg.QIcon:
    pm = qg.QPixmap(64, 64)
    pm.fill(qc.Qt.transparent)
    p = qg.QPainter(pm)
    p.setRenderHint(qg.QPainter.Antialiasing)
    fg = qg.QColor("#e6e6e6")
    ac = qg.QColor("#4fb3ff")
    dm = qg.QColor("#ffcc4d")
    red = qg.QColor("#ff6b6b")
    pen = qg.QPen(fg, 4, qc.Qt.SolidLine, qc.Qt.RoundCap, qc.Qt.RoundJoin)
    p.setPen(pen)

    def dot(x, y, c=ac):
        p.save()
        p.setPen(qc.Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(qc.QPointF(x, y), 5, 5)
        p.restore()

    def arrowline(x1, y1, x2, y2):
        p.drawLine(qc.QPointF(x1, y1), qc.QPointF(x2, y2))
        ang = math.atan2(y2 - y1, x2 - x1)
        for s in (-1, 1):
            a = ang + math.pi - s * 0.45
            p.drawLine(qc.QPointF(x2, y2), qc.QPointF(x2 + 11 * math.cos(a), y2 + 11 * math.sin(a)))

    k = kind
    if k == "line":
        p.drawLine(10, 54, 54, 10); dot(10, 54); dot(54, 10)
    elif k == "pline":
        p.drawPolyline(qg.QPolygonF([qc.QPointF(8, 52), qc.QPointF(22, 18), qc.QPointF(40, 44), qc.QPointF(56, 12)]))
        for x, y in ((8, 52), (22, 18), (40, 44), (56, 12)):
            dot(x, y)
    elif k == "rect":
        p.drawRect(10, 16, 44, 32); dot(10, 48); dot(54, 16)
    elif k == "circle":
        p.drawEllipse(10, 10, 44, 44); dot(32, 32)
    elif k == "arc":
        p.drawArc(10, 14, 44, 44, 0, 180 * 16); dot(10, 36); dot(32, 14); dot(54, 36)
    elif k == "text":
        f = qg.QFont("Arial", 34, qg.QFont.Bold); p.setFont(f); p.drawText(qc.QRect(0, 0, 64, 64), qc.Qt.AlignCenter, "A")
    elif k in ("dimlin", "dimali"):
        p.setPen(qg.QPen(fg, 3))
        if k == "dimlin":
            p.drawLine(12, 50, 12, 18); p.drawLine(52, 50, 52, 18)
            p.setPen(qg.QPen(dm, 3)); arrowline(32, 24, 13, 24); arrowline(32, 24, 51, 24)
        else:
            p.drawLine(10, 50, 50, 10)
            p.setPen(qg.QPen(dm, 3)); arrowline(24, 34, 14, 44); arrowline(24, 34, 44, 14)
            p.drawLine(14, 44, 44, 14)
    elif k in ("dimrad", "dimdia"):
        p.setPen(qg.QPen(fg, 3)); p.drawEllipse(8, 8, 48, 48)
        p.setPen(qg.QPen(dm, 3))
        if k == "dimrad":
            arrowline(32, 32, 49, 15)
        else:
            arrowline(32, 32, 49, 15); arrowline(32, 32, 15, 49)
    elif k == "dimang":
        p.setPen(qg.QPen(fg, 3)); p.drawLine(8, 56, 58, 56); p.drawLine(8, 56, 46, 12)
        p.setPen(qg.QPen(dm, 3)); p.drawArc(-26, 22, 68, 68, 0, 49 * 16)
    elif k == "move":
        p.setPen(qg.QPen(ac, 4))
        arrowline(32, 32, 32, 6); arrowline(32, 32, 32, 58); arrowline(32, 32, 6, 32); arrowline(32, 32, 58, 32)
    elif k == "copy":
        p.drawRect(8, 8, 30, 30); p.setPen(qg.QPen(ac, 4)); p.drawRect(26, 26, 30, 30)
    elif k == "rotate":
        p.drawArc(10, 10, 44, 44, 30 * 16, 280 * 16); p.setPen(qg.QPen(ac, 4)); arrowline(44, 16, 52, 22)
    elif k == "scale":
        p.drawRect(8, 30, 24, 24); p.setPen(qg.QPen(ac, 4)); p.drawRect(8, 8, 48, 46); arrowline(24, 40, 50, 14)
    elif k == "mirror":
        p.setPen(qg.QPen(ac, 3, qc.Qt.DashLine)); p.drawLine(32, 4, 32, 60)
        p.setPen(pen); p.drawPolygon(qg.QPolygonF([qc.QPointF(26, 14), qc.QPointF(26, 50), qc.QPointF(8, 50)]))
        p.drawPolygon(qg.QPolygonF([qc.QPointF(38, 14), qc.QPointF(38, 50), qc.QPointF(56, 50)]))
    elif k == "erase":
        p.setPen(qg.QPen(red, 6)); p.drawLine(14, 14, 50, 50); p.drawLine(50, 14, 14, 50)
    elif k == "offset":
        p.drawArc(6, 18, 52, 52, 20 * 16, 140 * 16); p.setPen(qg.QPen(ac, 4)); p.drawArc(16, 28, 32, 32, 20 * 16, 140 * 16)
    elif k == "explode":
        p.setPen(qg.QPen(dm, 4))
        for a in range(0, 360, 45):
            r = math.radians(a)
            p.drawLine(qc.QPointF(32 + 10 * math.cos(r), 32 + 10 * math.sin(r)), qc.QPointF(32 + 24 * math.cos(r), 32 + 24 * math.sin(r)))
    elif k == "dist":
        p.setPen(qg.QPen(dm, 4)); arrowline(32, 32, 8, 32); arrowline(32, 32, 56, 32)
        p.setPen(qg.QPen(fg, 3)); p.drawLine(8, 18, 8, 46); p.drawLine(56, 18, 56, 46)
    elif k in ("undo", "redo"):
        p.setPen(qg.QPen(ac, 5))
        if k == "undo":
            p.drawArc(14, 14, 40, 36, 90 * 16, -230 * 16); arrowline(40, 14, 22, 14)
        else:
            p.drawArc(10, 14, 40, 36, 90 * 16, 230 * 16); arrowline(24, 14, 42, 14)
    elif k == "new":
        p.drawPolygon(qg.QPolygonF([qc.QPointF(14, 6), qc.QPointF(40, 6), qc.QPointF(52, 18), qc.QPointF(52, 58), qc.QPointF(14, 58)]))
    elif k == "open":
        p.setPen(qg.QPen(dm, 4)); p.drawPolygon(qg.QPolygonF([qc.QPointF(6, 14), qc.QPointF(24, 14), qc.QPointF(30, 20), qc.QPointF(58, 20), qc.QPointF(58, 52), qc.QPointF(6, 52)]))
    elif k == "save":
        p.setPen(qg.QPen(ac, 4)); p.drawRect(8, 8, 48, 48); p.drawRect(18, 8, 26, 16); p.drawRect(16, 34, 32, 22)
    elif k == "saveas":
        p.setPen(qg.QPen(ac, 4)); p.drawRect(8, 8, 40, 40); p.drawRect(16, 8, 22, 13)
        p.setPen(qg.QPen(dm, 4)); p.drawLine(36, 56, 58, 34)
    elif k == "zoomext":
        p.drawEllipse(8, 8, 34, 34); p.drawLine(38, 38, 56, 56)
        p.setPen(qg.QPen(ac, 3)); p.drawRect(17, 17, 16, 16)
    elif k == "layer":
        for i, c in enumerate((ac, dm, fg)):
            p.setPen(qg.QPen(c, 4)); y = 18 + i * 12
            p.drawPolygon(qg.QPolygonF([qc.QPointF(8, y + 6), qc.QPointF(32, y - 4), qc.QPointF(56, y + 6), qc.QPointF(32, y + 16)]))
    elif k == "dimset":
        p.setPen(qg.QPen(dm, 3)); arrowline(32, 16, 10, 16); arrowline(32, 16, 54, 16)
        p.setPen(qg.QPen(fg, 3)); p.drawEllipse(22, 30, 22, 22); p.drawLine(33, 26, 33, 56); p.drawLine(18, 41, 48, 41)
    elif k == "trim":
        p.drawLine(10, 54, 54, 10)
        p.setPen(qg.QPen(fg, 4)); p.drawLine(8, 22, 30, 22)
        p.setPen(qg.QPen(red, 4, qc.Qt.DashLine)); p.drawLine(34, 22, 58, 22)
        p.setPen(qg.QPen(red, 3)); p.drawLine(44, 34, 56, 46); p.drawLine(56, 34, 44, 46)
    elif k == "smartdim":
        p.setPen(qg.QPen(fg, 3)); p.drawLine(8, 58, 8, 22); p.drawRect(36, 36, 20, 20)
        p.setPen(qg.QPen(dm, 3)); arrowline(24, 28, 9, 28); arrowline(24, 28, 35, 28)
        p.setPen(qg.QPen(ac, 4)); arrowline(40, 14, 58, 14)
        f = qg.QFont("Arial", 12, qg.QFont.Bold); p.setFont(f); p.setPen(dm); p.drawText(qc.QRect(10, 0, 34, 22), qc.Qt.AlignCenter, "25")
    elif k == "select":
        p.setBrush(fg); p.drawPolygon(qg.QPolygonF([qc.QPointF(16, 6), qc.QPointF(16, 50), qc.QPointF(27, 40), qc.QPointF(36, 58), qc.QPointF(43, 54), qc.QPointF(34, 37), qc.QPointF(48, 36)]))
    p.end()
    return qg.QIcon(pm)


# ------------------------------------------------------------------ canvas
class CADCanvas(qw.QWidget):
    """Model alanını çizer; sahne bir önbellek görüntüsüne render edilir,
    artı imleç / önizleme bunun üzerine hızlıca çizilir."""

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.scene = qw.QGraphicsScene()
        self.scene.setItemIndexMethod(qw.QGraphicsScene.BspTreeIndex)
        self.bg = qg.QColor("#212830")
        self.cx, self.cy, self.s = 0.0, 0.0, 1.0
        self.cache: qg.QImage | None = None
        self.dirty = True
        self.mouse = qc.QPointF(-100, -100)
        self.mouse_in = False
        self.pan_last = None
        self.sel_start = None
        self.setMouseTracking(True)
        self.setFocusPolicy(qc.Qt.StrongFocus)
        self.setCursor(qc.Qt.BlankCursor)
        self.setAttribute(qc.Qt.WA_OpaquePaintEvent)
        self.setMinimumSize(200, 200)
        self.setAcceptDrops(True)

    # ---- transform
    def transform(self) -> qg.QTransform:
        w, h = self.width(), self.height()
        s = self.s
        return qg.QTransform(s, 0, 0, -s, w / 2 - self.cx * s, h / 2 + self.cy * s)

    def to_world(self, pt) -> Vec2:
        return Vec2((pt.x() - self.width() / 2) / self.s + self.cx, -(pt.y() - self.height() / 2) / self.s + self.cy)

    def to_view(self, v) -> qc.QPointF:
        return qc.QPointF((v[0] - self.cx) * self.s + self.width() / 2, -(v[1] - self.cy) * self.s + self.height() / 2)

    def visible_world_rect(self) -> qc.QRectF:
        a = self.to_world(qc.QPointF(0, 0))
        b = self.to_world(qc.QPointF(self.width(), self.height()))
        return qc.QRectF(qc.QPointF(min(a.x, b.x), min(a.y, b.y)), qc.QPointF(max(a.x, b.x), max(a.y, b.y)))

    def invalidate(self):
        self.dirty = True
        self.update()

    def zoom_extents(self):
        r = qc.QRectF()
        for it in self.scene.items():
            br = it.sceneBoundingRect()
            if br.width() > 1e12 or br.height() > 1e12:
                continue
            r = r.united(br) if not r.isNull() else br
        if r.isNull() or (r.width() <= 0 and r.height() <= 0):
            self.cx, self.cy, self.s = 0, 0, 1.0
            if r.isNull():
                self.cx, self.cy = 100, 70
                self.s = min(self.width() / 300, self.height() / 200)
            self.invalidate()
            return
        self.cx, self.cy = r.center().x(), r.center().y()
        sw = self.width() / max(r.width(), 1e-9)
        sh = self.height() / max(r.height(), 1e-9)
        self.s = max(min(sw, sh) * 0.92, 1e-9)
        self.invalidate()

    def zoom_at(self, factor, vpos):
        before = self.to_world(vpos)
        self.s = min(max(self.s * factor, 1e-9), 1e9)
        after = self.to_world(vpos)
        self.cx += before.x - after.x
        self.cy += before.y - after.y
        self.invalidate()

    # ---- painting
    def _render_cache(self):
        dpr = self.devicePixelRatioF()
        img = qg.QImage(int(self.width() * dpr), int(self.height() * dpr), qg.QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(self.bg)
        p = qg.QPainter(img)
        p.setRenderHint(qg.QPainter.Antialiasing, True)
        p.setTransform(self.transform())
        src = self.visible_world_rect()
        self.scene.render(p, src, src, qc.Qt.IgnoreAspectRatio)
        p.end()
        self.cache = img
        self.dirty = False

    def paintEvent(self, ev):
        if self.dirty or self.cache is None or self.cache.size() != (self.size() * self.devicePixelRatioF()):
            self._render_cache()
        p = qg.QPainter(self)
        p.drawImage(0, 0, self.cache)
        p.setRenderHint(qg.QPainter.Antialiasing, True)
        self.draw_ucs(p)
        self.app.draw_overlay(p, self)
        p.end()

    def draw_ucs(self, p):
        o = self.to_view((0, 0))
        h = self.height()
        x0, y0 = 30, h - 30
        p.setPen(qg.QPen(qg.QColor("#ff5555"), 2))
        p.drawLine(x0, y0, x0 + 40, y0)
        p.drawText(x0 + 44, y0 + 5, "X")
        p.setPen(qg.QPen(qg.QColor("#55ff55"), 2))
        p.drawLine(x0, y0, x0, y0 - 40)
        p.drawText(x0 - 4, y0 - 44, "Y")
        if self.rect().contains(o.toPoint()):
            p.setPen(qg.QPen(qg.QColor(255, 255, 255, 60), 1))
            p.drawLine(o + qc.QPointF(-6, 0), o + qc.QPointF(6, 0))
            p.drawLine(o + qc.QPointF(0, -6), o + qc.QPointF(0, 6))

    def resizeEvent(self, ev):
        self.dirty = True
        super().resizeEvent(ev)

    # ---- input
    def wheelEvent(self, ev):
        d = ev.angleDelta().y()
        if d == 0:
            return
        self.zoom_at(1.2 if d > 0 else 1 / 1.2, ev.position())

    def mousePressEvent(self, ev):
        self.setFocus()
        if ev.button() == qc.Qt.MiddleButton:
            self.pan_last = ev.position()
            return
        self.app.canvas_press(ev, self)

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == qc.Qt.MiddleButton:
            self.zoom_extents()
            return
        if ev.button() == qc.Qt.LeftButton:
            self.app.canvas_double_click(ev, self)

    def mouseMoveEvent(self, ev):
        self.mouse = ev.position()
        self.mouse_in = True
        if self.pan_last is not None:
            d = ev.position() - self.pan_last
            self.pan_last = ev.position()
            self.cx -= d.x() / self.s
            self.cy += d.y() / self.s
            self.dirty = True
        self.app.canvas_move(ev, self)
        self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() == qc.Qt.MiddleButton:
            self.pan_last = None
            return
        self.app.canvas_release(ev, self)

    def leaveEvent(self, ev):
        self.mouse_in = False
        self.update()

    def keyPressEvent(self, ev):
        if not self.app.canvas_key(ev):
            super().keyPressEvent(ev)

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        for u in ev.mimeData().urls():
            f = u.toLocalFile()
            if f.lower().endswith((".dwg", ".dxf")):
                self.app.open_file(f)
                break


# ------------------------------------------------------------------ commands
class Cmd:
    name = ""
    needs_selection = False
    numeric = False  # yazılan tek sayı komuta mı gider (yarıçap, açı...)
    keep_on_undo = False  # Ctrl+Z komutu iptal etmesin (BUDA gibi)

    def __init__(self, app: "MainWindow"):
        self.app = app
        self.pts: list[Vec2] = []

    def start(self):
        pass

    def prompt(self) -> str:
        return ""

    def base(self):
        return self.pts[-1] if self.pts else None

    def point(self, p: Vec2):
        pass

    def number(self, v: float) -> bool:
        return False

    def option(self, s: str) -> bool:
        return False

    def enter(self):
        self.app.end_command()

    def pick_mode(self) -> bool:
        return False

    def pick(self, handle, p):
        pass

    def pick_empty(self, p: Vec2):
        """Seçim modunda boş yere tıklanınca."""
        pass

    def preview(self, painter: qg.QPainter, cv: CADCanvas, cur: Vec2):
        pass

    def selection_ready(self):
        pass

    # helpers
    def line(self, painter, cv, a, b, color=None, dash=False):
        pen = qg.QPen(color or qg.QColor("#ffffff"), 1, qc.Qt.DashLine if dash else qc.Qt.SolidLine)
        painter.setPen(pen)
        painter.drawLine(cv.to_view(a), cv.to_view(b))

    def circle(self, painter, cv, c, r, color=None):
        painter.setPen(qg.QPen(color or qg.QColor("#ffffff"), 1))
        painter.setBrush(qc.Qt.NoBrush)
        painter.drawEllipse(cv.to_view(c), r * cv.s, r * cv.s)

    def label(self, painter, cv, at, text):
        v = cv.to_view(at)
        f = painter.font()
        f.setPointSize(9)
        painter.setFont(f)
        fm = painter.fontMetrics()
        r = fm.boundingRect(text).adjusted(-4, -2, 4, 2)
        r.moveTo(int(v.x()) + 14, int(v.y()) + 14)
        painter.setPen(qc.Qt.NoPen)
        painter.setBrush(qg.QColor(30, 30, 30, 220))
        painter.drawRect(r)
        painter.setPen(qg.QColor("#ffd24d"))
        painter.drawText(r, qc.Qt.AlignCenter, text)


class LineCmd(Cmd):
    name = "ÇİZGİ"

    def prompt(self):
        if not self.pts:
            return "İlk noktayı belirtin:"
        return "Sonraki nokta [Kapat(K)/Geri al(G)] (bitirmek için Enter):"

    def point(self, p):
        if self.pts:
            self.app.add_entity(self.app.msp.add_line(self.pts[-1], p, dxfattribs=self.app.attribs()))
        self.pts.append(p)

    def option(self, s):
        if s in ("K", "C") and len(self.pts) >= 3:
            self.point(self.pts[0])
            self.enter()
            return True
        if s in ("G", "U") and self.pts:
            self.app.undo()
            self.pts.pop()
            return True
        return False

    def enter(self):
        self.app.close_group()
        self.app.end_command()

    def preview(self, painter, cv, cur):
        if self.pts:
            self.line(painter, cv, self.pts[-1], cur)
            d = cur - self.pts[-1]
            self.label(painter, cv, cur, f"{fmt(d.magnitude, 2)} < {fmt(d.angle_deg % 360, 1)}°")


class PolyCmd(Cmd):
    name = "ÇOKLUÇİZGİ"

    def prompt(self):
        if not self.pts:
            return "Başlangıç noktası:"
        return "Sonraki nokta [Kapat(K)/Geri al(G)] (bitirmek için Enter):"

    def point(self, p):
        self.pts.append(p)

    def option(self, s):
        if s in ("K", "C") and len(self.pts) >= 2:
            self.finish(True)
            return True
        if s in ("G", "U") and self.pts:
            self.pts.pop()
            return True
        return False

    def finish(self, closed=False):
        if len(self.pts) >= 2:
            self.app.add_entity(self.app.msp.add_lwpolyline([(p.x, p.y) for p in self.pts], close=closed, dxfattribs=self.app.attribs()))
        self.app.end_command()

    def enter(self):
        self.finish(False)

    def preview(self, painter, cv, cur):
        for a, b in zip(self.pts, self.pts[1:]):
            self.line(painter, cv, a, b)
        if self.pts:
            self.line(painter, cv, self.pts[-1], cur)
            d = cur - self.pts[-1]
            self.label(painter, cv, cur, f"{fmt(d.magnitude, 2)} < {fmt(d.angle_deg % 360, 1)}°")


class RectCmd(Cmd):
    name = "DİKDÖRTGEN"

    def prompt(self):
        return "İlk köşe:" if not self.pts else "Karşı köşe (veya @genişlik,yükseklik):"

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) == 2:
            a, b = self.pts
            if abs(a.x - b.x) > 1e-12 and abs(a.y - b.y) > 1e-12:
                pts = [(a.x, a.y), (b.x, a.y), (b.x, b.y), (a.x, b.y)]
                self.app.add_entity(self.app.msp.add_lwpolyline(pts, close=True, dxfattribs=self.app.attribs()))
            self.app.end_command()

    def preview(self, painter, cv, cur):
        if self.pts:
            a = self.pts[0]
            pts = [a, Vec2(cur.x, a.y), cur, Vec2(a.x, cur.y), a]
            for i in range(4):
                self.line(painter, cv, pts[i], pts[i + 1])
            self.label(painter, cv, cur, f"{fmt(abs(cur.x - a.x), 2)} x {fmt(abs(cur.y - a.y), 2)}")


class CircleCmd(Cmd):
    name = "DAİRE"
    numeric = True

    def __init__(self, app):
        super().__init__(app)
        self.dia = False

    def prompt(self):
        if not self.pts:
            return "Merkez noktası:"
        return "Çap için Ç, yarıçap/çap değeri girin veya nokta seçin:" if not self.dia else "Çap değeri:"

    def point(self, p):
        if not self.pts:
            self.pts.append(p)
        else:
            r = self.pts[0].distance(p)
            self.make(r / 2 if self.dia else r)

    def number(self, v):
        if not self.pts or v <= 0:
            return False
        self.make(v / 2 if self.dia else v)
        return True

    def option(self, s):
        if s in ("Ç", "D") and self.pts:
            self.dia = True
            return True
        return False

    def make(self, r):
        if r > 0:
            self.app.add_entity(self.app.msp.add_circle(self.pts[0], r, dxfattribs=self.app.attribs()))
        self.app.end_command()

    def preview(self, painter, cv, cur):
        if self.pts:
            r = self.pts[0].distance(cur)
            if self.dia:
                r /= 2
            self.circle(painter, cv, self.pts[0], r)
            self.line(painter, cv, self.pts[0], cur, dash=True)
            self.label(painter, cv, cur, ("Ø" if self.dia else "R") + fmt(r * (2 if self.dia else 1), 2))


class ArcCmd(Cmd):
    name = "YAY"

    def prompt(self):
        return ["Yay başlangıç noktası:", "Yay üzerindeki ikinci nokta:", "Yay bitiş noktası:"][len(self.pts)]

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) == 3:
            arc = self.calc(*self.pts)
            if arc:
                c, r, sa, ea = arc
                self.app.add_entity(self.app.msp.add_arc(c, r, sa, ea, dxfattribs=self.app.attribs()))
            self.app.end_command()

    @staticmethod
    def calc(p1, p2, p3):
        res = circle_3p(p1, p2, p3)
        if not res:
            return None
        c, r = res
        cross = (p2 - p1).x * (p3 - p1).y - (p2 - p1).y * (p3 - p1).x
        a1, a3 = (p1 - c).angle_deg, (p3 - c).angle_deg
        if cross > 0:
            return c, r, a1, a3
        return c, r, a3, a1

    def preview(self, painter, cv, cur):
        if len(self.pts) == 1:
            self.line(painter, cv, self.pts[0], cur, dash=True)
        elif len(self.pts) == 2:
            arc = self.calc(self.pts[0], self.pts[1], cur)
            if arc:
                c, r, sa, ea = arc
                span = (ea - sa) % 360
                n = 64
                pts = [cv.to_view(c + Vec2.from_deg_angle(sa + span * i / n, r)) for i in range(n + 1)]
                painter.setPen(qg.QPen(qg.QColor("#ffffff"), 1))
                painter.drawPolyline(qg.QPolygonF(pts))
                self.label(painter, cv, cur, f"R{fmt(r, 2)}")


class TextCmd(Cmd):
    name = "METİN"

    def prompt(self):
        return "Metin başlangıç noktası:"

    def point(self, p):
        dlg = TextDialog(self.app, height=self.app.settings.value("text_h", 2.5, float))
        if dlg.exec() == qw.QDialog.Accepted and dlg.text().strip():
            h, rot = dlg.height(), dlg.rotation()
            self.app.settings.setValue("text_h", h)
            attrs = self.app.attribs()
            style = self.app.doc.header.get("$TEXTSTYLE", "Standard")
            if style in self.app.doc.styles:
                attrs["style"] = style
            lines = dlg.text().split("\n")
            if len(lines) == 1:
                t = self.app.msp.add_text(lines[0], height=h, rotation=rot, dxfattribs=attrs)
                t.set_placement(p)
            else:
                attrs.update(char_height=h, rotation=rot, insert=p)
                t = self.app.msp.add_mtext("\\P".join(lines), dxfattribs=attrs)
            self.app.add_entity(t)
        self.app.end_command()


class TextDialog(qw.QDialog):
    def __init__(self, parent, text="", height=2.5, rotation=0.0, show_hr=True):
        super().__init__(parent)
        self.setWindowTitle("Metin")
        lay = qw.QFormLayout(self)
        self.ed = qw.QPlainTextEdit(text)
        self.ed.setMinimumSize(320, 90)
        lay.addRow("Metin:", self.ed)
        self.h = qw.QDoubleSpinBox(decimals=3, maximum=1e6, minimum=0.001, value=height)
        self.r = qw.QDoubleSpinBox(decimals=2, minimum=-360, maximum=360, value=rotation)
        if show_hr:
            lay.addRow("Yükseklik:", self.h)
            lay.addRow("Döndürme (°):", self.r)
        bb = qw.QDialogButtonBox(qw.QDialogButtonBox.Ok | qw.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)
        self.ed.setFocus()

    def text(self):
        return self.ed.toPlainText()

    def height(self):
        return self.h.value()

    def rotation(self):
        return self.r.value()


class DimEditDialog(qw.QDialog):
    """Ölçüye çift tık: değer (sürücü) + yazı."""

    def __init__(self, parent, value, text, dec, drive):
        super().__init__(parent)
        self.setWindowTitle("Ölçüyü Değiştir")
        lay = qw.QFormLayout(self)
        self.val = qw.QDoubleSpinBox(decimals=dec, minimum=0.0, maximum=1e9, value=value)
        self.val.setMinimumWidth(160)
        lay.addRow("Ölçü değeri:", self.val)
        self.chk = qw.QCheckBox("Geometriyi bu değere taşı / uzat (sürücü ölçü)")
        self.chk.setChecked(drive)
        self.chk.toggled.connect(self.val.setEnabled)
        self.val.setEnabled(drive)
        lay.addRow(self.chk)
        self.txt = qw.QLineEdit(text)
        lay.addRow("Yazı:", self.txt)
        hint = qw.QLabel("<> = ölçülen değer  (örn: %%c<>  veya  <> H7)")
        hint.setStyleSheet("color:#aaa")
        lay.addRow(hint)
        bb = qw.QDialogButtonBox(qw.QDialogButtonBox.Ok | qw.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)
        self.val.setFocus()
        self.val.selectAll()

    def value(self):
        return self.val.value()

    def drive(self):
        return self.chk.isChecked()

    def text(self):
        return self.txt.text().strip()


class DimLinCmd(Cmd):
    name = "DOĞRUSAL ÖLÇÜ"
    aligned = False

    def prompt(self):
        return ["Birinci uzatma çizgisi başlangıcı:", "İkinci uzatma çizgisi başlangıcı:", "Ölçü çizgisi konumu:"][len(self.pts)]

    def base(self):
        return self.pts[-1] if len(self.pts) == 1 else None

    def geom(self, loc):
        p1, p2 = self.pts
        if self.aligned:
            d = p2 - p1
            if d.magnitude < 1e-12:
                return None
            n = Vec2(-d.y, d.x).normalize()
            dist = (loc - p1).dot(n)
            return ("al", dist, d.angle_deg)
        xmin, xmax = sorted((p1.x, p2.x))
        ymin, ymax = sorted((p1.y, p2.y))
        if xmin <= loc.x <= xmax and not (ymin <= loc.y <= ymax):
            ang = 0
        elif ymin <= loc.y <= ymax and not (xmin <= loc.x <= xmax):
            ang = 90
        else:
            dx = min(abs(loc.x - xmin), abs(loc.x - xmax))
            dy = min(abs(loc.y - ymin), abs(loc.y - ymax))
            ang = 0 if dy >= dx else 90
        return ("lin", ang)

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) == 3:
            loc = self.pts.pop()
            g = self.geom(loc)
            p1, p2 = self.pts
            if g and p1.distance(p2) > 1e-12:
                kw = self.app.dim_kwargs()
                if g[0] == "al":
                    d = self.app.msp.add_aligned_dim(p1=p1, p2=p2, distance=g[1], **kw)
                else:
                    d = self.app.msp.add_linear_dim(base=loc, p1=p1, p2=p2, angle=g[1], **kw)
                d.render()
                self.app.add_entity(d.dimension)
            self.app.end_command()

    def preview(self, painter, cv, cur):
        if len(self.pts) == 1:
            self.line(painter, cv, self.pts[0], cur, dash=True)
            self.label(painter, cv, cur, fmt(self.pts[0].distance(cur), self.app.dim_dec()))
        elif len(self.pts) == 2:
            p1, p2 = self.pts
            g = self.geom(cur)
            if not g:
                return
            col = qg.QColor("#ffd24d")
            if g[0] == "al":
                d = (p2 - p1).normalize()
                n = Vec2(-d.y, d.x)
                a, b = p1 + n * g[1], p2 + n * g[1]
                val = p1.distance(p2)
            elif g[1] == 0:
                a, b = Vec2(p1.x, cur.y), Vec2(p2.x, cur.y)
                val = abs(p2.x - p1.x)
            else:
                a, b = Vec2(cur.x, p1.y), Vec2(cur.x, p2.y)
                val = abs(p2.y - p1.y)
            self.line(painter, cv, p1, a, col)
            self.line(painter, cv, p2, b, col)
            self.line(painter, cv, a, b, col)
            self.label(painter, cv, cur, fmt(val, self.app.dim_dec()))


class DimAlignCmd(DimLinCmd):
    name = "HİZALI ÖLÇÜ"
    aligned = True


class DimRadCmd(Cmd):
    name = "YARIÇAP ÖLÇÜSÜ"
    dia = False

    def __init__(self, app):
        super().__init__(app)
        self.circ = None

    def prompt(self):
        return "Yay veya daire seçin:" if self.circ is None else "Ölçü konumu:"

    def pick_mode(self):
        return self.circ is None

    def base(self):
        return None

    def pick(self, handle, p):
        e = self.app.doc.entitydb.get(handle)
        if e is not None and e.dxftype() in ("CIRCLE", "ARC"):
            self.circ = (Vec2(e.dxf.center), e.dxf.radius)
            return
        if e is not None and e.dxftype() == "LWPOLYLINE":
            for pr in entity_prims(e):
                if pr[0] == "C" and abs(p.distance(pr[1]) - pr[2]) < 6 / self.app.canvas.s:
                    self.circ = (pr[1], pr[2])
                    return
        self.app.msg("Daire veya yay seçilmedi.")

    def point(self, p):
        if self.circ is None:
            return
        c, r = self.circ
        v = p - c
        ang = v.angle_deg if v.magnitude > 1e-12 else 45
        kw = self.app.dim_kwargs()
        f = self.app.msp.add_diameter_dim if self.dia else self.app.msp.add_radius_dim
        d = f(c, radius=r, angle=ang, location=p, **kw)
        d.render()
        self.app.add_entity(d.dimension)
        self.app.end_command()

    def preview(self, painter, cv, cur):
        if self.circ:
            c, r = self.circ
            v = cur - c
            if v.magnitude < 1e-12:
                return
            col = qg.QColor("#ffd24d")
            self.line(painter, cv, (c - v.normalize(r)) if self.dia else c, cur, col)
            self.label(painter, cv, cur, ("Ø" if self.dia else "R") + fmt(r * (2 if self.dia else 1), self.app.dim_dec()))


class DimDiaCmd(DimRadCmd):
    name = "ÇAP ÖLÇÜSÜ"
    dia = True


class DimAngCmd(Cmd):
    name = "AÇI ÖLÇÜSÜ"

    def __init__(self, app):
        super().__init__(app)
        self.lines = []

    def prompt(self):
        return ["Birinci çizgiyi seçin:", "İkinci çizgiyi seçin:", "Ölçü yayı konumu:"][len(self.lines)]

    def pick_mode(self):
        return len(self.lines) < 2

    def base(self):
        return None

    def pick(self, handle, p):
        e = self.app.doc.entitydb.get(handle)
        if e is None:
            return
        best = None
        for pr in entity_prims(e):
            if pr[0] == "L":
                q = nearest_on_prim(pr, p)
                d = q.distance(p)
                if best is None or d < best[0]:
                    best = (d, (pr[1], pr[2]))
        if best:
            self.lines.append(best[1])
        else:
            self.app.msg("Çizgi seçilmedi.")

    def _intersection(self):
        (a, b), (c, d) = self.lines
        r, s = b - a, d - c
        den = r.x * s.y - r.y * s.x
        if abs(den) < 1e-12:
            return None
        t = ((c - a).x * s.y - (c - a).y * s.x) / den
        return a + r * t

    def _orient(self, loc):
        """Konuma göre doğru açı bölgesini seçmek için çizgileri yönlendirir."""
        o = self._intersection()
        if o is None:
            return None
        u1, u2 = [(b - a).normalize() for a, b in self.lines]
        la = (loc - o).angle_deg
        best = None
        for s1 in (1, -1):
            for s2 in (1, -1):
                a1, a2 = (u1 * s1).angle_deg, (u2 * s2).angle_deg
                for x, y in ((a1, a2), (a2, a1)):
                    span = (y - x) % 360
                    if span <= 180 + 1e-9 and angle_in_arc(la, x, y):
                        best = (Vec2.from_deg_angle(x), Vec2.from_deg_angle(y), x, span)
        if best is None:
            return None
        return o, best

    def point(self, p):
        if len(self.lines) < 2:
            return
        r = self._orient(p)
        if r:
            o, (v1, v2, _, _) = r
            kw = self.app.dim_kwargs()
            d = self.app.msp.add_angular_dim_2l(base=p, line1=(o, o + v1), line2=(o, o + v2), **kw)
            d.render()
            self.app.add_entity(d.dimension)
        else:
            self.app.msg("Çizgiler paralel.")
        self.app.end_command()

    def preview(self, painter, cv, cur):
        if len(self.lines) == 2:
            r = self._orient(cur)
            if r:
                o, (_, _, sa, span) = r
                rad = o.distance(cur)
                pts = [cv.to_view(o + Vec2.from_deg_angle(sa + span * i / 48, rad)) for i in range(49)]
                painter.setPen(qg.QPen(qg.QColor("#ffd24d"), 1))
                painter.drawPolyline(qg.QPolygonF(pts))
                self.label(painter, cv, cur, fmt(span, 2) + "°")


class SelCmd(Cmd):
    """Seçim gerektiren komutlar için temel."""
    needs_selection = True

    def __init__(self, app):
        super().__init__(app)
        self.ents = []
        self.ppath = None

    def selection_ready(self):
        self.ents = [e for e in (self.app.doc.entitydb.get(h) for h in self.app.selection) if e is not None]
        self.ppath = self.app.selection_path()


class EraseCmd(SelCmd):
    name = "SİL"

    def selection_ready(self):
        super().selection_ready()
        self.app.delete_entities(self.ents)
        self.app.end_command()


class TransformCmd(SelCmd):
    copy_mode = False

    def prompt(self):
        return "Temel nokta:" if not self.pts else "İkinci nokta (veya mesafe):"

    def matrix(self, cur) -> Matrix44 | None:
        return Matrix44.translate(cur.x - self.pts[0].x, cur.y - self.pts[0].y, 0)

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) >= 2:
            m = self.matrix(p)
            if m is not None:
                self.app.transform_entities(self.ents, m, copy=self.copy_mode)
            if self.copy_mode:
                self.pts = self.pts[:1]
                self.app.update_prompt()
                return
            self.app.end_command()

    def enter(self):
        self.app.close_group()
        self.app.end_command()

    def preview(self, painter, cv, cur):
        if self.pts and self.ppath is not None:
            m = self.matrix(cur)
            if m is None:
                return
            self.line(painter, cv, self.pts[0], cur, dash=True)
            self.draw_path(painter, cv, m)

    def draw_path(self, painter, cv, m: Matrix44):
        a = m.get_row(0)
        b = m.get_row(1)
        d = m.get_row(3)
        qt = qg.QTransform(a[0], a[1], b[0], b[1], d[0], d[1])
        painter.save()
        painter.setTransform(qt * cv.transform())
        pen = qg.QPen(HL_COLOR, 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(qc.Qt.NoBrush)
        painter.drawPath(self.ppath)
        painter.restore()


class MoveCmd(TransformCmd):
    name = "TAŞI"


class CopyCmd(TransformCmd):
    name = "KOPYALA"
    copy_mode = True

    def prompt(self):
        return "Temel nokta:" if not self.pts else "İkinci nokta (bitirmek için Enter):"


class RotateCmd(TransformCmd):
    name = "DÖNDÜR"
    numeric = True

    def prompt(self):
        return "Temel nokta:" if not self.pts else "Döndürme açısı (° veya nokta):"

    def matrix(self, cur):
        ang = (cur - self.pts[0]).angle
        return self._m(ang)

    def _m(self, ang):
        c = self.pts[0]
        return Matrix44.translate(-c.x, -c.y, 0) @ Matrix44.z_rotate(ang) @ Matrix44.translate(c.x, c.y, 0)

    def number(self, v):
        if not self.pts:
            return False
        self.app.transform_entities(self.ents, self._m(math.radians(v)))
        self.app.end_command()
        return True


class ScaleCmd(TransformCmd):
    name = "ÖLÇEKLE"
    numeric = True

    def prompt(self):
        return "Temel nokta:" if not self.pts else "Ölçek faktörü:"

    def _m(self, f):
        c = self.pts[0]
        return Matrix44.translate(-c.x, -c.y, 0) @ Matrix44.scale(f, f, f) @ Matrix44.translate(c.x, c.y, 0)

    def matrix(self, cur):
        f = self.pts[0].distance(cur)
        return self._m(f) if f > 1e-9 else None

    def number(self, v):
        if not self.pts or v <= 0:
            return False
        self.app.transform_entities(self.ents, self._m(v))
        self.app.end_command()
        return True

    def preview(self, painter, cv, cur):
        super().preview(painter, cv, cur)
        if self.pts:
            self.label(painter, cv, cur, "x" + fmt(self.pts[0].distance(cur), 3))


class MirrorCmd(TransformCmd):
    name = "AYNA"
    copy_mode = True

    def prompt(self):
        return "Ayna çizgisinin ilk noktası:" if not self.pts else "Ayna çizgisinin ikinci noktası:"

    def matrix(self, cur):
        a = self.pts[0]
        d = cur - a
        if d.magnitude < 1e-12:
            return None
        ang = d.angle
        return (Matrix44.translate(-a.x, -a.y, 0) @ Matrix44.z_rotate(-ang) @ Matrix44.scale(1, -1, 1)
                @ Matrix44.z_rotate(ang) @ Matrix44.translate(a.x, a.y, 0))

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) == 2:
            m = self.matrix(p)
            if m is not None:
                self.app.transform_entities(self.ents, m, copy=True)
                self.app.close_group()
            self.app.end_command()


class OffsetCmd(Cmd):
    name = "ÖTELE"
    numeric = True

    def __init__(self, app):
        super().__init__(app)
        self.dist = app.settings.value("offset_d", 10.0, float)
        self.ent = None

    def prompt(self):
        if self.ent is None:
            return f"Öteleme mesafesi <{fmt(self.dist)}> girin veya ötelenecek nesneyi seçin:"
        return "Ötelenecek tarafı gösterin:"

    def base(self):
        return None

    def number(self, v):
        if v > 0:
            self.dist = v
            self.app.settings.setValue("offset_d", v)
            return True
        return False

    def pick_mode(self):
        return self.ent is None

    def pick(self, handle, p):
        e = self.app.doc.entitydb.get(handle)
        if e is None or e.dxftype() not in ("LINE", "CIRCLE", "ARC", "LWPOLYLINE"):
            self.app.msg("Çizgi, daire, yay veya çoklu çizgi seçin.")
            return
        self.ent = e

    def make(self, side: Vec2):
        e = self.ent
        t = e.dxftype()
        d = self.dist
        attrs = {"layer": e.dxf.layer, "color": e.dxf.get("color", 256), "linetype": e.dxf.get("linetype", "BYLAYER")}
        new = None
        if t == "LINE":
            a, b = Vec2(e.dxf.start), Vec2(e.dxf.end)
            n = Vec2(-(b - a).y, (b - a).x).normalize()
            if (side - a).dot(n) < 0:
                n = -n
            new = self.app.msp.add_line(a + n * d, b + n * d, dxfattribs=attrs)
        elif t in ("CIRCLE", "ARC"):
            c = Vec2(e.dxf.center)
            r = e.dxf.radius + (d if side.distance(c) > e.dxf.radius else -d)
            if r <= 0:
                self.app.msg("Öteleme yapılamıyor (yarıçap negatif).")
                return None
            new = e.copy()
            new.dxf.radius = r
            self.app.msp.add_entity(new)
        elif t == "LWPOLYLINE":
            from ezdxf.math import offset_vertices_2d
            pts = list(e.get_points("xyb"))
            if any(abs(b) > 1e-9 for _, _, b in pts):
                self.app.msg("Yaylı çoklu çizgi ötelemesi desteklenmiyor.")
                return None
            vs = [Vec2(x, y) for x, y, _ in pts]
            best = None
            for sgn in (1, -1):
                cand = list(offset_vertices_2d(vs, offset=sgn * d, closed=e.closed))
                dist = min(side.distance(nearest_on_prim(("L", cand[i], cand[(i + 1) % len(cand)]), side))
                           for i in range(len(cand) - (0 if e.closed else 1)))
                if best is None or dist < best[0]:
                    best = (dist, cand)
            new = self.app.msp.add_lwpolyline([(v.x, v.y) for v in best[1]], close=e.closed, dxfattribs=attrs)
        return new

    def point(self, p):
        if self.ent is None:
            return
        new = self.make(p)
        if new is not None:
            self.app.add_entity(new)
        self.ent = None
        self.app.update_prompt()

    def enter(self):
        self.app.end_command()


class ExplodeCmd(SelCmd):
    name = "PATLAT"

    def selection_ready(self):
        super().selection_ready()
        n = 0
        for e in self.ents:
            if e.dxftype() in ("INSERT", "LWPOLYLINE", "POLYLINE", "DIMENSION", "MTEXT", "LEADER", "MLEADER"):
                try:
                    from ezdxf.entities import factory
                    parts = list(e.virtual_entities())
                    added = []
                    for v in parts:
                        factory.bind(v, self.app.doc)
                        self.app.msp.add_entity(v)
                        added.append(v)
                    if self.app.group is None:
                        self.app.group = []
                    self.app.delete_entities([e], group=True)
                    for v in added:
                        self.app.add_entity(v, group=True)
                    n += 1
                except Exception as ex:
                    self.app.msg(f"Patlatılamadı: {e.dxftype()} ({ex})")
        self.app.close_group()
        self.app.msg(f"{n} nesne patlatıldı.")
        self.app.end_command()


class DistCmd(Cmd):
    name = "MESAFE"

    def prompt(self):
        return "İlk nokta:" if not self.pts else "İkinci nokta:"

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) == 2:
            a, b = self.pts
            d = b - a
            self.app.msg(f"Mesafe = {fmt(d.magnitude, 4)},  Açı = {fmt(d.angle_deg % 360, 3)}°,  ΔX = {fmt(d.x, 4)},  ΔY = {fmt(d.y, 4)}")
            self.app.end_command()

    def preview(self, painter, cv, cur):
        if self.pts:
            self.line(painter, cv, self.pts[0], cur, qg.QColor("#ffd24d"))
            self.label(painter, cv, cur, fmt(self.pts[0].distance(cur), 3))


class TrimCmd(Cmd):
    """AutoCAD hızlı mod BUDA: tüm görünen nesneler kesici kenardır.
    Parçaya tıkla → iki kesişim arasındaki parça silinir. Boş yere tıkla → çit çiz."""
    name = "BUDA"
    keep_on_undo = True

    def __init__(self, app):
        super().__init__(app)
        self.fence = None
        self._cache = None

    def prompt(self):
        if self.fence is None:
            return "Budanacak parçaya tıklayın veya çit için boş yere tıklayın [Geri al(G)] (bitirmek için Enter):"
        return "Çitin ikinci noktası:"

    def pick_mode(self):
        return self.fence is None

    def base(self):
        return self.fence

    def pick(self, handle, p):
        self.app.trim_at(handle, p)
        self._cache = None

    def pick_empty(self, p):
        self.fence = p

    def point(self, p):
        if self.fence is not None:
            if self.fence.distance(p) > 1e-12:
                self.app.trim_fence(self.fence, p)
            self.fence = None
            self._cache = None

    def option(self, s):
        if s in ("G", "U"):
            self.app.undo()
            self._cache = None
            return True
        return False

    def enter(self):
        self.app.end_command()

    def preview(self, painter, cv, cur):
        red = qg.QColor("#ff5c5c")
        if self.fence is not None:
            self.line(painter, cv, self.fence, cur, red, dash=True)
            return
        if not cv.mouse_in:
            return
        h = self.app.pick_at(cv.mouse)
        if not h:
            return
        key = (h, len(self.app.undo_stack), len(self.app.redo_stack))
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, self.app.trim_prepare(h))
        prep = self._cache[1]
        if prep is None:
            return
        _, crv, cuts = prep
        pl = crv.plan(cur, cuts)
        if pl is None:
            return
        pts = crv.sample(*pl["remove"])
        pen = qg.QPen(red, 2.5, qc.Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(qc.Qt.NoBrush)
        painter.drawPolyline(qg.QPolygonF([cv.to_view(q) for q in pts]))


class SmartDimCmd(DimLinCmd):
    """SolidWorks 'Akıllı Ölçü' benzeri sürücü ölçü:
    1) sabit referans noktası  2) taşınacak nesnedeki nokta  3) ölçü konumu  4) değer
    Farklı nesnelerse 2. nesne (ve bağlı olduğu kontur) taşınır; aynı konturdaysa kontur uzatılır."""
    name = "AKILLI ÖLÇÜ"

    def prompt(self):
        return ["Sabit kalacak referans noktası:",
                "Taşınacak / uzatılacak nesne üzerindeki nokta:",
                f"Ölçü çizgisi konumu [{'Doğrusal(D)' if self.aligned else 'Hizalı(H)'}]:"][len(self.pts)]

    def option(self, s):
        if s in ("H", "A"):
            self.aligned = True
            return True
        if s in ("D", "L"):
            self.aligned = False
            return True
        return False

    def measure(self, loc):
        """(birim yön p1→p2, mevcut değer, geom) döndürür."""
        p1, p2 = self.pts
        g = self.geom(loc)
        if g is None:
            return None
        if g[0] == "al":
            d = p2 - p1
            return d.normalize(), d.magnitude, g
        ax = Vec2(1, 0) if g[1] == 0 else Vec2(0, 1)
        diff = (p2 - p1).dot(ax)
        return ax * (1 if diff >= 0 else -1), abs(diff), g

    def point(self, p):
        self.pts.append(p)
        if len(self.pts) < 3:
            return
        loc = self.pts.pop()
        p1, p2 = self.pts
        if p1.distance(p2) < 1e-12:
            self.app.msg("İki nokta aynı.")
            self.app.end_command()
            return
        m = self.measure(loc)
        if m is None:
            self.app.end_command()
            return
        u, cur, g = m
        dec = max(self.app.dim_dec(), 3)
        val, ok = qw.QInputDialog.getDouble(self.app, "Ölçüyü Değiştir", "Yeni ölçü değeri:", round(cur, dec), 0.0, 1e9, dec)
        self.app.group = []
        new_p2 = p2
        if ok and abs(val - cur) > 1e-9:
            r = self.app.drive_distance(p1, p2, u, cur, val)
            if r is None:
                self.app.close_group()
                self.app.end_command()
                return
            new_p2 = r
        kw = self.app.dim_kwargs()
        if g[0] == "al":
            d = self.app.msp.add_aligned_dim(p1=p1, p2=new_p2, distance=g[1], **kw)
        else:
            d = self.app.msp.add_linear_dim(base=loc, p1=p1, p2=new_p2, angle=g[1], **kw)
        d.render()
        self.app.tag_driving(d.dimension)
        self.app.add_entity(d.dimension)
        self.app.close_group()
        self.app.end_command()

    def preview(self, painter, cv, cur):
        super().preview(painter, cv, cur)
        if len(self.pts) == 1:
            painter.setPen(qg.QPen(qg.QColor("#00ff66"), 2))
            painter.setBrush(qc.Qt.NoBrush)
            painter.drawEllipse(cv.to_view(self.pts[0]), 5, 5)


COMMANDS = {
    "TR": TrimCmd, "TRIM": TrimCmd, "BUDA": TrimCmd,
    "SD": SmartDimCmd, "SMARTDIM": SmartDimCmd, "AÖ": SmartDimCmd, "DRIVE": SmartDimCmd,
    "L": LineCmd, "LINE": LineCmd, "ÇİZGİ": LineCmd, "CIZGI": LineCmd,
    "PL": PolyCmd, "PLINE": PolyCmd,
    "REC": RectCmd, "RECTANG": RectCmd,
    "C": CircleCmd, "CIRCLE": CircleCmd, "DAİRE": CircleCmd,
    "A": ArcCmd, "ARC": ArcCmd, "YAY": ArcCmd,
    "T": TextCmd, "DT": TextCmd, "MT": TextCmd, "TEXT": TextCmd, "MTEXT": TextCmd,
    "DLI": DimLinCmd, "DIMLINEAR": DimLinCmd,
    "DAL": DimAlignCmd, "DIMALIGNED": DimAlignCmd,
    "DRA": DimRadCmd, "DIMRADIUS": DimRadCmd,
    "DDI": DimDiaCmd, "DIMDIAMETER": DimDiaCmd,
    "DAN": DimAngCmd, "DIMANGULAR": DimAngCmd,
    "M": MoveCmd, "MOVE": MoveCmd, "TAŞI": MoveCmd,
    "CO": CopyCmd, "CP": CopyCmd, "COPY": CopyCmd,
    "RO": RotateCmd, "ROTATE": RotateCmd,
    "SC": ScaleCmd, "SCALE": ScaleCmd,
    "MI": MirrorCmd, "MIRROR": MirrorCmd,
    "E": EraseCmd, "ERASE": EraseCmd, "SİL": EraseCmd,
    "O": OffsetCmd, "OFFSET": OffsetCmd,
    "X": ExplodeCmd, "EXPLODE": ExplodeCmd,
    "DI": DistCmd, "DIST": DistCmd,
}


# ------------------------------------------------------------------ dialogs
class DimSettingsDialog(qw.QDialog):
    KEYS = [("dimtxt", "Yazı yüksekliği", 3), ("dimasz", "Ok boyutu", 3), ("dimexe", "Uzatma çizgisi taşması", 3),
            ("dimexo", "Uzatma çizgisi boşluğu", 3), ("dimgap", "Yazı boşluğu", 3), ("dimscale", "Genel ölçek", 4)]

    def __init__(self, app: "MainWindow"):
        super().__init__(app)
        self.app = app
        self.setWindowTitle("Ölçü Ayarları")
        lay = qw.QFormLayout(self)
        self.style = qw.QComboBox()
        names = [d.dxf.name for d in app.doc.dimstyles]
        self.style.addItems(names)
        cur = app.cur_dimstyle()
        if cur in names:
            self.style.setCurrentText(cur)
        self.style.currentTextChanged.connect(self.load)
        lay.addRow("Ölçü stili:", self.style)
        self.spins = {}
        for k, label, dec in self.KEYS:
            sp = qw.QDoubleSpinBox(decimals=dec, minimum=0, maximum=1e6)
            self.spins[k] = sp
            lay.addRow(label + ":", sp)
        self.dec = qw.QSpinBox(minimum=0, maximum=8)
        lay.addRow("Ondalık basamak:", self.dec)
        info = qw.QLabel("Değerler yeni ölçülere stil üzerine geçersiz kılma (override) olarak uygulanır.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#aaa")
        lay.addRow(info)
        bb = qw.QDialogButtonBox(qw.QDialogButtonBox.Ok | qw.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)
        self.load(self.style.currentText(), use_over=True)

    def style_vals(self, name):
        ds = self.app.doc.dimstyles.get(name)
        vals = {}
        for k, _, _ in self.KEYS:
            v = ds.dxf.get(k, None) if ds else None
            vals[k] = float(v) if v is not None else {"dimtxt": 2.5, "dimasz": 2.5, "dimexe": 1.25, "dimexo": 0.625, "dimgap": 0.625, "dimscale": 1.0}[k]
        vals["dimdec"] = int(ds.dxf.get("dimdec", 2)) if ds else 2
        return vals

    def load(self, name, use_over=False):
        vals = self.style_vals(name)
        if use_over:
            vals.update(self.app.dim_over)
        for k, sp in self.spins.items():
            sp.setValue(vals[k])
        self.dec.setValue(int(vals["dimdec"]))

    def result_values(self):
        name = self.style.currentText()
        base = self.style_vals(name)
        over = {}
        for k, sp in self.spins.items():
            if abs(sp.value() - base[k]) > 1e-9:
                over[k] = sp.value()
        if self.dec.value() != base["dimdec"]:
            over["dimdec"] = self.dec.value()
        return name, over


# ------------------------------------------------------------------ main window
class MainWindow(qw.QMainWindow):
    def __init__(self):
        super().__init__()
        ini = os.path.join(app_dir(), "KolayCAD.ini")
        try:
            with open(ini, "a"):
                pass
            self.settings = qc.QSettings(ini, qc.QSettings.IniFormat)
        except OSError:
            self.settings = qc.QSettings("KolayCAD", "KolayCAD")
        self.doc = None
        self.msp = None
        self.path = None
        self.src_format = "dxf"
        self.src_version = None
        self.modified = False
        self.index: dict[str, list] = defaultdict(list)
        self.selection: set[str] = set()
        self.hl_saved = {}
        self.cmd: Cmd | None = None
        self.last_cmd = None
        self.selecting_for = None
        self.undo_stack, self.redo_stack = [], []
        self.group = None
        self.snap_on = self.settings.value("snap_on", True, bool)
        self.ortho_on = self.settings.value("ortho_on", False, bool)
        self.snap_modes = set(self.settings.value("snap_modes", "end,mid,cen,int,quad,node,perp", str).split(","))
        self.snap = None
        self.cur_world = Vec2(0, 0)
        self.prim_cache = {}
        self.dim_over = {}
        self.render_cfg = Configuration(min_lineweight=0.25, lineweight_scaling=1.0)

        self.setWindowTitle(APP_NAME)
        self.resize(1400, 860)
        self.canvas = CADCanvas(self)
        self.setCentralWidget(self.canvas)
        self._build_actions()
        self._build_ribbon()
        self._build_docks()
        self._build_status()
        self.setAcceptDrops(True)
        self.new_file()
        self.restoreGeometry(self.settings.value("geom", qc.QByteArray()))
        self.msg(f"{APP_NAME} {APP_VERSION} hazır. Komut yazın (L, C, REC, DLI, M ...) veya şeritten araç seçin.")

    # ---------------------------------------------------------- UI build
    def _act(self, text, icon, slot, sc=None, tip=None, checkable=False):
        a = qg.QAction(make_icon(icon) if icon else qg.QIcon(), text, self)
        if sc:
            a.setShortcut(qg.QKeySequence(sc))
            a.setShortcutContext(qc.Qt.WindowShortcut)
        a.setToolTip(tip or text)
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        self.addAction(a)
        return a

    def _cmd_act(self, text, icon, key, tip):
        return self._act(text, icon, lambda: self.run_command(key), tip=f"{tip}  [{key}]")

    def _build_actions(self):
        A = {}
        A["new"] = self._act("Yeni", "new", self.ask_new, "Ctrl+N")
        A["open"] = self._act("Aç", "open", self.ask_open, "Ctrl+O")
        A["save"] = self._act("Kaydet", "save", self.save, "Ctrl+S")
        A["saveas"] = self._act("Farklı Kaydet", "saveas", self.save_as, "Ctrl+Shift+S")
        A["undo"] = self._act("Geri Al", "undo", self.undo, "Ctrl+Z")
        A["redo"] = self._act("Yinele", "redo", self.redo, "Ctrl+Y")
        A["zoomext"] = self._act("Tümünü Göster", "zoomext", lambda: self.canvas.zoom_extents(), tip="Tümünü göster (fare tekerine çift tık)")
        A["selall"] = self._act("Tümünü Seç", None, self.select_all, "Ctrl+A")
        A["dimset"] = self._act("Ölçü Ayarları", "dimset", self.dim_settings)
        A["oda"] = self._act("ODA Converter Konumu...", None, self.choose_oda)
        for k, (t, ic, key, tip) in {
            "line": ("Çizgi", "line", "L", "Çizgi"), "pline": ("Çoklu Çizgi", "pline", "PL", "Çoklu çizgi"),
            "rect": ("Dikdörtgen", "rect", "REC", "Dikdörtgen"), "circle": ("Daire", "circle", "C", "Daire (merkez, yarıçap)"),
            "arc": ("Yay", "arc", "A", "3 noktalı yay"), "text": ("Metin", "text", "T", "Metin"),
            "dimlin": ("Doğrusal", "dimlin", "DLI", "Yatay/dikey ölçü"), "dimali": ("Hizalı", "dimali", "DAL", "Hizalı ölçü"),
            "dimrad": ("Yarıçap", "dimrad", "DRA", "Yarıçap ölçüsü"), "dimdia": ("Çap", "dimdia", "DDI", "Çap ölçüsü"),
            "dimang": ("Açı", "dimang", "DAN", "Açı ölçüsü"),
            "move": ("Taşı", "move", "M", "Taşı"), "copy": ("Kopyala", "copy", "CO", "Kopyala"),
            "rotate": ("Döndür", "rotate", "RO", "Döndür"), "scale": ("Ölçekle", "scale", "SC", "Ölçekle"),
            "mirror": ("Ayna", "mirror", "MI", "Ayna"), "offset": ("Ötele", "offset", "O", "Ötele (offset)"),
            "erase": ("Sil", "erase", "E", "Sil (Delete)"), "explode": ("Patlat", "explode", "X", "Patlat"),
            "dist": ("Mesafe", "dist", "DI", "Mesafe ölç"),
            "trim": ("Buda", "trim", "TR", "Buda (trim) - parçaya tıkla, boşa tıklayıp çit çiz"),
            "smartdim": ("Akıllı Ölçü", "smartdim", "SD",
                         "Sürücü ölçü (SolidWorks gibi): referans nokta, taşınacak nokta, konum, değer"),
        }.items():
            A[k] = self._cmd_act(t, ic, key, tip)
        self.A = A
        del_sc = qg.QShortcut(qg.QKeySequence(qc.Qt.Key_Delete), self)
        del_sc.activated.connect(self.delete_selection)
        qg.QShortcut(qg.QKeySequence("F3"), self).activated.connect(lambda: self.snap_btn.toggle())
        qg.QShortcut(qg.QKeySequence("F8"), self).activated.connect(lambda: self.ortho_btn.toggle())

        mb = self.menuBar()
        m = mb.addMenu("&Dosya")
        for k in ("new", "open", "save", "saveas"):
            m.addAction(A[k])
        m.addSeparator()
        m.addAction(A["oda"])
        m.addSeparator()
        m.addAction("Çıkış", self.close)
        m = mb.addMenu("Dü&zen")
        for k in ("undo", "redo", "selall"):
            m.addAction(A[k])
        m = mb.addMenu("Çi&zim")
        for k in ("line", "pline", "rect", "circle", "arc", "text"):
            m.addAction(A[k])
        m = mb.addMenu("Değiş&tir")
        for k in ("move", "copy", "rotate", "scale", "mirror", "offset", "trim", "erase", "explode"):
            m.addAction(A[k])
        m = mb.addMenu("Ö&lçü")
        for k in ("smartdim", "dimlin", "dimali", "dimrad", "dimdia", "dimang"):
            m.addAction(A[k])
        m.addSeparator()
        m.addAction(A["dimset"])
        m.addAction(A["dist"])
        m = mb.addMenu("&Görünüm")
        m.addAction(A["zoomext"])
        self.view_menu = m
        m = mb.addMenu("&Yardım")
        m.addAction("Kısayollar", self.show_help)
        m.addAction("Hakkında", lambda: qw.QMessageBox.about(self, APP_NAME, f"<b>{APP_NAME} {APP_VERSION}</b><br>Portable DWG/DXF düzenleyici.<br>ezdxf + PySide6 + ODA File Converter"))

    def _build_ribbon(self):
        tb = qw.QToolBar("Hızlı Erişim")
        tb.setObjectName("quick")
        tb.setIconSize(qc.QSize(20, 20))
        tb.setMovable(False)
        for k in ("new", "open", "save", "saveas", "undo", "redo"):
            tb.addAction(self.A[k])
        self.addToolBar(qc.Qt.TopToolBarArea, tb)
        self.addToolBarBreak()

        tabs = qw.QTabWidget()
        tabs.setDocumentMode(True)
        groups = [
            ("Giriş", [("Çizim", ["line", "pline", "rect", "circle", "arc", "text"]),
                       ("Değiştir", ["move", "copy", "rotate", "mirror", "offset", "trim", "erase"]),
                       ("Ölçü", ["smartdim", "dimlin", "dimali", "dimrad", "dimdia"])]),
            ("Değiştir", [("Değiştir", ["move", "copy", "rotate", "scale", "mirror", "offset", "trim", "erase", "explode"])]),
            ("Ölçü", [("Ölçü", ["smartdim", "dimlin", "dimali", "dimrad", "dimdia", "dimang"]), ("Ayarlar", ["dimset", "dist"])]),
            ("Görünüm", [("Görünüm", ["zoomext"])]),
        ]
        for tname, gl in groups:
            w = qw.QWidget()
            h = qw.QHBoxLayout(w)
            h.setContentsMargins(4, 2, 4, 2)
            h.setSpacing(2)
            for gname, keys in gl:
                box = qw.QWidget()
                v = qw.QVBoxLayout(box)
                v.setContentsMargins(2, 0, 2, 0)
                v.setSpacing(0)
                row = qw.QHBoxLayout()
                row.setSpacing(1)
                for k in keys:
                    b = qw.QToolButton()
                    b.setDefaultAction(self.A[k])
                    b.setToolButtonStyle(qc.Qt.ToolButtonTextUnderIcon)
                    b.setIconSize(qc.QSize(30, 30))
                    b.setAutoRaise(True)
                    b.setMinimumWidth(58)
                    row.addWidget(b)
                v.addLayout(row)
                lbl = qw.QLabel(gname)
                lbl.setAlignment(qc.Qt.AlignCenter)
                lbl.setStyleSheet("color:#9aa; font-size:10px; border-top:1px solid #444;")
                v.addWidget(lbl)
                h.addWidget(box)
                sep = qw.QFrame()
                sep.setFrameShape(qw.QFrame.VLine)
                sep.setStyleSheet("color:#444")
                h.addWidget(sep)
            h.addStretch()
            tabs.addTab(w, tname)
        rb = qw.QToolBar("Şerit")
        rb.setObjectName("ribbon")
        rb.setMovable(False)
        rb.addWidget(tabs)
        self.addToolBar(qc.Qt.TopToolBarArea, rb)

    def _build_docks(self):
        # command line
        w = qw.QWidget()
        v = qw.QVBoxLayout(w)
        v.setContentsMargins(4, 2, 4, 4)
        v.setSpacing(2)
        self.history = qw.QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumBlockCount(500)
        self.history.setFixedHeight(64)
        self.history.setStyleSheet("font-family:Consolas,monospace; font-size:12px; background:#1b1f24;")
        v.addWidget(self.history)
        row = qw.QHBoxLayout()
        self.prompt_lbl = qw.QLabel("Komut:")
        self.prompt_lbl.setStyleSheet("font-family:Consolas,monospace; color:#7fc8ff;")
        self.cmdline = qw.QLineEdit()
        self.cmdline.setStyleSheet("font-family:Consolas,monospace; font-size:13px;")
        self.cmdline.setPlaceholderText("Komut veya değer yazın: L, C, REC, DLI, M ...  |  nokta: 100,50  @20,0  @50<45")
        self.cmdline.installEventFilter(self)
        row.addWidget(self.prompt_lbl)
        row.addWidget(self.cmdline, 1)
        v.addLayout(row)
        d = qw.QDockWidget("Komut Satırı")
        d.setObjectName("cmd")
        d.setWidget(w)
        d.setFeatures(qw.QDockWidget.DockWidgetMovable)
        self.addDockWidget(qc.Qt.BottomDockWidgetArea, d)

        # layers
        lw = qw.QWidget()
        lv = qw.QVBoxLayout(lw)
        lv.setContentsMargins(2, 2, 2, 2)
        self.layer_tree = qw.QTreeWidget()
        self.layer_tree.setHeaderLabels(["Ad", "Açık", "Renk"])
        self.layer_tree.setRootIsDecorated(False)
        self.layer_tree.setColumnWidth(0, 150)
        self.layer_tree.setColumnWidth(1, 40)
        self.layer_tree.itemDoubleClicked.connect(self.layer_dbl)
        self.layer_tree.itemChanged.connect(self.layer_changed)
        lv.addWidget(self.layer_tree)
        hb = qw.QHBoxLayout()
        b1 = qw.QPushButton("Yeni")
        b1.clicked.connect(self.new_layer)
        b2 = qw.QPushButton("Geçerli Yap")
        b2.clicked.connect(lambda: self.layer_dbl(self.layer_tree.currentItem(), 0))
        hb.addWidget(b1)
        hb.addWidget(b2)
        lv.addLayout(hb)
        hint = qw.QLabel("Çift tık: geçerli katman · Renk sütununa çift tık: renk")
        hint.setStyleSheet("color:#888; font-size:10px")
        hint.setWordWrap(True)
        lv.addWidget(hint)
        d1 = qw.QDockWidget("Katmanlar")
        d1.setObjectName("layers")
        d1.setWidget(lw)
        self.addDockWidget(qc.Qt.RightDockWidgetArea, d1)

        # properties
        pw = qw.QWidget()
        pf = qw.QFormLayout(pw)
        self.prop_info = qw.QLabel("Seçim yok")
        self.prop_info.setWordWrap(True)
        self.prop_info.setTextInteractionFlags(qc.Qt.TextSelectableByMouse)
        pf.addRow(self.prop_info)
        self.prop_layer = qw.QComboBox()
        self.prop_layer.activated.connect(lambda _: self.apply_prop("layer", self.prop_layer.currentText()))
        pf.addRow("Katman:", self.prop_layer)
        self.prop_color = qw.QComboBox()
        for aci, nm in ACI_NAMES:
            pm = qg.QPixmap(14, 14)
            pm.fill(aci_qcolor(aci) if aci not in (0, 256) else qg.QColor("#777"))
            self.prop_color.addItem(qg.QIcon(pm), nm, aci)
        self.prop_color.addItem("Diğer...", -1)
        self.prop_color.activated.connect(self.color_chosen)
        pf.addRow("Renk:", self.prop_color)
        self.prop_edit = qw.QPushButton("Metni / Ölçü Yazısını Düzenle")
        self.prop_edit.clicked.connect(self.edit_selected_text)
        pf.addRow(self.prop_edit)
        d2 = qw.QDockWidget("Özellikler")
        d2.setObjectName("props")
        d2.setWidget(pw)
        self.addDockWidget(qc.Qt.RightDockWidgetArea, d2)
        self.splitDockWidget(d2, d1, qc.Qt.Vertical)
        self.view_menu.addSeparator()
        for dk in (d, d1, d2):
            self.view_menu.addAction(dk.toggleViewAction())

    def _build_status(self):
        sb = self.statusBar()
        self.coord_lbl = qw.QLabel("0.0000, 0.0000")
        self.coord_lbl.setMinimumWidth(220)
        self.coord_lbl.setStyleSheet("font-family:Consolas,monospace")
        sb.addWidget(self.coord_lbl)
        self.layer_lbl = qw.QLabel()
        sb.addWidget(self.layer_lbl)
        self.file_lbl = qw.QLabel()
        sb.addPermanentWidget(self.file_lbl)

        def tbtn(text, state, cb, tip):
            b = qw.QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(state)
            b.setToolTip(tip)
            b.toggled.connect(cb)
            sb.addPermanentWidget(b)
            return b

        self.snap_btn = tbtn("YAKALAMA", self.snap_on, self.set_snap, "Nesne yakalama aç/kapa (F3)")
        snap_menu = qw.QMenu(self)
        for key, name in [("end", "Uç nokta"), ("mid", "Orta nokta"), ("cen", "Merkez"), ("int", "Kesişim"),
                          ("quad", "Çeyrek"), ("node", "Nokta/Ekleme"), ("perp", "Dik"), ("near", "En yakın")]:
            a = snap_menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(key in self.snap_modes)
            a.toggled.connect(lambda on, k=key: self.set_snap_mode(k, on))
        self.snap_btn.setMenu(snap_menu)
        self.snap_btn.setPopupMode(qw.QToolButton.MenuButtonPopup)
        self.ortho_btn = tbtn("ORTHO", self.ortho_on, self.set_ortho, "Dik mod (F8)")

    def set_snap(self, on):
        self.snap_on = on
        self.settings.setValue("snap_on", on)
        self.msg("<Nesne yakalama " + ("açık>" if on else "kapalı>"))

    def set_snap_mode(self, k, on):
        (self.snap_modes.add if on else self.snap_modes.discard)(k)
        self.settings.setValue("snap_modes", ",".join(sorted(self.snap_modes)))

    def set_ortho(self, on):
        self.ortho_on = on
        self.settings.setValue("ortho_on", on)
        self.msg("<Ortho " + ("açık>" if on else "kapalı>"))

    # ---------------------------------------------------------- messages
    def msg(self, text):
        self.history.appendPlainText(text)
        self.history.verticalScrollBar().setValue(self.history.verticalScrollBar().maximum())

    def update_prompt(self):
        if self.selecting_for is not None:
            n = len(self.selection)
            self.prompt_lbl.setText(f"{self.selecting_for.name} - Nesneleri seçin ({n} seçili), bitirince Enter:")
        elif self.cmd:
            self.prompt_lbl.setText(f"{self.cmd.name} - {self.cmd.prompt()}")
        else:
            self.prompt_lbl.setText("Komut:")
        self.canvas.update()

    # ---------------------------------------------------------- document
    def set_doc(self, doc, path=None, fmt_="dxf", version=None):
        self.doc = doc
        self.msp = doc.modelspace()
        self.path = path
        self.src_format = fmt_
        self.src_version = version
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.selection.clear()
        self.hl_saved.clear()
        self.prim_cache.clear()
        self.cmd = None
        self.selecting_for = None
        self.dim_over = {}
        self.modified = False
        self.full_render()
        self.canvas.zoom_extents()
        self.refresh_layers()
        self.update_props()
        self.update_title()
        self.update_prompt()

    def new_file(self):
        doc = ezdxf.new("R2018", setup=["linetypes"], units=4)
        doc.header["$INSUNITS"] = 4
        doc.header["$MEASUREMENT"] = 1
        if "ISO-25" not in doc.dimstyles:
            doc.dimstyles.new("ISO-25", dxfattribs={
                "dimtxt": 2.5, "dimasz": 2.5, "dimexe": 1.25, "dimexo": 0.625, "dimgap": 0.625,
                "dimdli": 3.75, "dimcen": 2.5, "dimtad": 1, "dimtih": 0, "dimtoh": 0, "dimjust": 0,
                "dimdec": 2, "dimadec": 0, "dimzin": 8, "dimazin": 0, "dimdsep": 44, "dimlfac": 1.0,
                "dimtmove": 0, "dimtofl": 1, "dimaunit": 0, "dimlunit": 2, "dimblk": ""})
        doc.header["$DIMSTYLE"] = "ISO-25"
        self.set_doc(doc)

    def ask_save_changes(self) -> bool:
        if not self.modified:
            return True
        r = qw.QMessageBox.question(self, APP_NAME, "Değişiklikler kaydedilsin mi?",
                                    qw.QMessageBox.Save | qw.QMessageBox.Discard | qw.QMessageBox.Cancel)
        if r == qw.QMessageBox.Save:
            return self.save()
        return r == qw.QMessageBox.Discard

    def ask_new(self):
        if self.ask_save_changes():
            self.new_file()

    def ask_open(self):
        if not self.ask_save_changes():
            return
        d = self.settings.value("last_dir", "", str)
        f, _ = qw.QFileDialog.getOpenFileName(self, "Çizim Aç", d, "Çizimler (*.dwg *.dxf);;DWG (*.dwg);;DXF (*.dxf)")
        if f:
            self.open_file(f, ask=False)

    def ensure_oda(self) -> bool:
        p = ODA.find(self.settings)
        if p:
            ODA.configure(p)
            return True
        box = qw.QMessageBox(self)
        box.setWindowTitle("ODA File Converter gerekli")
        box.setIcon(qw.QMessageBox.Warning)
        box.setTextFormat(qc.Qt.RichText)
        box.setText(
            "DWG dosyalarını açıp kaydetmek için ücretsiz <b>ODA File Converter</b> gerekir.<br><br>"
            "1) <a href='https://www.opendesign.com/guestfiles/oda_file_converter'>opendesign.com/guestfiles/oda_file_converter</a> "
            "adresinden indirip kurun<br>"
            "2) Portable kullanım için kurulum klasörünü (ör. <i>C:\\Program Files\\ODA\\ODAFileConverter 25.x</i>) "
            "KolayCAD.exe'nin yanına <b>ODAFileConverter</b> adıyla kopyalayın.<br><br>"
            "ODAFileConverter.exe'nin yerini şimdi göstermek ister misiniz?")
        box.setStandardButtons(qw.QMessageBox.Yes | qw.QMessageBox.Cancel)
        if box.exec() == qw.QMessageBox.Yes:
            return self.choose_oda()
        return False

    def choose_oda(self) -> bool:
        f, _ = qw.QFileDialog.getOpenFileName(self, "ODAFileConverter.exe seçin", "", "ODAFileConverter (ODAFileConverter*)")
        if f:
            self.settings.setValue("oda_path", f)
            ODA.configure(f)
            self.msg(f"ODA File Converter: {f}")
            return True
        return False

    def open_file(self, f, ask=True):
        if ask and not self.ask_save_changes():
            return
        self.settings.setValue("last_dir", os.path.dirname(f))
        qw.QApplication.setOverrideCursor(qc.Qt.WaitCursor)
        try:
            ext = os.path.splitext(f)[1].lower()
            if ext == ".dwg":
                qw.QApplication.restoreOverrideCursor()
                if not self.ensure_oda():
                    return
                qw.QApplication.setOverrideCursor(qc.Qt.WaitCursor)
                self.msg(f"DWG dönüştürülüyor: {f}")
                qw.QApplication.processEvents()
                doc = odafc.readfile(f)
                ver = doc.dxfversion
                self.set_doc(doc, f, "dwg", ver)
            else:
                try:
                    doc = ezdxf.readfile(f)
                except ezdxf.DXFStructureError:
                    from ezdxf import recover
                    doc, auditor = recover.readfile(f)
                    self.msg(f"Dosya onarılarak açıldı ({len(auditor.fixes)} düzeltme).")
                self.set_doc(doc, f, "dxf", doc.dxfversion)
            self.msg(f"Açıldı: {f}  ({doc.acad_release}, {len(self.msp)} nesne)")
        except Exception as ex:
            qw.QApplication.restoreOverrideCursor()
            traceback.print_exc()
            qw.QMessageBox.critical(self, "Açma hatası", f"Dosya açılamadı:\n{f}\n\n{ex}")
            return
        finally:
            while qw.QApplication.overrideCursor() is not None:
                qw.QApplication.restoreOverrideCursor()

    def save(self) -> bool:
        if not self.path:
            return self.save_as()
        return self.write_file(self.path, self.src_format, self.src_version)

    def save_as(self) -> bool:
        filters = [f"{n} (*.dwg)" for n, _ in DWG_VERSIONS] + ["DXF (*.dxf)"]
        d = self.path or os.path.join(self.settings.value("last_dir", "", str), "Çizim1.dwg")
        sel = filters[0]
        if self.src_format == "dxf" and self.path:
            sel = filters[-1]
        elif self.src_version:
            rel = ezdxf.const.acad_release.get(self.src_version, "R2018")
            for i, (_, v) in enumerate(DWG_VERSIONS):
                if v == rel:
                    sel = filters[i]
        f, chosen = qw.QFileDialog.getSaveFileName(self, "Farklı Kaydet", d, ";;".join(filters), sel)
        if not f:
            return False
        idx = filters.index(chosen) if chosen in filters else 0
        if idx == len(filters) - 1:
            if not f.lower().endswith(".dxf"):
                f += ".dxf"
            ok = self.write_file(f, "dxf", None)
        else:
            if not f.lower().endswith(".dwg"):
                f = os.path.splitext(f)[0] + ".dwg"
            ok = self.write_file(f, "dwg", DWG_VERSIONS[idx][1])
        if ok:
            self.path = f
            self.src_format = "dwg" if f.lower().endswith(".dwg") else "dxf"
            if self.src_format == "dwg":
                self.src_version = DWG_VERSIONS[idx][1]
            self.settings.setValue("last_dir", os.path.dirname(f))
            self.update_title()
        return ok

    def write_file(self, f, fmt_, version) -> bool:
        if self.cmd or self.selecting_for:
            self.cancel()
        self.clear_highlight_only()
        qw.QApplication.setOverrideCursor(qc.Qt.WaitCursor)
        try:
            self.doc.header["$CLAYER"] = self.doc.header.get("$CLAYER", "0")
            if fmt_ == "dwg":
                qw.QApplication.restoreOverrideCursor()
                if not self.ensure_oda():
                    return False
                qw.QApplication.setOverrideCursor(qc.Qt.WaitCursor)
                with tempfile.TemporaryDirectory(prefix="kolaycad_") as td:
                    tmp = os.path.join(td, os.path.basename(os.path.splitext(f)[0]) + ".dwg")
                    odafc.export_dwg(self.doc, tmp, version=version, replace=True)
                    if not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
                        raise RuntimeError("ODA File Converter DWG dosyası üretmedi.")
                    self._backup(f)
                    shutil.copyfile(tmp, f)
            else:
                tmp = f + ".kolaycad_tmp"
                self.doc.saveas(tmp)
                self._backup(f)
                os.replace(tmp, f)
            self.modified = False
            self.update_title()
            self.msg(f"Kaydedildi: {f}" + (f"  ({version})" if version else ""))
            return True
        except Exception as ex:
            traceback.print_exc()
            while qw.QApplication.overrideCursor() is not None:
                qw.QApplication.restoreOverrideCursor()
            qw.QMessageBox.critical(self, "Kaydetme hatası", f"Kaydedilemedi:\n{f}\n\n{ex}")
            return False
        finally:
            while qw.QApplication.overrideCursor() is not None:
                qw.QApplication.restoreOverrideCursor()
            self.reapply_highlight()

    @staticmethod
    def _backup(f):
        if os.path.isfile(f):
            try:
                shutil.copyfile(f, os.path.splitext(f)[0] + ".bak")
            except OSError:
                pass

    def update_title(self):
        name = os.path.basename(self.path) if self.path else "Adsız çizim"
        self.setWindowTitle(f"{name}{' *' if self.modified else ''} - {APP_NAME}")
        info = (self.src_format.upper() + " " + ezdxf.const.acad_release.get(self.src_version or "", "")) if self.path else "Yeni (kaydedilmedi)"
        self.file_lbl.setText(info)
        self.layer_lbl.setText(f"  Katman: {self.cur_layer()}  ")

    def set_modified(self):
        if not self.modified:
            self.modified = True
            self.update_title()

    # ---------------------------------------------------------- rendering
    def _frontend(self):
        ctx = RenderContext(self.doc)
        ctx.set_current_layout(self.msp)
        backend = TrackingBackend(self.canvas.scene, self.index)
        return Frontend(ctx, backend, config=self.render_cfg), backend

    def full_render(self):
        self.canvas.scene.clear()
        self.index.clear()
        self.hl_saved.clear()
        qw.QApplication.setOverrideCursor(qc.Qt.WaitCursor)
        try:
            fe, be = self._frontend()
            fe.draw_layout(self.msp, finalize=True)
            bg = self.canvas.scene.backgroundBrush().color()
            if bg.isValid() and self.canvas.scene.backgroundBrush().style() != qc.Qt.NoBrush:
                self.canvas.bg = bg
            self.canvas.scene.setBackgroundBrush(qc.Qt.NoBrush)
        except Exception:
            traceback.print_exc()
        finally:
            qw.QApplication.restoreOverrideCursor()
        self.reapply_highlight()
        self.canvas.invalidate()

    def render_entity(self, e):
        self.remove_items(e.dxf.handle)
        try:
            fe, _ = self._frontend()
            fe.draw_entities([e])
            self.canvas.scene.setBackgroundBrush(qc.Qt.NoBrush)
        except Exception:
            traceback.print_exc()
        self.prim_cache.pop(e.dxf.handle, None)
        self.canvas.invalidate()

    def remove_items(self, h):
        for it in self.index.pop(h, []):
            self.hl_saved.pop(it, None)
            if it.scene() is not None:
                self.canvas.scene.removeItem(it)
        self.prim_cache.pop(h, None)

    # ---------------------------------------------------------- undo/redo
    def push(self, op):
        if self.group is not None:
            self.group.append(op)
        else:
            self.undo_stack.append([op])
            self.redo_stack.clear()
        self.set_modified()

    def close_group(self):
        if self.group:
            self.undo_stack.append(self.group)
            self.redo_stack.clear()
        self.group = None

    def _apply(self, op, reverse):
        kind = op[0]
        if kind in ("add", "del"):
            e = op[1]
            add = (kind == "add") != reverse
            if add:
                if e.dxf.owner is None or e.dxf.handle not in self.index:
                    self.msp.add_entity(e)
                self.render_entity(e)
            else:
                self.msp.unlink_entity(e)
                self.remove_items(e.dxf.handle)
                self.selection.discard(e.dxf.handle)
        elif kind == "attr":
            e, old, new = op[1], op[2], op[3]
            vals = old if reverse else new
            for k, v in vals.items():
                if k == "_mtext":
                    e.text = v
                elif k == "_lwpoints":
                    e.set_points(v, format="xyseb")
                elif v is None:
                    e.dxf.discard(k)
                else:
                    e.dxf.set(k, v)
            if e.dxftype() == "DIMENSION":
                try:
                    e.override().render()
                except Exception:
                    traceback.print_exc()
            self.render_entity(e)

    def undo(self):
        if self.cmd or self.selecting_for:
            if (isinstance(self.cmd, LineCmd) and self.cmd.pts) or (self.cmd is not None and self.cmd.keep_on_undo):
                pass
            else:
                self.cancel()
        self.close_group()
        if not self.undo_stack:
            self.msg("Geri alınacak işlem yok.")
            return
        g = self.undo_stack.pop()
        for op in reversed(g):
            self._apply(op, True)
        self.redo_stack.append(g)
        self.after_change()
        self.msg("Geri alındı.")

    def redo(self):
        if not self.redo_stack:
            return
        g = self.redo_stack.pop()
        for op in g:
            self._apply(op, False)
        self.undo_stack.append(g)
        self.after_change()
        self.msg("Yinelendi.")

    def after_change(self):
        self.selection = {h for h in self.selection if h in self.index}
        self.reapply_highlight()
        self.update_props()
        self.set_modified()
        self.canvas.invalidate()

    # ---------------------------------------------------------- entity ops
    def cur_layer(self):
        if self.doc is None:
            return "0"
        n = self.doc.header.get("$CLAYER", "0")
        return n if n in self.doc.layers else "0"

    def attribs(self):
        return {"layer": self.cur_layer()}

    def cur_dimstyle(self):
        n = self.doc.header.get("$DIMSTYLE", "Standard")
        if n in self.doc.dimstyles:
            return n
        for c in ("ISO-25", "Standard", "EZDXF"):
            if c in self.doc.dimstyles:
                return c
        return next(iter(self.doc.dimstyles)).dxf.name

    def dim_kwargs(self):
        kw = {"dimstyle": self.cur_dimstyle(), "dxfattribs": self.attribs()}
        if self.dim_over:
            kw["override"] = dict(self.dim_over)
        return kw

    def dim_dec(self):
        if "dimdec" in self.dim_over:
            return int(self.dim_over["dimdec"])
        ds = self.doc.dimstyles.get(self.cur_dimstyle())
        return int(ds.dxf.get("dimdec", 2)) if ds else 2

    def add_entity(self, e, group=None):
        self.render_entity(e)
        self.push(("add", e))
        self.canvas.invalidate()

    def delete_entities(self, ents, group=False):
        if not ents:
            return
        if self.group is None:
            self.group = []
        for e in ents:
            self.msp.unlink_entity(e)
            self.remove_items(e.dxf.handle)
            self.selection.discard(e.dxf.handle)
            self.group.append(("del", e))
        if not group:
            self.close_group()
        self.set_modified()
        self.update_props()
        self.canvas.invalidate()

    def delete_selection(self):
        if self.cmd:
            return
        ents = [self.doc.entitydb.get(h) for h in self.selection]
        ents = [e for e in ents if e is not None]
        if ents:
            self.delete_entities(ents)
            self.msg(f"{len(ents)} nesne silindi.")

    def transform_entities(self, ents, m: Matrix44, copy=False):
        if self.group is None:
            self.group = []
        new_sel = set()
        failed = 0
        for e in ents:
            try:
                c = e.copy()
                c.transform(m)
            except Exception:
                failed += 1
                continue
            self.msp.add_entity(c)
            self.render_entity(c)
            self.group.append(("add", c))
            new_sel.add(c.dxf.handle)
            if not copy:
                self.msp.unlink_entity(e)
                self.remove_items(e.dxf.handle)
                self.group.append(("del", e))
        if failed:
            self.msg(f"{failed} nesne dönüştürülemedi.")
        if not copy:
            self.close_group()
            self.selection = new_sel
        self.set_modified()
        self.canvas.invalidate()

    # ---------------------------------------------------------- trim
    def cutter_prims(self, h):
        """h nesnesinin sınır kutusuyla çakışan görünür nesnelerin kesici geometrisi."""
        rect = qc.QRectF()
        for it in self.index.get(h, []):
            br = it.sceneBoundingRect()
            rect = br if rect.isNull() else rect.united(br)
        if rect.isNull():
            return []
        m = max(rect.width(), rect.height()) * 1e-6 + 1e-9
        rect = rect.adjusted(-m, -m, m, m)
        seen, prims = set(), []
        for it in self.canvas.scene.items(rect, qc.Qt.IntersectsItemBoundingRect):
            hh = it.data(TOP_KEY)
            if not hh or hh == h or hh in seen:
                continue
            seen.add(hh)
            prims += [p for p in self.prims_of(hh) if p[0] != "P"]
        return prims

    def trim_prepare(self, h):
        e = self.doc.entitydb.get(h)
        if e is None or e.dxftype() not in TRIMMABLE:
            return None
        crv = Curve.of(e)
        if crv is None:
            return None
        return e, crv, crv.cuts(self.cutter_prims(h))

    def _trim_pieces(self, e, crv: Curve, keep):
        t = e.dxftype()
        flip = is_flipped(e)
        out = []
        for a, b in keep:
            if b - a < 1e-9:
                continue
            if t == "LINE":
                c = e.copy()
                pa, pb = crv.point(a), crv.point(b)
                z0, z1 = e.dxf.start.z, e.dxf.end.z
                c.dxf.start = Vec3(pa.x, pa.y, z0 + (z1 - z0) * a)
                c.dxf.end = Vec3(pb.x, pb.y, z0 + (z1 - z0) * b)
            elif t in ("ARC", "CIRCLE"):
                _, cc, r, a0, th = crv.segs[0]
                sa, ea = (a0 + th * a) % 360, (a0 + th * b) % 360
                z = 0.0 if flip else e.dxf.center.z
                if t == "ARC":
                    c = e.copy()
                    c.dxf.center = Vec3(cc.x, cc.y, z)
                    c.dxf.start_angle, c.dxf.end_angle = sa, ea
                    c.dxf.extrusion = (0, 0, 1)
                else:
                    c = self.msp.add_arc((cc.x, cc.y, z), r, sa, ea, dxfattribs=e.graphic_properties())
                    out.append(c)
                    continue
            else:  # LWPOLYLINE
                pts = crv.extract(a, b)
                if len(pts) < 2:
                    continue
                c = e.copy()
                c.set_points(pts, format="xyb")
                c.closed = False
                if flip:
                    c.dxf.extrusion = (0, 0, 1)
                    c.dxf.elevation = -e.dxf.get("elevation", 0.0)
            self.msp.add_entity(c)
            out.append(c)
        return out

    def trim_at(self, h, p, quiet=False) -> bool:
        prep = self.trim_prepare(h)
        if prep is None:
            if not quiet:
                self.msg("Bu nesne budanamaz (çizgi, yay, daire veya çoklu çizgi seçin).")
            return False
        e, crv, cuts = prep
        pl = crv.plan(p, cuts)
        if pl is None:
            if not quiet:
                self.msg("Kapalı nesne en az iki kesişim noktasıyla budanabilir.")
            return False
        new = self._trim_pieces(e, crv, pl["keep"])
        own = self.group is None
        self.delete_entities([e], group=True)
        for c in new:
            self.add_entity(c)
        if own:
            self.close_group()
            self.after_change()
            if not pl["keep"]:
                self.msg("Kesişim yok: nesne silindi.")
        return True

    def trim_fence(self, a: Vec2, b: Vec2):
        fence = ("L", a, b)
        rect = qc.QRectF(qc.QPointF(min(a.x, b.x), min(a.y, b.y)), qc.QPointF(max(a.x, b.x), max(a.y, b.y)))
        m = max(rect.width(), rect.height()) * 1e-6 + 1e-9
        rect = rect.adjusted(-m, -m, m, m)
        tried = set()
        n = 0
        self.group = []
        for _ in range(2000):
            done = False
            hs = []
            for it in self.canvas.scene.items(rect, qc.Qt.IntersectsItemBoundingRect):
                h = it.data(TOP_KEY)
                if h and h not in hs:
                    hs.append(h)
            for h in hs:
                e = self.doc.entitydb.get(h)
                if e is None or e.dxftype() not in TRIMMABLE:
                    continue
                crv = Curve.of(e)
                if crv is None:
                    continue
                for seg in crv.segs:
                    for q in prim_intersections(crv.seg_prim(seg), fence):
                        key = (h, round(q.x, 6), round(q.y, 6))
                        if key in tried:
                            continue
                        tried.add(key)
                        if self.trim_at(h, q, quiet=True):
                            n += 1
                            done = True
                            break
                    if done:
                        break
                if done:
                    break
            if not done:
                break
        self.close_group()
        self.after_change()
        self.msg(f"{n} parça budandı.")

    # ---------------------------------------------------------- driving dimensions
    def entity_at_point(self, p: Vec2, exclude=()):
        """p noktasının üzerinde olduğu (veya uç/merkez noktası olduğu) nesne."""
        cv = self.canvas
        tol = max(3 / cv.s, 1e-6)
        rect = qc.QRectF(p.x - tol, p.y - tol, 2 * tol, 2 * tol)
        best = None
        seen = set()
        for it in cv.scene.items(rect, qc.Qt.IntersectsItemBoundingRect):
            h = it.data(TOP_KEY)
            if not h or h in seen or h in exclude:
                continue
            seen.add(h)
            e = self.doc.entitydb.get(h)
            if e is None or e.dxftype() in ("DIMENSION", "HATCH", "LEADER", "MLEADER"):
                continue
            for pr in self.prims_of(h):
                cands = [(q, 0) for _, q in prim_snaps(pr)]
                nq = nearest_on_prim(pr, p)
                if nq is not None:
                    cands.append((nq, 1))
                for q, kind in cands:
                    d = q.distance(p)
                    if d <= tol and (best is None or (d, kind) < best[0]):
                        best = ((d, kind), h)
        return best[1] if best else None

    def connected_group(self, h) -> set:
        """Uç noktalarından birbirine bağlı nesneler (kontur)."""
        ps = PointSet()
        for e in self.msp:
            hh = e.dxf.handle
            if hh in self.index:
                for q in entity_ends(e):
                    ps.add(q, hh)
        grp, stack = {h}, [h]
        while stack:
            e = self.doc.entitydb.get(stack.pop())
            if e is None:
                continue
            for q in entity_ends(e):
                for hh in ps.find_all(q):
                    if hh not in grp:
                        grp.add(hh)
                        stack.append(hh)
        return grp

    def point_on(self, p: Vec2, handles) -> bool:
        tol = max(1e-5, 0.5 / self.canvas.s)
        for h in handles:
            for pr in self.prims_of(h):
                if any(q.distance(p) <= tol for _, q in prim_snaps(pr)):
                    return True
                q = nearest_on_prim(pr, p)
                if q is not None and q.distance(p) <= tol:
                    return True
        return False

    def _op(self, e, old, new):
        op = ("attr", e, old, new)
        self._apply(op, False)
        if self.group is None:
            self.group = []
        self.group.append(op)

    def _translate(self, ents, delta: Vec2):
        m = Matrix44.translate(delta.x, delta.y, 0)
        out = []
        for e in ents:
            try:
                c = e.copy()
                c.transform(m)
            except Exception:
                continue
            self.msp.add_entity(c)
            self.render_entity(c)
            self.group.append(("add", c))
            self.msp.unlink_entity(e)
            self.remove_items(e.dxf.handle)
            self.group.append(("del", e))
            out.append(c)
        return out

    def _stretch(self, ents, p1: Vec2, u: Vec2, cur: float, val: float, delta: Vec2):
        """p1 ile p2 arasındaki orta düzlemin p2 tarafında kalan noktaları delta kadar kaydırır."""
        half = cur / 2

        def side(q):
            return (q - p1).dot(u) > half + 1e-9

        if len(ents) == 1 and ents[0].dxftype() == "CIRCLE":
            e = ents[0]
            c, r, _, _ = arc_wcs(e)
            f = val / cur
            nc = p1 + (c - p1) * f
            oc = Vec3(e.dxf.center)
            ncx = -nc.x if is_flipped(e) else nc.x
            self._op(e, {"center": oc, "radius": r}, {"center": Vec3(ncx, nc.y, oc.z), "radius": r * f})
            return 1, 0

        moved, fixed = PointSet(), PointSet()
        arc_moves = set()
        for e in ents:
            if e.dxftype() == "ARC":
                c, r, sa, ea = arc_wcs(e)
                q0, q1 = c + Vec2.from_deg_angle(sa, r), c + Vec2.from_deg_angle(ea, r)
                if side(c) or (side(q0) and side(q1)):
                    arc_moves.add(e.dxf.handle)
                    moved.add(q0)
                    moved.add(q1)
                else:
                    fixed.add(q0)
                    fixed.add(q1)

        def moves(q):
            if q in moved:
                return True
            if q in fixed:
                return False
            return side(q)

        changed = skipped = 0
        for e in ents:
            t = e.dxftype()
            dl = Vec2(-delta.x, delta.y) if is_flipped(e) else delta
            if t == "LINE":
                s, en = Vec3(e.dxf.start), Vec3(e.dxf.end)
                ns = s + Vec3(delta.x, delta.y, 0) if moves(Vec2(s)) else s
                ne = en + Vec3(delta.x, delta.y, 0) if moves(Vec2(en)) else en
                if ns != s or ne != en:
                    self._op(e, {"start": s, "end": en}, {"start": ns, "end": ne})
                    changed += 1
            elif t == "LWPOLYLINE":
                old = [tuple(float(v) for v in p) for p in e.get_points("xyseb")]
                wcs = lw_wcs(e)
                new, ch = [], False
                for (x, y, sw, ew, bl), (wx, wy, _) in zip(old, wcs):
                    if moves(Vec2(wx, wy)):
                        new.append((x + dl.x, y + dl.y, sw, ew, bl))
                        ch = True
                    else:
                        new.append((x, y, sw, ew, bl))
                if ch:
                    self._op(e, {"_lwpoints": old}, {"_lwpoints": new})
                    changed += 1
            elif t in ("CIRCLE", "ARC"):
                c, _, _, _ = arc_wcs(e)
                if (t == "CIRCLE" and side(c)) or e.dxf.handle in arc_moves:
                    oc = Vec3(e.dxf.center)
                    self._op(e, {"center": oc}, {"center": oc + Vec3(dl.x, dl.y, 0)})
                    changed += 1
            else:
                skipped += 1
        return changed, skipped

    def _update_assoc_dims(self, old_sn: PointSet, new_sn: PointSet, delta: Vec2, exclude):
        n = 0
        for e in list(self.msp.query("DIMENSION")):
            h = e.dxf.handle
            if h in exclude or h not in self.index or (e.dxf.dimtype & 0x0F) not in (0, 1):
                continue
            old, new = {}, {}
            for k in ("defpoint2", "defpoint3"):
                v = Vec3(e.dxf.get(k, (0, 0, 0)))
                q = Vec2(v)
                if q in old_sn and (q + delta) in new_sn and q not in new_sn:
                    old[k] = v
                    new[k] = Vec3(v.x + delta.x, v.y + delta.y, v.z)
            if new:
                try:
                    self._op(e, old, new)
                    n += 1
                except Exception:
                    traceback.print_exc()
        return n

    def drive_distance(self, p1: Vec2, p2: Vec2, u: Vec2, cur: float, val: float, use_selection=True, exclude=()):
        """p1 sabit kalacak şekilde p2'nin nesnesini taşır/uzatır; ölçü val olur. Yeni p2'yi döndürür."""
        delta = u * (val - cur)
        if self.group is None:
            self.group = []
        sel = [self.doc.entitydb.get(h) for h in self.selection] if use_selection else []
        sel = [e for e in sel if e is not None and e.dxf.handle not in exclude]
        if sel:
            ents, mode = sel, "move"
        else:
            h = self.entity_at_point(p2, exclude)
            if not h:
                self.msg("İkinci noktada taşınacak nesne bulunamadı.")
                return None
            grp = self.connected_group(h)
            ents = [e for e in (self.doc.entitydb.get(x) for x in grp) if e is not None]
            mode = "stretch" if self.point_on(p1, grp) else "move"
        if mode == "stretch" and cur < 1e-9:
            self.msg("Sıfır uzunluktaki ölçü uzatılamaz.")
            return None
        if mode == "stretch" and val <= 1e-9:
            self.msg("Uzatma için ölçü sıfırdan büyük olmalı.")
            return None
        old_sn = snap_points(ents)
        if mode == "move":
            new_ents = self._translate(ents, delta)
            self.msg(f"{len(new_ents)} nesne taşındı  (Δ = {fmt(delta.x, 4)}, {fmt(delta.y, 4)}).")
        else:
            changed, skipped = self._stretch(ents, p1, u, cur, val, delta)
            new_ents = ents
            self.msg(f"Kontur uzatıldı: {changed} nesne güncellendi" + (f", {skipped} nesne atlandı" if skipped else "") + ".")
        new_sn = snap_points(new_ents)
        ex = set(exclude) | {e.dxf.handle for e in new_ents}
        k = self._update_assoc_dims(old_sn, new_sn, delta, ex)
        if k:
            self.msg(f"{k} bağlı ölçü güncellendi.")
        self.selection = set()
        self.set_modified()
        return p2 + delta

    def tag_driving(self, dim):
        try:
            if "KOLAYCAD" not in self.doc.appids:
                self.doc.appids.new("KOLAYCAD")
            dim.set_xdata("KOLAYCAD", [(1000, "DRIVE")])
        except Exception:
            traceback.print_exc()

    @staticmethod
    def is_driving(dim) -> bool:
        try:
            return dim.has_xdata("KOLAYCAD")
        except Exception:
            return False

    def drive_dimension(self, e, val) -> bool:
        """Var olan bir ölçünün değerini değiştirip geometriyi sürer."""
        dt = e.dxf.dimtype & 0x0F
        h = e.dxf.handle
        if dt in (0, 1):
            p1, p2 = Vec2(e.dxf.defpoint2), Vec2(e.dxf.defpoint3)
            if dt == 0:
                ax = Vec2.from_deg_angle(e.dxf.get("angle", 0.0))
                diff = (p2 - p1).dot(ax)
                u, cur = ax * (1 if diff >= 0 else -1), abs(diff)
            else:
                d = p2 - p1
                if d.magnitude < 1e-12:
                    return False
                u, cur = d.normalize(), d.magnitude
            np2 = self.drive_distance(p1, p2, u, cur, val, use_selection=False, exclude={h})
            if np2 is None:
                return False
            v = Vec3(e.dxf.defpoint3)
            self._op(e, {"defpoint3": v}, {"defpoint3": Vec3(np2.x, np2.y, v.z)})
            return True
        if dt in (3, 4):
            a, b = Vec2(e.dxf.defpoint), Vec2(e.dxf.defpoint4)
            if dt == 4:
                c, r, nr = a, a.distance(b), val
            else:
                c, r, nr = a.lerp(b), a.distance(b) / 2, val / 2
            if nr <= 1e-9:
                return False
            target = None
            for ce in self.msp.query("CIRCLE ARC"):
                cc, rr, _, _ = arc_wcs(ce)
                if cc.distance(c) < 1e-4 and abs(rr - r) < 1e-4:
                    target = ce
                    break
            if target is None:
                self.msg("Bu ölçüye ait daire/yay bulunamadı.")
                return False
            if self.group is None:
                self.group = []
            self._op(target, {"radius": target.dxf.radius}, {"radius": nr})
            va, vb = Vec3(e.dxf.defpoint), Vec3(e.dxf.defpoint4)
            if dt == 4:
                nb = c + (b - c).normalize(nr)
                self._op(e, {"defpoint4": vb}, {"defpoint4": Vec3(nb.x, nb.y, vb.z)})
            else:
                na, nb = c + (a - c).normalize(nr), c + (b - c).normalize(nr)
                self._op(e, {"defpoint": va, "defpoint4": vb},
                         {"defpoint": Vec3(na.x, na.y, va.z), "defpoint4": Vec3(nb.x, nb.y, vb.z)})
            self.msg(f"Yarıçap {fmt(r, 4)} → {fmt(nr, 4)}")
            return True
        return False

    def edit_dimension(self, e):
        dt = e.dxf.dimtype & 0x0F
        cur_text = e.dxf.get("text", "<>") or "<>"
        try:
            mv = e.get_measurement()
        except Exception:
            mv = None
        if dt not in (0, 1, 3, 4) or not isinstance(mv, (int, float)):
            v, ok = qw.QInputDialog.getText(self, "Ölçü yazısı",
                                            "Ölçü yazısı ( <> = ölçülen değer, örn: %%c<> veya <> H7 ):", text=cur_text)
            if ok:
                self._attr_change(e, {"text": cur_text}, {"text": v or "<>"})
            return
        dlg = DimEditDialog(self, float(mv), cur_text, max(self.dim_dec(), 3), self.is_driving(e))
        if dlg.exec() != qw.QDialog.Accepted:
            return
        self.close_group()
        self.group = []
        if dlg.drive() and abs(dlg.value() - mv) > 1e-9:
            if not self.drive_dimension(e, dlg.value()):
                self.msg("Ölçü sürülemedi.")
            elif not self.is_driving(e):
                self.tag_driving(e)
        if dlg.text() != cur_text:
            self._op(e, {"text": cur_text}, {"text": dlg.text() or "<>"})
        self.close_group()
        self.after_change()

    def apply_prop(self, attr, value):
        ents = [self.doc.entitydb.get(h) for h in self.selection]
        ents = [e for e in ents if e is not None]
        if not ents:
            return
        self.group = []
        for e in ents:
            old = {attr: e.dxf.get(attr, None)}
            self.group.append(("attr", e, old, {attr: value}))
            e.dxf.set(attr, value)
            self.render_entity(e)
        self.close_group()
        self.set_modified()
        self.reapply_highlight()
        self.update_props()
        self.canvas.invalidate()

    def color_chosen(self, idx):
        aci = self.prop_color.itemData(idx)
        if aci == -1:
            v, ok = qw.QInputDialog.getInt(self, "Renk", "AutoCAD renk numarası (1-255):", 7, 1, 255)
            if not ok:
                return
            aci = v
        self.apply_prop("color", aci)

    def edit_selected_text(self):
        if len(self.selection) != 1:
            self.msg("Tek bir metin veya ölçü seçin.")
            return
        e = self.doc.entitydb.get(next(iter(self.selection)))
        self.edit_text_entity(e)

    def edit_text_entity(self, e):
        if e is None:
            return
        t = e.dxftype()
        if t == "TEXT":
            dlg = TextDialog(self, e.dxf.text, e.dxf.height, e.dxf.get("rotation", 0))
            if dlg.exec() == qw.QDialog.Accepted:
                old = {"text": e.dxf.text, "height": e.dxf.height, "rotation": e.dxf.get("rotation", 0)}
                new = {"text": dlg.text().replace("\n", " "), "height": dlg.height(), "rotation": dlg.rotation()}
                self._attr_change(e, old, new)
        elif t == "MTEXT":
            dlg = TextDialog(self, e.plain_text(), show_hr=False)
            if dlg.exec() == qw.QDialog.Accepted:
                self._attr_change(e, {"_mtext": e.text}, {"_mtext": "\\P".join(dlg.text().split("\n"))})
        elif t == "DIMENSION":
            self.edit_dimension(e)
        else:
            self.msg("Bu nesne metin değil.")

    def _attr_change(self, e, old, new):
        op = ("attr", e, old, new)
        self._apply(op, False)
        self.undo_stack.append([op])
        self.redo_stack.clear()
        self.after_change()

    # ---------------------------------------------------------- selection & highlight
    def clear_highlight_only(self):
        for it, (pen, brush) in list(self.hl_saved.items()):
            try:
                if pen is not None:
                    it.setPen(pen)
                if brush is not None:
                    it.setBrush(brush)
            except RuntimeError:
                pass
        self.hl_saved.clear()

    def reapply_highlight(self):
        self.clear_highlight_only()
        for h in self.selection:
            for it in self.index.get(h, []):
                pen = it.pen() if hasattr(it, "pen") else None
                brush = it.brush() if hasattr(it, "brush") else None
                self.hl_saved[it] = (qg.QPen(pen) if pen is not None else None, qg.QBrush(brush) if brush is not None else None)
                if pen is not None:
                    np_ = qg.QPen(pen)
                    np_.setColor(HL_COLOR)
                    np_.setStyle(qc.Qt.DashLine)
                    np_.setCosmetic(True)
                    np_.setWidthF(max(pen.widthF(), 1.5))
                    it.setPen(np_)
                if brush is not None and brush.style() != qc.Qt.NoBrush:
                    it.setBrush(qg.QBrush(HL_COLOR))
        self.canvas.invalidate()

    def set_selection(self, handles, add=False, toggle=False):
        if toggle:
            for h in handles:
                if h in self.selection:
                    self.selection.discard(h)
                else:
                    self.selection.add(h)
        elif add:
            self.selection |= set(handles)
        else:
            self.selection = set(handles)
        self.reapply_highlight()
        self.update_props()
        self.update_prompt()

    def select_all(self):
        if self.cmd:
            return
        self.set_selection([e.dxf.handle for e in self.msp if e.dxf.handle in self.index])

    def selection_path(self) -> qg.QPainterPath:
        path = qg.QPainterPath()
        n = 0
        for h in self.selection:
            for it in self.index.get(h, []):
                n += 1
                if n > 20000:
                    return path
                if isinstance(it, qw.QGraphicsLineItem):
                    ln = it.line()
                    path.moveTo(ln.p1())
                    path.lineTo(ln.p2())
                elif isinstance(it, qw.QGraphicsPathItem):
                    path.addPath(it.path())
                elif isinstance(it, qw.QGraphicsPolygonItem):
                    path.addPolygon(it.polygon())
        return path

    def pick_at(self, vpos) -> str | None:
        cv = self.canvas
        tol = 6 / cv.s
        w = cv.to_world(vpos)
        pt = qc.QPointF(w.x, w.y)
        rect = qc.QRectF(w.x - tol, w.y - tol, 2 * tol, 2 * tol)
        items = cv.scene.items(rect, qc.Qt.IntersectsItemBoundingRect)
        best = None
        stroker = qg.QPainterPathStroker()
        stroker.setWidth(2 * tol)
        for it in items:
            h = it.data(TOP_KEY)
            if not h:
                continue
            d = None
            if isinstance(it, qw.QGraphicsLineItem):
                ln = it.line()
                a, b = Vec2(ln.x1(), ln.y1()), Vec2(ln.x2(), ln.y2())
                d = nearest_on_prim(("L", a, b), w).distance(w)
                if d > tol:
                    d = None
            elif isinstance(it, (qw.QGraphicsPathItem, qw.QGraphicsPolygonItem)):
                path = it.path() if isinstance(it, qw.QGraphicsPathItem) else (lambda pp: (pp.addPolygon(it.polygon()), pp)[1])(qg.QPainterPath())
                filled = it.brush().style() != qc.Qt.NoBrush
                if stroker.createStroke(path).contains(pt):
                    d = tol * 0.5
                elif filled and path.contains(pt):
                    d = tol * 0.9
            else:
                if it.sceneBoundingRect().contains(pt):
                    d = tol
            if d is not None and (best is None or d < best[0]):
                best = (d, h)
        return best[1] if best else None

    def window_select(self, a: Vec2, b: Vec2, crossing: bool):
        r = qc.QRectF(qc.QPointF(min(a.x, b.x), min(a.y, b.y)), qc.QPointF(max(a.x, b.x), max(a.y, b.y)))
        sc = self.canvas.scene
        res = set()
        if crossing:
            for it in sc.items(r, qc.Qt.IntersectsItemShape):
                h = it.data(TOP_KEY)
                if h:
                    res.add(h)
        else:
            inside = defaultdict(int)
            for it in sc.items(r, qc.Qt.ContainsItemBoundingRect):
                h = it.data(TOP_KEY)
                if h:
                    inside[h] += 1
            for h, n in inside.items():
                if n == len(self.index.get(h, [])):
                    res.add(h)
        return res

    # ---------------------------------------------------------- snapping
    def prims_of(self, h):
        if h not in self.prim_cache:
            e = self.doc.entitydb.get(h)
            self.prim_cache[h] = entity_prims(e) if e is not None and e.dxftype() not in ("DIMENSION", "HATCH") else []
            if len(self.prim_cache) > 5000:
                self.prim_cache.clear()
        return self.prim_cache[h]

    def find_snap(self, vpos):
        if not self.snap_on or self.doc is None:
            return None
        cv = self.canvas
        ap = 12 / cv.s
        w = cv.to_world(vpos)
        rect = qc.QRectF(w.x - ap, w.y - ap, 2 * ap, 2 * ap)
        handles = []
        for it in cv.scene.items(rect, qc.Qt.IntersectsItemBoundingRect):
            h = it.data(TOP_KEY)
            if h and h not in handles:
                handles.append(h)
            if len(handles) > 30:
                break
        prims = []
        for h in handles:
            for p in self.prims_of(h):
                if p[0] == "L":
                    if nearest_on_prim(p, w).distance(w) > ap * 2 and p[1].distance(w) > ap and p[2].distance(w) > ap:
                        continue
                prims.append(p)
        if len(prims) > 400:
            prims = prims[:400]
        cands = []
        for p in prims:
            for k, q in prim_snaps(p):
                if k in self.snap_modes:
                    cands.append((k, q))
        if "int" in self.snap_modes:
            near = [p for p in prims if p[0] != "P" and (nearest_on_prim(p, w) or Vec2(1e18, 1e18)).distance(w) < ap]
            near = near[:40]
            for i in range(len(near)):
                for j in range(i + 1, len(near)):
                    for q in prim_intersections(near[i], near[j]):
                        cands.append(("int", q))
        base = self.cmd.base() if self.cmd else None
        if base is not None and "perp" in self.snap_modes:
            for p in prims:
                q = perp_on_prim(p, base)
                if q is not None and q.distance(base) > 1e-9:
                    cands.append(("perp", q))
        best = None
        prio = {"end": 0, "int": 0, "cen": 1, "mid": 1, "quad": 1, "node": 0, "perp": 2, "near": 3}
        for k, q in cands:
            d = q.distance(w)
            if d <= ap:
                key = (prio.get(k, 2), d) if d < ap * 0.5 else (prio.get(k, 2) + 1, d)
                if best is None or key < best[0]:
                    best = (key, k, q)
        if best is None and "near" in self.snap_modes:
            for p in prims:
                q = nearest_on_prim(p, w)
                if q is not None and q.distance(w) <= ap:
                    if best is None or q.distance(w) < best[0][1]:
                        best = ((3, q.distance(w)), "near", q)
        return (best[1], best[2]) if best else None

    def apply_ortho(self, p: Vec2, base):
        if not self.ortho_on or base is None:
            return p
        d = p - base
        return Vec2(p.x, base.y) if abs(d.x) >= abs(d.y) else Vec2(base.x, p.y)

    def current_point(self) -> Vec2:
        if self.snap is not None:
            return self.snap[1]
        base = self.cmd.base() if self.cmd else None
        return self.apply_ortho(self.cur_world, base)

    # ---------------------------------------------------------- canvas events
    def wants_point(self):
        return self.cmd is not None and self.selecting_for is None and not self.cmd.pick_mode()

    def canvas_move(self, ev, cv):
        self.cur_world = cv.to_world(ev.position())
        self.snap = self.find_snap(ev.position()) if self.wants_point() else None
        p = self.current_point()
        self.coord_lbl.setText(f"{p.x:.4f}, {p.y:.4f}")

    def canvas_press(self, ev, cv):
        if ev.button() == qc.Qt.RightButton:
            if self.cmd or self.selecting_for:
                self.enter()
            else:
                self.context_menu(ev.globalPosition().toPoint())
            return
        if ev.button() != qc.Qt.LeftButton:
            return
        if self.wants_point():
            p = self.current_point()
            self.cmd.point(p)
            self.update_prompt()
            return
        if self.cmd and self.cmd.pick_mode():
            h = self.pick_at(ev.position())
            if h:
                self.cmd.pick(h, cv.to_world(ev.position()))
            else:
                self.cmd.pick_empty(cv.to_world(ev.position()))
            self.update_prompt()
            return
        # selection (idle or selecting_for)
        h = self.pick_at(ev.position())
        shift = bool(ev.modifiers() & qc.Qt.ShiftModifier)
        if h:
            if shift:
                self.set_selection([h], toggle=True)
            else:
                self.set_selection([h], add=True)
            return
        if cv.sel_start is None:
            cv.sel_start = cv.to_world(ev.position())
        else:
            a, b = cv.sel_start, cv.to_world(ev.position())
            cv.sel_start = None
            hs = self.window_select(a, b, crossing=b.x < a.x)
            if shift:
                self.selection -= hs
                self.set_selection([], add=True)
            else:
                self.set_selection(hs, add=True)

    def canvas_release(self, ev, cv):
        if ev.button() == qc.Qt.LeftButton and cv.sel_start is not None:
            b = cv.to_world(ev.position())
            if (cv.to_view(cv.sel_start) - ev.position()).manhattanLength() > 8:
                a = cv.sel_start
                cv.sel_start = None
                hs = self.window_select(a, b, crossing=b.x < a.x)
                if ev.modifiers() & qc.Qt.ShiftModifier:
                    self.selection -= hs
                    self.set_selection([], add=True)
                else:
                    self.set_selection(hs, add=True)

    def canvas_double_click(self, ev, cv):
        if self.cmd:
            return
        h = self.pick_at(ev.position())
        if h:
            e = self.doc.entitydb.get(h)
            if e is not None and e.dxftype() in ("TEXT", "MTEXT", "DIMENSION"):
                self.edit_text_entity(e)

    def canvas_key(self, ev) -> bool:
        k = ev.key()
        if k == qc.Qt.Key_Escape:
            self.cancel()
            return True
        if k in (qc.Qt.Key_Return, qc.Qt.Key_Enter, qc.Qt.Key_Space):
            self.submit_cmdline()
            return True
        t = ev.text()
        if t and t.isprintable() and not (ev.modifiers() & (qc.Qt.ControlModifier | qc.Qt.AltModifier)):
            self.cmdline.setFocus()
            self.cmdline.insert(t)
            return True
        return False

    def eventFilter(self, obj, ev):
        if obj is self.cmdline and ev.type() == qc.QEvent.KeyPress:
            k = ev.key()
            if k in (qc.Qt.Key_Return, qc.Qt.Key_Enter) or (k == qc.Qt.Key_Space and not isinstance(self.cmd, TextCmd)):
                self.submit_cmdline()
                self.canvas.setFocus()
                return True
            if k == qc.Qt.Key_Escape:
                self.cmdline.clear()
                self.cancel()
                self.canvas.setFocus()
                return True
        return super().eventFilter(obj, ev)

    def context_menu(self, gpos):
        m = qw.QMenu(self)
        if self.last_cmd:
            m.addAction(f"Tekrarla: {self.last_cmd}", lambda: self.run_command(self.last_cmd))
            m.addSeparator()
        if self.selection:
            for k in ("move", "copy", "rotate", "scale", "mirror", "erase", "explode"):
                m.addAction(self.A[k])
            m.addSeparator()
            m.addAction("Seçimi kaldır", lambda: self.set_selection([]))
        else:
            for k in ("line", "pline", "circle", "trim", "smartdim", "dimlin", "zoomext", "selall"):
                m.addAction(self.A[k])
        m.exec(gpos)

    # ---------------------------------------------------------- command processing
    def run_command(self, key):
        key = key.upper()
        if key in ("U", "UNDO"):
            self.undo()
            return
        if key in ("REDO",):
            self.redo()
            return
        if key in ("Z", "ZE", "ZOOM"):
            self.canvas.zoom_extents()
            return
        if key in ("DIMSTYLE", "D", "DST"):
            self.dim_settings()
            return
        cls = COMMANDS.get(key) or COMMANDS.get(key.replace("I", "İ"))
        if cls is None:
            self.msg(f'Bilinmeyen komut "{key}".  Yardım > Kısayollar menüsüne bakın.')
            return
        if self.cmd or self.selecting_for:
            self.cancel(keep_selection=True)
        self.close_group()
        self.last_cmd = key
        cmd = cls(self)
        self.msg(f"Komut: {cmd.name}")
        if cmd.needs_selection:
            if self.selection:
                self.cmd = cmd
                cmd.selection_ready()
                if self.cmd is cmd and not isinstance(cmd, EraseCmd):
                    self.set_selection([])
            else:
                self.selecting_for = cmd
        else:
            self.cmd = cmd
            cmd.start()
        self.update_prompt()
        self.canvas.setFocus()

    def end_command(self):
        self.close_group()
        self.cmd = None
        self.selecting_for = None
        self.snap = None
        self.reapply_highlight()
        self.update_props()
        self.update_prompt()

    def cancel(self, keep_selection=False):
        if self.cmd or self.selecting_for:
            self.msg("*İptal*")
            self.close_group()
            self.cmd = None
            self.selecting_for = None
            self.snap = None
        elif not keep_selection:
            self.set_selection([])
        self.canvas.sel_start = None
        self.update_prompt()

    def enter(self):
        if self.selecting_for is not None:
            cmd = self.selecting_for
            self.selecting_for = None
            if not self.selection:
                self.msg("Nesne seçilmedi.")
                self.end_command()
                return
            self.cmd = cmd
            cmd.selection_ready()
            if self.cmd is cmd:
                self.set_selection([])
            self.update_prompt()
            return
        if self.cmd:
            self.cmd.enter()
            self.update_prompt()
            return
        if self.last_cmd:
            self.run_command(self.last_cmd)

    def parse_point(self, s: str):
        s = s.replace(" ", "")
        rel = s.startswith("@")
        if rel:
            s = s[1:]
        base = self.cmd.base() if self.cmd else None
        if base is None and self.cmd and self.cmd.pts:
            base = self.cmd.pts[-1]
        try:
            if "<" in s:
                d, a = s.split("<")
                v = Vec2.from_deg_angle(float(a.replace(",", ".")), float(d.replace(",", ".")))
                rel = True
            elif ";" in s:
                x, y = s.split(";")[:2]
                v = Vec2(float(x.replace(",", ".")), float(y.replace(",", ".")))
            elif s.count(",") in (1, 2):
                parts = s.split(",")
                v = Vec2(float(parts[0]), float(parts[1]))
            else:
                return None
        except ValueError:
            return None
        if rel:
            return (base or Vec2(0, 0)) + v
        return v

    def submit_cmdline(self):
        s = self.cmdline.text().strip()
        self.cmdline.clear()
        if not s:
            self.enter()
            return
        self.msg(f"> {s}")
        if self.cmd is None and self.selecting_for is None:
            self.run_command(s)
            return
        if self.selecting_for is not None:
            if s.upper() in ("T", "ALL", "TÜMÜ"):
                self.select_all_force()
            return
        cmd = self.cmd
        up = s.upper()
        if cmd.option(up):
            self.update_prompt()
            return
        num = None
        if "," not in s and "<" not in s and not s.startswith("@"):
            try:
                num = float(s)
            except ValueError:
                pass
        if num is not None:
            if cmd.numeric and cmd.number(num):
                self.update_prompt()
                return
            base = cmd.base()
            if base is not None:
                cur = self.current_point()
                d = cur - base
                if d.magnitude < 1e-12:
                    d = Vec2(1, 0)
                cmd.point(base + d.normalize(num))
                self.update_prompt()
                return
            if cmd.numeric:
                self.msg("Geçersiz değer.")
                return
        p = self.parse_point(s)
        if p is not None and not cmd.pick_mode():
            cmd.point(p)
            self.update_prompt()
            return
        self.msg("Geçersiz giriş. Nokta: x,y  |  @dx,dy  |  @mesafe<açı  |  veya sayı")

    def select_all_force(self):
        self.set_selection([e.dxf.handle for e in self.msp if e.dxf.handle in self.index])

    # ---------------------------------------------------------- overlay drawing
    def draw_overlay(self, p: qg.QPainter, cv: CADCanvas):
        cur = self.current_point()
        if self.cmd is not None and self.selecting_for is None:
            try:
                self.cmd.preview(p, cv, cur)
            except Exception:
                traceback.print_exc()
        # selection window
        if cv.sel_start is not None and cv.mouse_in:
            a = cv.to_view(cv.sel_start)
            b = cv.mouse
            crossing = b.x() < a.x()
            r = qc.QRectF(a, b).normalized()
            col = qg.QColor(80, 200, 80, 50) if crossing else qg.QColor(60, 120, 255, 50)
            p.setBrush(col)
            p.setPen(qg.QPen(qg.QColor("#9f9") if crossing else qg.QColor("#8af"), 1, qc.Qt.DashLine if crossing else qc.Qt.SolidLine))
            p.drawRect(r)
        if not cv.mouse_in:
            return
        m = cv.to_view(cur) if (self.snap is not None or (self.ortho_on and self.cmd and self.cmd.base() is not None)) else cv.mouse
        # crosshair
        p.setPen(qg.QPen(qg.QColor(255, 255, 255, 200), 1))
        L = 40
        p.drawLine(qc.QPointF(m.x() - L, m.y()), qc.QPointF(m.x() + L, m.y()))
        p.drawLine(qc.QPointF(m.x(), m.y() - L), qc.QPointF(m.x(), m.y() + L))
        if not self.wants_point():
            p.setBrush(qc.Qt.NoBrush)
            p.drawRect(qc.QRectF(m.x() - 5, m.y() - 5, 10, 10))
        if self.snap is not None:
            k, q = self.snap
            v = cv.to_view(q)
            p.setPen(qg.QPen(qg.QColor("#00ff66"), 2))
            p.setBrush(qc.Qt.NoBrush)
            s = 7
            if k == "end":
                p.drawRect(qc.QRectF(v.x() - s, v.y() - s, 2 * s, 2 * s))
            elif k == "mid":
                p.drawPolygon(qg.QPolygonF([qc.QPointF(v.x(), v.y() - s), qc.QPointF(v.x() + s, v.y() + s), qc.QPointF(v.x() - s, v.y() + s)]))
            elif k == "cen":
                p.drawEllipse(v, s, s)
            elif k == "quad":
                p.drawPolygon(qg.QPolygonF([qc.QPointF(v.x(), v.y() - s), qc.QPointF(v.x() + s, v.y()), qc.QPointF(v.x(), v.y() + s), qc.QPointF(v.x() - s, v.y())]))
            elif k == "int":
                p.drawLine(qc.QPointF(v.x() - s, v.y() - s), qc.QPointF(v.x() + s, v.y() + s))
                p.drawLine(qc.QPointF(v.x() - s, v.y() + s), qc.QPointF(v.x() + s, v.y() - s))
            elif k == "perp":
                p.drawLine(qc.QPointF(v.x() - s, v.y() + s), qc.QPointF(v.x() + s, v.y() + s))
                p.drawLine(qc.QPointF(v.x() - s, v.y() + s), qc.QPointF(v.x() - s, v.y() - s))
                p.drawLine(qc.QPointF(v.x() - s, v.y()), qc.QPointF(v.x(), v.y()))
                p.drawLine(qc.QPointF(v.x(), v.y()), qc.QPointF(v.x(), v.y() + s))
            elif k == "near":
                p.drawLine(qc.QPointF(v.x() - s, v.y() - s), qc.QPointF(v.x() + s, v.y() + s))
                p.drawLine(qc.QPointF(v.x() - s, v.y() + s), qc.QPointF(v.x() + s, v.y() - s))
                p.drawLine(qc.QPointF(v.x() - s, v.y() - s), qc.QPointF(v.x() + s, v.y() - s))
                p.drawLine(qc.QPointF(v.x() - s, v.y() + s), qc.QPointF(v.x() + s, v.y() + s))
            else:
                p.drawEllipse(v, s, s)
                p.drawLine(qc.QPointF(v.x() - s, v.y() - s), qc.QPointF(v.x() + s, v.y() + s))
            names = {"end": "Uç nokta", "mid": "Orta nokta", "cen": "Merkez", "quad": "Çeyrek", "int": "Kesişim",
                     "node": "Nokta", "perp": "Dik", "near": "En yakın"}
            p.setPen(qg.QColor("#00ff66"))
            f = p.font()
            f.setPointSize(8)
            p.setFont(f)
            p.drawText(qc.QPointF(v.x() + 10, v.y() - 10), names.get(k, k))

    # ---------------------------------------------------------- layers panel
    def refresh_layers(self):
        self.layer_tree.blockSignals(True)
        self.layer_tree.clear()
        cur = self.cur_layer()
        names = []
        for layer in sorted(self.doc.layers, key=lambda l: l.dxf.name.lower()):
            n = layer.dxf.name
            names.append(n)
            it = qw.QTreeWidgetItem([n, "", ""])
            it.setFlags(it.flags() | qc.Qt.ItemIsUserCheckable)
            it.setCheckState(1, qc.Qt.Checked if layer.is_on() else qc.Qt.Unchecked)
            pm = qg.QPixmap(16, 16)
            pm.fill(aci_qcolor(abs(layer.color)) if not layer.rgb else qg.QColor(*layer.rgb))
            it.setIcon(2, qg.QIcon(pm))
            it.setText(2, str(abs(layer.color)))
            if n == cur:
                f = it.font(0)
                f.setBold(True)
                it.setFont(0, f)
                it.setText(0, "▶ " + n)
            it.setData(0, qc.Qt.UserRole, n)
            self.layer_tree.addTopLevelItem(it)
        self.layer_tree.blockSignals(False)
        self.prop_layer.clear()
        self.prop_layer.addItems(names)
        self.update_title()

    def layer_dbl(self, it, col):
        if it is None:
            return
        n = it.data(0, qc.Qt.UserRole)
        if col == 2:
            layer = self.doc.layers.get(n)
            c = qw.QColorDialog.getColor(aci_qcolor(abs(layer.color)), self, "Katman rengi")
            if c.isValid():
                best = min(range(1, 256), key=lambda i: sum((a - b) ** 2 for a, b in zip(ezcolors.aci2rgb(i), (c.red(), c.green(), c.blue()))))
                layer.color = best if layer.is_on() else -best
                self.set_modified()
                self.full_render()
                self.refresh_layers()
            return
        self.doc.header["$CLAYER"] = n
        self.refresh_layers()
        self.msg(f"Geçerli katman: {n}")

    def layer_changed(self, it, col):
        if col != 1:
            return
        n = it.data(0, qc.Qt.UserRole)
        layer = self.doc.layers.get(n)
        if it.checkState(1) == qc.Qt.Checked:
            layer.on()
        else:
            layer.off()
        self.set_modified()
        self.full_render()

    def new_layer(self):
        n, ok = qw.QInputDialog.getText(self, "Yeni katman", "Katman adı:")
        n = n.strip()
        if ok and n:
            if n in self.doc.layers:
                self.msg("Bu katman zaten var.")
            else:
                self.doc.layers.add(n, color=7)
                self.doc.header["$CLAYER"] = n
                self.set_modified()
                self.refresh_layers()

    # ---------------------------------------------------------- properties panel
    def update_props(self):
        ents = [self.doc.entitydb.get(h) for h in self.selection]
        ents = [e for e in ents if e is not None]
        self.prop_layer.setEnabled(bool(ents))
        self.prop_color.setEnabled(bool(ents))
        self.prop_edit.setEnabled(len(ents) == 1 and ents[0].dxftype() in ("TEXT", "MTEXT", "DIMENSION"))
        if not ents:
            self.prop_info.setText("Seçim yok")
            return
        counts = defaultdict(int)
        for e in ents:
            counts[e.dxftype()] += 1
        lines = [f"<b>{len(ents)} nesne</b>: " + ", ".join(f"{k} ({v})" for k, v in counts.items())]
        if len(ents) == 1:
            e = ents[0]
            t = e.dxftype()
            try:
                if t == "LINE":
                    a, b = Vec2(e.dxf.start), Vec2(e.dxf.end)
                    lines.append(f"Uzunluk: {fmt(a.distance(b), 4)}<br>Açı: {fmt((b - a).angle_deg % 360, 3)}°")
                    lines.append(f"Başlangıç: {fmt(a.x)}, {fmt(a.y)}<br>Bitiş: {fmt(b.x)}, {fmt(b.y)}")
                elif t == "CIRCLE":
                    lines.append(f"Merkez: {fmt(e.dxf.center.x)}, {fmt(e.dxf.center.y)}<br>Yarıçap: {fmt(e.dxf.radius, 4)}<br>Çap: {fmt(2 * e.dxf.radius, 4)}")
                elif t == "ARC":
                    lines.append(f"Yarıçap: {fmt(e.dxf.radius, 4)}<br>Açılar: {fmt(e.dxf.start_angle, 2)}° → {fmt(e.dxf.end_angle, 2)}°")
                elif t == "LWPOLYLINE":
                    pts = [Vec2(p) for p in e.get_points("xy")]
                    L = sum(pts[i].distance(pts[i + 1]) for i in range(len(pts) - 1)) + (pts[-1].distance(pts[0]) if e.closed else 0)
                    lines.append(f"Köşe sayısı: {len(pts)}<br>Uzunluk (düz): {fmt(L, 4)}<br>Kapalı: {'Evet' if e.closed else 'Hayır'}")
                elif t in ("TEXT",):
                    lines.append(f"Metin: {e.dxf.text}<br>Yükseklik: {fmt(e.dxf.height)}")
                elif t == "MTEXT":
                    lines.append(f"Metin: {e.plain_text()[:200]}")
                elif t == "DIMENSION":
                    mv = e.get_measurement()
                    mv = fmt(mv, 4) if isinstance(mv, (int, float)) else "-"
                    lines.append(f"Ölçülen: {mv}<br>Stil: {e.dxf.dimstyle}<br>Yazı: {e.dxf.get('text', '<>') or '<>'}")
                elif t == "INSERT":
                    lines.append(f"Blok: {e.dxf.name}<br>Ekleme: {fmt(e.dxf.insert.x)}, {fmt(e.dxf.insert.y)}")
            except Exception:
                pass
        self.prop_info.setText("<br>".join(lines))
        layers = {e.dxf.layer for e in ents}
        self.prop_layer.setCurrentText(layers.pop() if len(layers) == 1 else "")
        cols = {e.dxf.get("color", 256) for e in ents}
        c = cols.pop() if len(cols) == 1 else None
        i = self.prop_color.findData(c)
        self.prop_color.setCurrentIndex(i if i >= 0 else -1)

    # ---------------------------------------------------------- misc
    def dim_settings(self):
        dlg = DimSettingsDialog(self)
        if dlg.exec() == qw.QDialog.Accepted:
            name, over = dlg.result_values()
            self.doc.header["$DIMSTYLE"] = name
            self.dim_over = over
            self.msg(f"Ölçü stili: {name}" + (f"  (geçersiz kılmalar: {over})" if over else ""))

    def show_help(self):
        qw.QMessageBox.information(self, "Kısayollar", """
<b>Çizim:</b> L çizgi · PL çoklu çizgi · REC dikdörtgen · C daire · A yay · T metin<br>
<b>Ölçü:</b> SD akıllı (sürücü) ölçü · DLI doğrusal · DAL hizalı · DRA yarıçap · DDI çap · DAN açı · D ölçü ayarları<br>
<b>Değiştir:</b> M taşı · CO kopyala · RO döndür · SC ölçekle · MI ayna · O ötele · TR buda · E sil · X patlat<br>
<b>TR Buda:</b> Silinecek parçaya tıklayın (kırmızı önizleme). Boş yere tıklayıp ikinci nokta ile çit çizerseniz çitin kestiği tüm parçalar budanır. G = son budamayı geri al.<br>
<b>SD Akıllı ölçü:</b> 1) sabit referans noktası 2) taşınacak nesnedeki nokta 3) ölçü konumu (H = hizalı) 4) değer.
Nesneler ayrıysa 2. nesne ve bağlı konturu taşınır; ikisi aynı konturdaysa kontur uzatılır/kısaltılır.
Önceden nesne seçerseniz seçili nesneler taşınır. Ölçüye çift tıklayıp değeri değiştirerek geometriyi yeniden sürebilirsiniz (yarıçap/çap dahil).<br>
<b>Diğer:</b> DI mesafe · Z tümünü göster · U geri al<br><br>
<b>Nokta girişi:</b> 100,50 (mutlak) · @20,0 (göreli) · @50&lt;45 (kutupsal) · sadece sayı = imleç yönünde mesafe<br>
<b>Fare:</b> Tekerlek yakınlaştır · Orta tuş sürükle kaydır · Orta tuş çift tık tümünü göster · Sağ tık = Enter<br>
<b>Seçim:</b> Tıkla · Soldan sağa pencere (tamamen içerde) · Sağdan sola kesişim · Shift+tık seçimden çıkar<br>
<b>Tuşlar:</b> Enter/Boşluk = onay/son komutu tekrarla · Esc iptal · Delete sil · F3 nesne yakalama · F8 ortho<br>
Metin veya ölçüye çift tıklayarak yazısını düzenleyebilirsiniz.""")

    def closeEvent(self, ev):
        if not self.ask_save_changes():
            ev.ignore()
            return
        self.settings.setValue("geom", self.saveGeometry())
        ev.accept()

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        self.canvas.dropEvent(ev)


def dark_palette(app):
    app.setStyle("Fusion")
    p = qg.QPalette()
    base, alt, text = qg.QColor("#2b2f36"), qg.QColor("#353a42"), qg.QColor("#e8e8e8")
    p.setColor(qg.QPalette.Window, base)
    p.setColor(qg.QPalette.WindowText, text)
    p.setColor(qg.QPalette.Base, qg.QColor("#22262c"))
    p.setColor(qg.QPalette.AlternateBase, alt)
    p.setColor(qg.QPalette.ToolTipBase, qg.QColor("#ffffdc"))
    p.setColor(qg.QPalette.ToolTipText, qg.QColor("#000"))
    p.setColor(qg.QPalette.Text, text)
    p.setColor(qg.QPalette.Button, alt)
    p.setColor(qg.QPalette.ButtonText, text)
    p.setColor(qg.QPalette.Highlight, qg.QColor("#2f7bd6"))
    p.setColor(qg.QPalette.HighlightedText, qg.QColor("#fff"))
    p.setColor(qg.QPalette.Disabled, qg.QPalette.Text, qg.QColor("#777"))
    p.setColor(qg.QPalette.Disabled, qg.QPalette.ButtonText, qg.QColor("#777"))
    app.setPalette(p)
    app.setStyleSheet("""
        QToolButton:checked { background:#2f7bd6; color:white; border-radius:3px; }
        QToolButton:hover { background:#3c4450; border-radius:3px; }
        QTabWidget::pane { border:0; }
        QTabBar::tab { padding:4px 14px; }
        QDockWidget::title { padding:3px; background:#30353d; }
    """)


def main():
    qw.QApplication.setHighDpiScaleFactorRoundingPolicy(qc.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = qw.QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    dark_palette(app)
    ico = os.path.join(getattr(sys, "_MEIPASS", app_dir()), "kolaycad.ico")
    if os.path.isfile(ico):
        app.setWindowIcon(qg.QIcon(ico))
    w = MainWindow()
    w.show()
    files = [a for a in sys.argv[1:] if a.lower().endswith((".dwg", ".dxf")) and os.path.isfile(a)]
    if files:
        qc.QTimer.singleShot(100, lambda: w.open_file(files[0], ask=False))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
