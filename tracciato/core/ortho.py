"""Ortofoto dei prospetti a tile, alla stessa risoluzione di PointCab (5 mm/pixel, tile 5 m = 1000 px).

Per ogni linea di prospetto (p1 → p2, profondità t) la vista guarda verso la normale sinistra, come in
scene.py: s = ascissa lungo la linea, z = quota sul piano 0, d = distanza dalla linea (0 ≤ d ≤ t).

Come si ottiene l'immagine nitida
  1. nessuna interpolazione tra punti: ogni punto colora il suo pixel (z-buffer: vince il più vicino);
  2. filtro anti-trasparenza: un punto molto più lontano dei vicini (interno visto "tra" i punti della
     facciata) viene scartato;
  3. riempimento dei soli buchi interni (chiusura morfologica + colore del vicino più prossimo):
     la sagoma resta quella reale, i vani senza punti restano vuoti;
  4. leggera maschera di contrasto sul colore.
Il lavoro avviene tile per tile (con un bordo di 16 px dai vicini, senza cuciture); la memoria dipende
dal numero di tile e non dai punti.

Cartelle prodotte per ogni vista (<out>/ortofoto/<Vista>/):
  tile/colore/C_*.png          RGB 24 bit
  tile/intensita/L_*.png       grigi + alpha (RGBA)
  tile/profondita/D_*.png      rampa colore della profondità
  tile/quote/E_*.png           profondità in mm, grigi 16 bit (0 = nessun dato)
  immagini/<Vista>_colore|intensita|profondita.png, <Vista>_overview.png
  coordinate/<Vista>-coord.txt (stesso formato di PointCab) e <Vista>.json (matrice, parametri, statistiche)
  report/<Vista>_report.pdf
"""
import json
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from scipy import ndimage

from . import engine

log = logging.getLogger("tracciato.ortho")

TILE_M = 5.0            # lato della tile (m)
RES = 0.005             # m/pixel: come PointCab
HALO = 16               # bordo (px) preso dalle tile vicine per filtri e riempimento
CHUNK = 2_000_000
TILE_BYTES = 8          # per pixel: profondità f32 + RGB + intensità
CANVAS_MAX = 120_000_000


@dataclass
class OrthoParams:
    res: float = RES
    tile_m: float = TILE_M
    margin: float = 1.0          # m oltre gli estremi della linea (s) e oltre le quote min/max
    leak_tol: float = 0.12       # m: oltre questa distanza dai vicini più vicini il punto è "dietro" e si scarta
    leak_win_mm: float = 40.0    # finestra del filtro anti-trasparenza (mm di raggio)
    fill_mm: float = 80.0        # buchi interni chiusi fino a questa dimensione (mm di raggio)
    sharpen: float = 0.5         # 0 = nessuna maschera di contrasto
    memory_frac: float = 0.30    # quota della RAM libera usabile per le tile in memoria

    @property
    def tile_px(self):
        return int(round(self.tile_m / self.res))


def _fmt(v):
    return f"{v:g}"


# ------------------------------------------------------------------ lettura con colore e intensità
def iter_points(path, e57_raw=False):
    """(xyz float64 N×3, rgb uint8 N×3 | None, intensità uint8 N | None, frazione)."""
    ext = Path(path).suffix.lower()
    if ext in (".las", ".laz"):
        import laspy
        with laspy.open(path) as f:
            names = f.header.point_format.dimension_names
            has_rgb = all(d in names for d in ("red", "green", "blue"))
            total = max(int(f.header.point_count), 1)
            done = 0
            for pts in f.chunk_iterator(CHUNK):
                done += len(pts)
                xyz = np.c_[pts.x, pts.y, pts.z]
                rgb = None
                if has_rgb:
                    c = np.c_[pts.red, pts.green, pts.blue].astype(np.uint32)
                    c = c if c.max() > 255 else c * 257          # alcuni software scrivono 8 bit nei campi a 16
                    rgb = (c >> 8).astype(np.uint8)
                inten = None
                if "intensity" in names:
                    iv = np.asarray(pts.intensity, np.uint32)
                    if iv.max() > 0:
                        inten = (iv >> 8 if iv.max() > 255 else iv).astype(np.uint8)
                yield xyz, rgb, inten, done / total
        return
    for c, frac in engine.iter_chunks(path, e57_use_raw=e57_raw):
        yield c, None, None, frac


# ------------------------------------------------------------------ buffer di una tile
class TileBuf:
    __slots__ = ("depth", "rgb", "inten", "n")

    def __init__(self, px):
        self.depth = np.full(px * px, np.inf, np.float32)
        self.rgb = np.zeros((px * px, 3), np.uint8)
        self.inten = np.zeros(px * px, np.uint8)
        self.n = 0


def _zbuf(buf, idx, dep, rgb, inten):
    """Per ogni pixel vince il punto più vicino alla linea di vista."""
    o = np.lexsort((dep, idx))
    i = idx[o]
    first = np.r_[True, i[1:] != i[:-1]]
    sel, ix = o[first], i[first]
    better = dep[sel] < buf.depth[ix]
    sel, ix = sel[better], ix[better]
    buf.depth[ix] = dep[sel]
    if rgb is not None:
        buf.rgb[ix] = rgb[sel]
    if inten is not None:
        buf.inten[ix] = inten[sel]
    buf.n += len(ix)


# ------------------------------------------------------------------ vista
class View:
    def __init__(self, line, z0, zmin, zmax, op: OrthoParams):
        self.line, self.z0, self.op = line, z0, op
        self.p1, self.u, self.n, self.L = line.frame()
        self.t = line.t
        T = op.tile_m
        s_lo, s_hi = -op.margin, self.L + op.margin
        z_lo, z_hi = zmin - z0 - op.margin, zmax - z0 + op.margin
        self.ti0, self.ti1 = int(math.floor(s_lo / T)), int(math.floor(s_hi / T))
        self.tj0, self.tj1 = int(math.floor(z_lo / T)), int(math.floor(z_hi / T))
        self.s_lo, self.s_hi, self.z_lo, self.z_hi = s_lo, s_hi, z_lo, z_hi
        self.nU = self.ti1 - self.ti0 + 1
        self.nV = self.tj1 - self.tj0 + 1
        self.bufs = {}                 # (ti, tj) → TileBuf
        self.points = 0                # punti proiettati nella vista
        self.name = _slug(line.label)

    def accumulate(self, P, rgb, inten):
        op = self.op
        q = P[:, :2] - self.p1
        d = q @ self.n
        m = (d >= 0) & (d <= self.t)
        if not m.any():
            return
        s = q[m] @ self.u
        zr = P[m, 2] - self.z0
        d = d[m]
        k = (s >= self.s_lo) & (s <= self.s_hi) & (zr >= self.z_lo) & (zr <= self.z_hi)
        if not k.any():
            return
        s, zr, d = s[k], zr[k], d[k].astype(np.float32)
        c = rgb[m][k] if rgb is not None else None
        iv = inten[m][k] if inten is not None else None
        px = op.tile_px
        si = np.floor(s / op.res).astype(np.int64)
        zi = np.floor(zr / op.res).astype(np.int64)
        ti, tj = si // px, zi // px
        ti = np.clip(ti, self.ti0, self.ti1)
        tj = np.clip(tj, self.tj0, self.tj1)
        self.points += len(d)
        pidx = (px - 1 - (zi % px)) * px + (si % px)
        tk = (ti - self.ti0) * self.nV + (tj - self.tj0)
        o = np.argsort(tk, kind="stable")
        tk_s = tk[o]
        cuts = np.r_[0, np.flatnonzero(np.diff(tk_s)) + 1, len(tk_s)]
        for a, b in zip(cuts[:-1], cuts[1:]):
            sl = o[a:b]
            key = (int(ti[sl[0]]), int(tj[sl[0]]))
            buf = self.bufs.get(key)
            if buf is None:
                buf = self.bufs[key] = TileBuf(px)
            _zbuf(buf, pidx[sl], d[sl], None if c is None else c[sl], None if iv is None else iv[sl])


def _slug(s):
    return "".join(ch if ch.isalnum() else "-" for ch in str(s)).strip("-") or "x"


# ------------------------------------------------------------------ rifinitura di una tile
def _padded(view, key, grid_px, what):
    """Tile + bordo HALO preso dai vicini (se presenti nei buffer)."""
    ti, tj = key
    px = view.op.tile_px
    size = px + 2 * HALO
    if what == "depth":
        out = np.full((size, size), np.inf, np.float32)
    elif what == "rgb":
        out = np.zeros((size, size, 3), np.uint8)
    else:
        out = np.zeros((size, size), np.uint8)
    for dj in (-1, 0, 1):
        for di in (-1, 0, 1):
            b = view.bufs.get((ti + di, tj + dj))
            if b is None:
                continue
            arr = getattr(b, what).reshape((px, px, 3) if what == "rgb" else (px, px))
            # riga immagine: tj+1 è sopra (righe prime)
            y0, y1 = HALO - dj * px, HALO - dj * px + px
            x0, x1 = HALO + di * px, HALO + di * px + px
            ys0, ys1 = max(y0, 0), min(y1, size)
            xs0, xs1 = max(x0, 0), min(x1, size)
            if ys0 >= ys1 or xs0 >= xs1:
                continue
            out[ys0:ys1, xs0:xs1] = arr[ys0 - y0:ys1 - y0, xs0 - x0:xs1 - x0]
    return out


def _ellipse(r):
    r = max(int(r), 1)
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def finish_tile(depth, rgb, inten, op: OrthoParams):
    """Anti-trasparenza → chiusura dei buchi interni → maschera di contrasto. Restituisce le immagini
    finali sulla tile padded e la maschera di validità (post riempimento)."""
    valid = np.isfinite(depth)
    stats = {"raw_valid": int(valid[HALO:-HALO, HALO:-HALO].sum())}
    if op.leak_tol > 0 and valid.any():
        big = np.where(valid, depth, np.float32(1e6)).astype(np.float32)
        near = cv2.erode(big, _ellipse(op.leak_win_mm / 1000 / op.res))
        valid &= ~(depth > near + np.float32(op.leak_tol))
    fill_px = max(int(round(op.fill_mm / 1000 / op.res)), 1)
    v8 = valid.astype(np.uint8)
    closed = cv2.morphologyEx(v8, cv2.MORPH_CLOSE, _ellipse(fill_px))
    holes = (closed > 0) & ~valid
    if holes.any() and valid.any():
        iy, ix = ndimage.distance_transform_edt(~valid, return_distances=False, return_indices=True)
        hy, hx = iy[holes], ix[holes]
        rgb[holes] = rgb[hy, hx]
        inten[holes] = inten[hy, hx]
        depth[holes] = depth[hy, hx]
        valid |= holes
    if op.sharpen > 0 and valid.any():
        m = valid.astype(np.float32)
        bm = cv2.GaussianBlur(m, (0, 0), 1.2)
        f = rgb.astype(np.float32) * m[..., None]
        blur = cv2.GaussianBlur(f, (0, 0), 1.2) / np.maximum(bm, 1e-3)[..., None]
        sh = rgb.astype(np.float32) + op.sharpen * (rgb.astype(np.float32) - blur)
        rgb = np.where(valid[..., None], np.clip(sh, 0, 255), 255).astype(np.uint8)
        fi = inten.astype(np.float32) * m
        bi = cv2.GaussianBlur(fi, (0, 0), 1.2) / np.maximum(bm, 1e-3)
        inten = np.where(valid, np.clip(inten + op.sharpen * (inten - bi), 0, 255), 255).astype(np.uint8)
    return depth, rgb, inten, valid, stats


# ------------------------------------------------------------------ scrittura
def _imwrite(path, img, rgb=False, params=None):
    """cv2.imwrite che regge anche i percorsi non ASCII."""
    a = cv2.cvtColor(img, cv2.COLOR_RGB2BGR) if rgb and img.ndim == 3 and img.shape[2] == 3 else img
    if rgb and img.ndim == 3 and img.shape[2] == 4:
        a = cv2.cvtColor(img, cv2.COLOR_RGBA2BGRA)
    ok, buf = cv2.imencode(".png", a, params or [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise IOError(f"Scrittura PNG fallita: {path}")
    Path(path).write_bytes(buf.tobytes())


def _ramp(depth_norm, valid):
    """Rampa colore (vicino = rosso → lontano = blu) come la mappa delta di PointCab."""
    g = np.clip((1.0 - depth_norm) * 255, 0, 255).astype(np.uint8)
    col = cv2.applyColorMap(g, cv2.COLORMAP_JET)             # BGR
    col = cv2.cvtColor(col, cv2.COLOR_BGR2RGB)
    col[~valid] = 255
    return col


def ramp_colors(n=256):
    g = np.linspace(255, 0, n).astype(np.uint8).reshape(1, -1)
    return cv2.cvtColor(cv2.applyColorMap(g, cv2.COLORMAP_JET), cv2.COLOR_BGR2RGB)[0]


# ------------------------------------------------------------------ elaborazione di una vista
def render_view(view: View, root: Path, op: OrthoParams, hooks, have_rgb, have_int, info_extra):
    """Tutte le tile della vista sono in memoria (view.bufs): rifinitura, scrittura, immagini assemblate."""
    px = op.tile_px
    name = view.name
    vdir = root / name
    dirs = {k: vdir / v for k, v in {"colore": "tile/colore", "intensita": "tile/intensita",
                                      "profondita": "tile/profondita", "quote": "tile/quote",
                                      "immagini": "immagini", "coordinate": "coordinate", "report": "report"}.items()}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    # intervallo di profondità per la rampa: percentili sul campione dei pixel validi
    samp = []
    for b in view.bufs.values():
        v = b.depth[np.isfinite(b.depth)]
        if len(v):
            samp.append(v[:: max(1, len(v) // 40000)])
    if not samp:
        return None
    samp = np.concatenate(samp)
    d_lo, d_hi = (float(x) for x in np.percentile(samp, [2, 98]))
    d_hi = max(d_hi, d_lo + 0.05)

    keys = sorted(view.bufs, key=lambda k: (k[1], k[0]))
    # canvas assemblato (eventualmente ridotto)
    f = min(1.0, math.sqrt(CANVAS_MAX / max((view.nU * px) * (view.nV * px), 1)))
    ts = max(int(round(px * f)), 1)
    f = ts / px
    W, H = view.nU * ts, view.nV * ts
    canvas = {"colore": np.full((H, W, 3), 255, np.uint8), "intensita": np.full((H, W), 255, np.uint8),
              "profondita": np.full((H, W, 3), 255, np.uint8)}
    hist = np.zeros(60, np.int64)
    hist_edges = np.linspace(0, view.t, 61)
    st = {"raw_valid": 0, "final_valid": 0, "tiles": 0}
    tiles_meta = []
    pad_idx = {}
    for n, key in enumerate(keys):
        hooks.check()
        ti, tj = key
        depth = _padded(view, key, px, "depth")
        rgb = _padded(view, key, px, "rgb")
        inten = _padded(view, key, px, "inten")
        if not have_rgb:                                   # senza colore: grigio dall'intensità o dalla profondità
            if have_int:
                rgb[:] = inten[..., None]
            else:
                g = np.clip((depth - d_lo) / (d_hi - d_lo), 0, 1)
                rgb[:] = (255 - np.nan_to_num(g, nan=0, posinf=1) * 200).astype(np.uint8)[..., None]
        if not have_int:
            inten[:] = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        depth, rgb, inten, valid, s = finish_tile(depth, rgb, inten, op)
        c = slice(HALO, HALO + px)
        depth, rgb, inten, valid = depth[c, c], rgb[c, c], inten[c, c], valid[c, c]
        nv = int(valid.sum())
        st["raw_valid"] += s["raw_valid"]
        st["final_valid"] += nv
        if nv == 0:
            continue
        st["tiles"] += 1
        # istogramma delle profondità
        hh, _ = np.histogram(depth[valid], bins=hist_edges)
        hist += hh
        s0, z0t = ti * op.tile_m, tj * op.tile_m
        tname = f"{st['tiles'] - 1:03d}_{_fmt(s0)}_{_fmt(z0t)}"
        col = np.where(valid[..., None], rgb, 255).astype(np.uint8)
        gray = np.where(valid, inten, 255).astype(np.uint8)
        dn = np.clip((depth - d_lo) / (d_hi - d_lo), 0, 1)
        dcol = _ramp(np.where(valid, dn, 0), valid)
        _imwrite(dirs["colore"] / f"C_{tname}.png", col, rgb=True)
        _imwrite(dirs["intensita"] / f"L_{tname}.png",
                 np.dstack([gray, gray, gray, np.where(valid, 255, 0).astype(np.uint8)]), rgb=True)
        _imwrite(dirs["profondita"] / f"D_{tname}.png", dcol, rgb=True)
        mm = np.where(valid, np.clip(depth * 1000, 1, 65535), 0).astype(np.uint16)
        _imwrite(dirs["quote"] / f"E_{tname}.png", mm)
        # incolla nel canvas (ridotto se serve)
        r0, c0 = (view.tj1 - tj) * ts, (ti - view.ti0) * ts
        def sm(a, interp=cv2.INTER_AREA):
            return a if ts == px else cv2.resize(a, (ts, ts), interpolation=interp)
        canvas["colore"][r0:r0 + ts, c0:c0 + ts] = sm(col)
        canvas["intensita"][r0:r0 + ts, c0:c0 + ts] = sm(gray)
        canvas["profondita"][r0:r0 + ts, c0:c0 + ts] = sm(dcol)
        tiles_meta.append({"name": tname, "ti": ti, "tj": tj, "s0": s0, "z0": z0t, "valid_px": nv})
        del depth, rgb, inten, valid, col, gray, dcol, mm
        hooks.progress("ortho", (n + 1) / len(keys))

    if not st["tiles"]:
        return None
    # ritaglio sull'area utile + margine di 0,5 m
    any_px = (canvas["colore"] < 250).any(2)
    rows, cols = np.where(any_px)
    mg = int(0.5 / (op.res / f))
    r0, r1 = max(rows.min() - mg, 0), min(rows.max() + mg + 1, H)
    c0, c1 = max(cols.min() - mg, 0), min(cols.max() + mg + 1, W)
    crop = (r0, r1, c0, c1)
    imgs = {k: v[r0:r1, c0:c1] for k, v in canvas.items()}
    res_img = op.res / f
    dpi = 25.4 / (res_img * 1000)
    png_params = [cv2.IMWRITE_PNG_COMPRESSION, 3]
    paths = {}
    for k, a in imgs.items():
        p = dirs["immagini"] / f"{name}_{k}.png"
        _imwrite(p, a, rgb=(a.ndim == 3), params=png_params)
        paths[k] = p
    # metadati dpi: PNG senza pHYs va bene; la scala reale è nel json
    info = {
        "vista": name, "etichetta": view.line.label, "lunghezza_m": round(view.L, 3),
        "profondita_m": view.t, "risoluzione_mm": round(res_img * 1000, 3),
        "tile_px": px, "tile_m": op.tile_m, "tile_scritte": st["tiles"],
        "punti_proiettati": view.points, "pixel_validi_grezzi": st["raw_valid"],
        "pixel_validi_finali": st["final_valid"],
        "profondita_rampa_m": [round(d_lo, 3), round(d_hi, 3)],
        "dimensioni_px": [int(imgs["colore"].shape[1]), int(imgs["colore"].shape[0])],
        "dimensioni_m": [round(imgs["colore"].shape[1] * res_img, 3), round(imgs["colore"].shape[0] * res_img, 3)],
        "colore_rgb": bool(have_rgb), "intensita": bool(have_int),
    }
    info.update(info_extra)
    # coordinate in stile PointCab (coordinate del file: x,y mondo; z assoluta)
    _write_coord(dirs["coordinate"] / f"{name}-coord.txt", view, op, tiles_meta, name)
    # json
    p1, u, n_ = view.p1, view.u, view.n
    meta = dict(info)
    meta.update({
        "p1": p1.round(4).tolist(), "p2": (p1 + u * view.L).round(4).tolist(),
        "direzione_vista": n_.round(6).tolist(), "z0_assoluta": view.z0,
        "ritaglio_immagine_px": [int(x) for x in crop],
        "tile": tiles_meta, "istogramma_profondita": {"bordi": hist_edges.round(3).tolist(), "conteggi": hist.tolist()},
        "parametri": {"leak_tol": op.leak_tol, "leak_win_mm": op.leak_win_mm, "fill_mm": op.fill_mm,
                      "sharpen": op.sharpen},
    })
    (dirs["coordinate"] / f"{name}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"dir": vdir, "dirs": dirs, "paths": paths, "info": info, "meta": meta,
            "hist": (hist_edges, hist), "tiles": tiles_meta, "view": view, "ramp": (d_lo, d_hi),
            "imgs": imgs, "res_img": res_img}


def _write_coord(path, view, op, tiles_meta, name):
    p1, u = view.p1, view.u
    n = view.n

    def corner(s, z):
        xy = p1 + u * s
        return xy[0], xy[1], z + view.z0

    lines = ["Images coordinates", ""]
    T = op.tile_m
    for t in tiles_meta:
        s0, z0 = t["s0"], t["z0"]
        lb, rb, lu, ru = corner(s0, z0), corner(s0 + T, z0), corner(s0, z0 + T), corner(s0 + T, z0 + T)
        lines += [f"Tile Name = ./tile/colore/C_{t['name']}.png",
                  "Left Bottom  Corner: x = %.6f ; y = %.6f ; z = %.6f" % lb,
                  "Right Upper  Corner: x = %.6f ; y = %.6f ; z = %.6f" % ru,
                  "Left Upper   Corner: x = %.6f ; y = %.6f ; z = %.6f" % lu,
                  "Right Bottom Corner: x = %.6f ; y = %.6f ; z = %.6f" % rb, ""]
    lines += ["Layout Information", "Version = 1.000000",
              f"Number of Tiles U = {view.nU}", f"Number of Tiles V = {view.nV}", "View = Prospetto",
              "Unit = meter", f"Resolution = {op.res:.15f}", f"Tile Size = {op.tile_m:.15f}",
              f"Depth Domain = {view.t:.15f}", "BackgroundColor = #ffffffff",
              f"View Direction = {n[0]:.9f} {n[1]:.9f} 0",
              f"Line P1 = {p1[0]:.6f} {p1[1]:.6f}", f"Line Length = {view.L:.6f}",
              f"Plane Zero Z = {view.z0:.6f}"]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ orchestrazione
def run_ortho(input_path, out_root, lines, z0, bbox, title="RILIEVO", op: OrthoParams = None, hooks=None,
              make_pdf=True, source_name=None):
    """Genera l'ortofoto di ogni linea `lines` (scene.Line di tipo prospetto) in out_root/ortofoto/<Vista>/.

    Restituisce l'elenco degli elaborati (uno per vista), nel formato usato dall'interfaccia."""
    op = op or OrthoParams()
    hooks = hooks or engine.Hooks()
    lines = [ln for ln in lines if ln.kind == "prospetto"]
    if not lines:
        return []
    from .logs import memory_info
    mem = memory_info()
    avail = mem[1] if mem else 6 * 1024 ** 3
    budget = avail * op.memory_frac
    views = [View(ln, z0, bbox[2], bbox[5], op) for ln in lines]
    # memoria: le tile si allocano solo dove arrivano punti; stima prudente = metà delle tile del riquadro
    est = 0.5 * sum(v.nU * v.nV for v in views) * op.tile_px ** 2 * TILE_BYTES
    if est > 2 * budget:
        k = math.sqrt(est / (2 * budget))
        px2 = max(int(op.tile_px / k), 200)
        op = OrthoParams(**{**op.__dict__, "res": op.tile_m / px2})
        log.warning(f"Scena molto estesa: risoluzione portata a {op.res * 1000:.1f} mm/pixel per stare in memoria")
        views = [View(ln, z0, bbox[2], bbox[5], op) for ln in lines]
    px = op.tile_px
    root = Path(out_root) / "ortofoto"
    root.mkdir(parents=True, exist_ok=True)
    seen = {}
    for v in views:
        v.name = f"Prospetto_{v.name}"
        seen[v.name] = seen.get(v.name, 0) + 1
        if seen[v.name] > 1:
            v.name += f"_{seen[v.name]}"
    log.info(f"Ortofoto: {len(views)} viste a {op.res * 1000:g} mm/px, tile {op.tile_m:g} m ({px} px)")
    outputs = []
    e57_raw = Path(input_path).suffix.lower() == ".e57"
    hooks.stage("ortho_read")
    have_rgb = have_int = False
    n = 0
    for xyz, rgb, inten, frac in iter_points(str(input_path), e57_raw):
        hooks.check()
        ok = np.isfinite(xyz).all(axis=1)
        if not ok.all():
            xyz = xyz[ok]
            rgb = rgb[ok] if rgb is not None else None
            inten = inten[ok] if inten is not None else None
        have_rgb |= rgb is not None
        have_int |= inten is not None
        n += len(xyz)
        for v in views:
            v.accumulate(xyz, rgb, inten)
        hooks.progress("ortho_read", frac)
    hooks.stage("ortho")
    for v in views:
        res = render_view(v, root, op, hooks, have_rgb, have_int,
                          {"file_origine": source_name or Path(input_path).name, "punti_file": n})
        if res is None:
            log.warning(f"{v.name}: nessun punto nella vista, saltata")
            continue
        if make_pdf:
            from . import ortho_report
            res["pdf"] = ortho_report.build(res, title, op)
        outputs.append(_as_output(res, make_pdf))
        v.bufs.clear()
        log.info(f"{v.name}: {res['info']['tile_scritte']} tile, {res['info']['dimensioni_m'][0]:.1f}×"
                 f"{res['info']['dimensioni_m'][1]:.1f} m a {res['info']['risoluzione_mm']:g} mm/px")
    return outputs


def _as_output(res, make_pdf):
    info = res["info"]
    return {"kind": "ortofoto", "label": f"Ortofoto {info['etichetta']}",
            "png": str(res["paths"]["colore"]), "paper": f"{info['dimensioni_m'][0]:.1f}×{info['dimensioni_m'][1]:.1f} m",
            "pdf": str(res["pdf"]) if res.get("pdf") else None, "dir": str(res["dir"]),
            "info": {k: info[k] for k in ("lunghezza_m", "risoluzione_mm", "tile_scritte", "punti_proiettati")}}
