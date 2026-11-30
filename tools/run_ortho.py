"""Prova da riga di comando dell'ortofoto: python tools/run_ortho.py <nuvola.las> <cartella_output> [anteprima.json]

Senza anteprima.json calcola anteprima e linee guida (4 prospetti dell'edificio) dalla nuvola."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracciato.core import engine, ortho, preview, scene  # noqa: E402


def main():
    src, out = sys.argv[1], sys.argv[2]
    pv = json.load(open(sys.argv[3])) if len(sys.argv) > 3 else None
    if pv is None:
        full = preview.build_preview(src)
        pv = {k: full[k] for k in ("bbox", "angle", "suggest", "guides")}
    lines = [scene.Line.from_dict(f) for f in pv["guides"]["fronts"]]
    t0 = time.perf_counter()
    hooks = engine.Hooks(progress=lambda s, f: None, stage=lambda n: print("»", n) if n else None)
    outs = ortho.run_ortho(src, out, lines, pv["suggest"]["z0"], pv["bbox"], title="STUDIO FABIO", hooks=hooks,
                           source_name=Path(src).name)
    print(f"{len(outs)} viste in {time.perf_counter() - t0:.1f} s")
    for o in outs:
        print(o["label"], o["png"], o["pdf"], o["info"])


if __name__ == "__main__":
    main()
