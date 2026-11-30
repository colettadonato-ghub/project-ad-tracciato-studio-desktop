"""Report PDF dell'ortofoto di una vista (matplotlib, nessuna dipendenza in più): copertina con i dati,
colore, intensità, profondità con legenda, statistiche con istogramma e mappa delle tile. A4 orizzontale."""
import logging
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from . import render
from .. import __app_name__, __version__

log = logging.getLogger("tracciato.ortho_report")

PW, PH = 297.0, 210.0          # A4 orizzontale (mm)
MARGIN = 14.0
BLUE = "#4F86B8"
GREY = "#737373"
IMG_MAX = 3200                 # lato lungo massimo delle immagini nel PDF (px)


def _fit(img):
    h, w = img.shape[:2]
    f = min(1.0, IMG_MAX / max(h, w))
    if f < 1:
        img = cv2.resize(img, (int(w * f), int(h * f)), interpolation=cv2.INTER_AREA)
    return img


class _Page:
    """Pagina in millimetri: l'origine è in basso a sinistra, come sulla carta."""

    def __init__(self, pdf, heading, n, today):
        import matplotlib.pyplot as plt
        self.plt = plt
        self.fig = plt.figure(figsize=(PW / 25.4, PH / 25.4), dpi=100)
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_xlim(0, PW)
        self.ax.set_ylim(0, PH)
        self.ax.axis("off")
        self.pdf = pdf
        self.text(MARGIN, PH - 16, heading, size=11, bold=True)
        self.ax.plot([MARGIN, PW - MARGIN], [PH - 20] * 2, color=BLUE, lw=1.0)
        self.ax.plot([MARGIN, PW - MARGIN], [14] * 2, color=BLUE, lw=1.0)
        self.text(PW / 2, 9, f"Creato da {__app_name__} {__version__} · {today}", size=7, color=GREY, ha="center")
        self.text(PW - MARGIN, 9, f"Pagina {n}", size=7, color=GREY, ha="right")

    def text(self, x, y, s, size=10, bold=False, color="black", ha="left", va="baseline"):
        self.ax.text(x, y, s, fontsize=size, fontweight="bold" if bold else "normal", color=color, ha=ha, va=va)

    def kv(self, x, y, rows, w=55, size=9, lead=5.6):
        for k, v in rows:
            self.text(x, y, k, size=size, bold=True, color=GREY)
            self.text(x + w, y, str(v), size=size)
            y -= lead

    def image(self, img, x, y, w, h, interp="antialiased"):
        self.ax.imshow(img, extent=(x, x + w, y, y + h), aspect="auto", interpolation=interp,
                       cmap="gray" if img.ndim == 2 else None, vmin=0, vmax=255, zorder=1)
        self.ax.set_xlim(0, PW)
        self.ax.set_ylim(0, PH)

    def close(self):
        self.pdf.savefig(self.fig)
        self.plt.close(self.fig)


def build(res, title, op):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.patches import Rectangle

    info, meta = res["info"], res["meta"]
    name = info["vista"]
    path = Path(res["dirs"]["report"]) / f"{name}_report.pdf"
    today = datetime.now().strftime("%d.%m.%Y")
    imgs, res_img = res["imgs"], res["res_img"]
    n = {"i": 0}

    def num():
        n["i"] += 1
        return n["i"]

    with PdfPages(str(path), metadata={"Title": f"{title} — Ortofoto {info['etichetta']}",
                                       "Author": f"{__app_name__} {__version__}"}) as pdf:
        # ---------------- copertina
        pg = _Page(pdf, "Ortofoto", num(), today)
        pg.text(MARGIN, PH - 50, str(title), size=26, bold=True)
        pg.text(MARGIN, PH - 62, f"Prospetto {info['etichetta']}", size=15)
        cov = info["pixel_validi_finali"] / max(info["dimensioni_px"][0] * info["dimensioni_px"][1], 1) * 100
        pg.kv(MARGIN, PH - 84, [
            ("File di origine:", info.get("file_origine", "")),
            ("Data elaborazione:", today),
            ("Risoluzione:", f"{info['risoluzione_mm']:g} mm/pixel"),
            ("Tile:", f"{info['tile_px']} × {info['tile_px']} px ({info['tile_m']:g} × {info['tile_m']:g} m) · "
                      f"{info['tile_scritte']} scritte"),
            ("Dimensione vista:", f"{info['dimensioni_m'][0]:.2f} × {info['dimensioni_m'][1]:.2f} m "
                                  f"({info['dimensioni_px'][0]} × {info['dimensioni_px'][1]} px)"),
            ("Lunghezza prospetto:", f"{info['lunghezza_m']:.2f} m"),
            ("Profondità analizzata:", f"{info['profondita_m']:.1f} m dalla linea di vista"),
            ("Punti nel prospetto:", f"{info['punti_proiettati']:,}".replace(",", ".")),
            ("Colore RGB / intensità:", f"{'sì' if info['colore_rgb'] else 'no'} / {'sì' if info['intensita'] else 'no'}"),
            ("Copertura (nel riquadro):", f"{cov:.1f} %"),
        ], w=60, size=10, lead=6.4)
        th = _fit(imgs["colore"])
        th_h, th_w = th.shape[:2]
        k = min(95 / th_w, 120 / th_h)
        pg.image(th, PW - MARGIN - th_w * k, PH - 30 - th_h * k, th_w * k, th_h * k)
        pg.close()

        # ---------------- immagini
        def image_page(key, heading, ramp=False):
            pg = _Page(pdf, heading, num(), today)
            a = imgs[key]
            rgb = a if a.ndim == 3 else a
            h, w = rgb.shape[:2]
            bottom = 22 + (16 if ramp else 0)
            avail_w, avail_h = PW - 2 * MARGIN, PH - 26 - bottom
            k = min(avail_w / w, avail_h / h)               # mm di pagina per pixel dell'immagine
            dw, dh = w * k, h * k
            x0, y0 = MARGIN + (avail_w - dw) / 2, bottom + (avail_h - dh) / 2
            pg.image(_fit(rgb), x0, y0, dw, dh)
            pg.ax.add_patch(Rectangle((x0, y0), dw, dh, fill=False, ec="#999999", lw=0.5, zorder=2))
            m_per_mm = res_img / k                           # metri reali per mm di carta
            L = render.nice_step(min(dw * 0.4, 80) * m_per_mm)
            L_mm = L / m_per_mm
            bx, by = x0 + 5, y0 + 6
            pg.ax.add_patch(Rectangle((bx - 2, by - 4), L_mm + 18, 11, fc="white", ec="none", alpha=0.85, zorder=3))
            pg.ax.plot([bx, bx + L_mm], [by, by], color="black", lw=0.8, zorder=4)
            for i in range(5):
                xx = bx + L_mm * i / 4
                pg.ax.plot([xx, xx], [by, by + (2.4 if i in (0, 4) else 1.3)], color="black", lw=0.8, zorder=4)
            pg.text(bx, by + 3.4, "0", size=7, bold=True)
            pg.text(bx + L_mm + 1.5, by - 0.9, f"{L:g} m", size=7, bold=True)
            pg.text(x0 + dw, y0 - 4, f"Scala 1:{m_per_mm * 1000:.0f} su questa pagina · {info['risoluzione_mm']:g} mm/pixel",
                    size=7, color=GREY, ha="right")
            if ramp:
                from .ortho import ramp_colors
                d_lo, d_hi = res["ramp"]
                strip = np.repeat(ramp_colors(256)[None, :, :], 8, axis=0)
                rx, rw, ry = MARGIN, PW - 2 * MARGIN, 24
                pg.image(strip, rx, ry, rw, 5, interp="nearest")
                pg.ax.add_patch(Rectangle((rx, ry), rw, 5, fill=False, ec="black", lw=0.6, zorder=3))
                for i in range(6):
                    v = d_lo + (d_hi - d_lo) * i / 5
                    pg.text(rx + rw * i / 5, ry - 4.2, f"{v:.2f}", size=7, bold=True, ha="center")
                pg.text(rx + rw, ry + 7, "profondità [m]: rosso = vicino · blu = lontano", size=7, color=GREY, ha="right")
            pg.close()

        image_page("colore", f"Prospetto {info['etichetta']} — colore")
        image_page("intensita", f"Prospetto {info['etichetta']} — intensità")
        image_page("profondita", f"Prospetto {info['etichetta']} — profondità", ramp=True)

        # ---------------- statistiche
        pg = _Page(pdf, "Statistiche", num(), today)
        edges, counts = res["hist"]
        tot = max(int(counts.sum()), 1)
        cum = np.cumsum(counts) / tot
        centers = 0.5 * (edges[:-1] + edges[1:])
        mean = float((centers * counts).sum() / tot)
        sd = float(np.sqrt(((centers - mean) ** 2 * counts).sum() / tot))
        med = float(np.interp(0.5, cum, centers))
        raw, fin = info["pixel_validi_grezzi"], info["pixel_validi_finali"]
        dens = info["punti_proiettati"] / max(raw * res_img ** 2, 1e-9)
        pg.text(MARGIN, PH - 30, "Statistiche generali:", size=11, bold=True)
        pg.kv(MARGIN, PH - 38, [
            ("Punti nel prospetto:", f"{info['punti_proiettati']:,}".replace(",", ".")),
            ("Pixel con dato (grezzi):", f"{raw:,}".replace(",", ".")),
            ("Pixel dopo riempimento:", f"{fin:,}".replace(",", ".")),
            ("Superficie con dato:", f"{fin * res_img ** 2:.1f} m²"),
            ("Densità media:", f"{dens:,.0f} punti/m²".replace(",", ".")),
        ], w=52, lead=5.4)
        pg.kv(138, PH - 38, [
            ("Profondità media:", f"{mean:.3f} m"),
            ("Profondità mediana:", f"{med:.3f} m"),
            ("Deviazione standard:", f"{sd:.3f} m"),
            ("Rampa colore:", f"{res['ramp'][0]:.2f} … {res['ramp'][1]:.2f} m"),
            ("Filtri:", f"anti-trasparenza {meta['parametri']['leak_tol'] * 100:.0f} cm · riempimento "
                        f"{meta['parametri']['fill_mm']:g} mm"),
        ], w=44, lead=5.4)
        pg.text(MARGIN, PH - 70, "Distribuzione delle profondità", size=9, bold=True)
        hax = pg.fig.add_axes([MARGIN / PW + 0.04, 24 / PH, 0.50, 0.44])
        hax.bar(centers, counts, width=np.diff(edges) * 0.95, color="#1F4FA3")
        hax.axvspan(res["ramp"][0], res["ramp"][1], color="#F5A623", alpha=0.18, label="intervallo rampa colore")
        hax.set_xlabel("Profondità dalla linea di vista [m]", fontsize=8)
        hax.set_ylabel("Pixel [n.]", fontsize=8)
        hax.tick_params(labelsize=7)
        hax.grid(alpha=0.25)
        hax.legend(frameon=False, fontsize=7)
        for s in ("top", "right"):
            hax.spines[s].set_visible(False)
        # mappa delle tile
        tiles, view = res["tiles"], res["view"]
        gx, gy, gw, gh = 190, 28, PW - MARGIN - 190, 105
        pg.text(gx, gy + gh + 3, f"Mappa delle tile ({len(tiles)})", size=9, bold=True)
        cell = min(gw / view.nU, gh / view.nV)
        ox = gx + (gw - cell * view.nU) / 2
        full = info["tile_px"] ** 2
        for t in tiles:
            i, j = t["ti"] - view.ti0, view.tj1 - t["tj"]
            fill = t["valid_px"] / full
            pg.ax.add_patch(Rectangle((ox + i * cell, gy + gh - (j + 1) * cell), cell, cell,
                                      fc=(1 - 0.75 * fill, 1 - 0.55 * fill, 1 - 0.15 * fill), ec="#4d4d4d", lw=0.4))
            pg.text(ox + (i + 0.5) * cell, gy + gh - (j + 0.5) * cell + 0.8, t["name"].split("_")[0], size=5.5, ha="center")
            pg.text(ox + (i + 0.5) * cell, gy + gh - (j + 0.5) * cell - 2.6, f"{fill * 100:.0f}%", size=4.5, ha="center")
        pg.text(gx, gy - 4, f"Ogni tile: {info['tile_m']:g} × {info['tile_m']:g} m · % = pixel con dato", size=6.5, color=GREY)
        pg.close()
    return path
