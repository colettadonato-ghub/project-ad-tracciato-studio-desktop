# AD - Tracciato Studio Pro — Contesto tecnico sviluppo

> Ultimo aggiornamento: 2026-11-30  
> Versione app: 0.3.3  
> File principale: `desktop-lite-app/`

---

## 1. Architettura generale

```
desktop-lite-app/
├── tracciato/
│   ├── app.py            # entry-point Eel (server Python + UI WebView)
│   ├── core/
│   │   ├── engine.py     # 🔑 algoritmo point cloud → pianta (voxel, raster, CV)
│   │   ├── pipeline.py   # orchestrazione: Params, run_job, export DXF/PDF
│   │   ├── worker.py     # processo separato (multiprocessing) per l'elaborazione
│   │   ├── store.py      # persistenza sessione (JSON in AppData)
│   │   └── logs.py       # logging strutturato su file
│   └── ui/
│       ├── index.html    # UI principale (parametri, drop zone)
│       ├── app.js        # logica UI: readParams, applyParams, eventi
│       └── styles.css
├── build.bat             # PyInstaller → dist/AD-Tracciato-Studio-Pro/AD-Tracciato-Studio-Pro.exe
├── tracciato.spec        # spec PyInstaller
└── requirements.txt
```

**Stack**: Python 3.10+, Eel (WebView), OpenCV, NumPy, laspy/pylas, ezdxf, reportlab.  
**Distribuzione**: `.exe` standalone via PyInstaller — nessun Python richiesto sul PC cliente.

---

## 2. Pipeline di elaborazione

```
LAS/E57 → load_bands_streaming → allineamento → build_plan → export DXF + PDF
```

### 2.1 `Params` (pipeline.py)

| Campo | Default | Note |
|---|---|---|
| `cut` | 1.10 m | altezza piano di sezione |
| `scale` | 100 | scala di stampa |
| `detail` | `"alta"` | risoluzione raster |
| `align` | `True` | auto-allineamento muri a 0/90° |
| `max_wall` | 0.55 m | spessore massimo muro |
| `min_room` | 1.0 m² | area minima vano |
| `high_band` | 0.35 m | fascia sotto soffitto per footprint |
| `floor_z` | `None` | quota pavimento forzata |
| `ceil_z` | `None` | quota soffitto forzata |
| `survey_type` | `"interno"` | tipo rilievo: `interno` / `esterno` / `multipiano` |

### 2.2 `build_plan` (engine.py) — fasce Z

Per un file con `floor_z = F`, `ceil_z = C`, `H = C - F`:

| Fascia | Range Z | Uso |
|---|---|---|
| `cut` | F + cut ± 0.05 m | sezione principale (muri) |
| `low` | F + 0.25 … F + 0.60 m | davanzali finestre |
| `high` | C - high_band … C | footprint struttura (soffitto) |

### 2.3 Logica wall detection

```
survey_type == "esterno":
    footprint = fill_thickness(cut)   # perimetro diretto dalla sezione
    walls     = footprint (con kernel 0.20 m invece di 0.05 m)

survey_type in ("interno", "multipiano"):
    footprint = fill_thickness(high)  # dal soffitto
    # Fallback 1: se high_pixels < max(100, cut_pixels // 20)
    #   → footprint = fill_thickness(cut)   [soffitto non scansionato]
    walls = bitwise_and(fill_thickness(cut), dilate(footprint, 0.04))
    # Fallback 2: se wall_polys vuota dopo bitwise_and
    #   → walls = fill_thickness(cut) diretto [cut grezzo]
```

**Bug fix applicato (2026-11-23)**: `Grid.raster()` ora fa `np.clip(ix, 0, w-1)` / `np.clip(iy, 0, h-1)` prima di `np.add.at` per evitare `IndexError` quando dopo la rotazione di allineamento i punti escono di 1-2 px dalla bounding box.

---

## 3. Tipi di rilievo (`survey_type`)

| Tipo | Caso d'uso | Comportamento pipeline |
|---|---|---|
| `interno` | appartamento, ufficio, negozio | standard: cut @ 1.10 m, footprint da soffitto |
| `esterno` | facciata, perimetro edificio | cut @ 1.00 m, footprint diretto da cut, kernel morfo 0.20 m |
| `multipiano` | edificio a più livelli | come interno, pronto per slice per piano (TODO: floor selector) |

Implementato su:
- `pipeline.py` → `Params.survey_type`, `engine_args()` adatta `cut` e `high_band`
- `engine.py` → `build_plan` branchia su `survey_type`
- `index.html` → selettore `<select id="pSurveyType">` + campo piano nascosto `fieldFloorN`
- `app.js` → `readParams()` / `applyParams()`, `updateSurveyUI()`, listener change

---

## 4. UI — campi parametri

| ID elemento | Tipo | Descrizione |
|---|---|---|
| `pSurveyType` | select | tipo rilievo (vedi §3) |
| `fieldFloorN` | div nascosto | piano da estrarre (solo multipiano) |
| `pCut` | range slider | altezza sezione (0.5–3.0 m) |
| `pCutNum` | number input | stesso valore di pCut, editabile direttamente |
| `vCut` | span | valore leggibile (es. "1,10 m") |
| `pDetail` | select | risoluzione raster |
| `pAlign` | checkbox | auto-allineamento |
| `pSection` | checkbox | punti sezione in DXF |
| `pWall` | number | spessore max muro |
| `pRoom` | number | area min vano |
| `pBand` | number | fascia alta (high_band) |
| `pFloor` / `pCeil` | number | quote forzate pavimento/soffitto |

`pCut` e `pCutNum` sono **sincronizzati bidirezionalmente** via `syncCut(val)`.  
Quando `pSurveyType` cambia, `updateSurveyUI()` aggiorna hint, visibilità `fieldFloorN` e aggiusta `pCut` di default.

---

## 5. File di sessione / AppData

```
C:\Users\<user>\AppData\Local\Tracciato\
├── tracciato.log          # log rotante
└── session.json           # ultimi parametri usati (auto-restore)
```

Sicuro da cancellare per reset pulito (non contiene dati di output).

---

## 6. Rebuild exe

```bat
cd C:\personale\piattaforma-studio-tecnico\desktop-lite-app
rmdir /s /q dist build
rmdir /s /q tracciato\__pycache__ tracciato\core\__pycache__ tracciato\ui\__pycache__
build.bat
```

> ⚠️ Cancellare sempre `__pycache__` prima del rebuild: PyInstaller può includere `.pyc` stale e non vedere le modifiche ai sorgenti.

Output: `dist\AD-Tracciato-Studio-Pro\AD-Tracciato-Studio-Pro.exe` (standalone, copiabile su qualsiasi PC Windows).

---

## 7. Test di regressione

```bat
dist\AD-Tracciato-Studio-Pro\AD-Tracciato-Studio-Pro-CLI.exe --selftest
```

Output atteso (appartamento_prova.las interno):
```
✔ selftest OK — 4 vani, 75.28 m², 4.8 s
```

---

## 8. Problemi noti / TODO

| # | Stato | Descrizione |
|---|---|---|
| 1 | ✅ risolto | `Nessun muro rilevato` per H > 8 m (soffitto fuori fascia) |
| 2 | ✅ risolto | `IndexError: index out of bounds` a cut < 0.80 m dopo rotazione |
| 3 | ✅ implementato | Selettore tipo rilievo (interno/esterno/multipiano) in UI |
| 4 | 🔄 in progress | Output `esterno`: 0 vani attesi, ma perimetro da verificare qualitativamente |
| 5 | 📋 TODO | `multipiano`: floor selector, slice automatica per livello Z |
| 6 | 📋 TODO | Aggiungere `survey_type` nei metadati JSON di output |
| 7 | 📋 TODO | Viewer anteprima pianta integrato nell'UI |

---

## 9. Stato del repository (2026-11-30)

- `develop`: tutto il lavoro è qui, pubblicato su origin (ultimo commit al momento della nota: `9545496`).
- `release/0.3.0`: creato da `develop` al commit `c332bb0` (versione 0.3.0). Dopo di allora `develop` ha ricevuto altre correzioni (area di lavoro della sagoma, muri a linea singola, scritta tolta) che il branch di release **non** contiene.
- Tag `v0.3.0`: esiste solo in locale. Il push è fallito (probabilmente i tag non sono consentiti dalla sessione), quindi su GitHub non c'è ancora.
- `main`: non toccato, ha ancora il nome e il codice vecchi.

## 10. Lavoro fatto (0.3.0 e successivi)

- Rinomina in "AD - Tracciato Studio Pro" (eseguibili `AD-Tracciato-Studio-Pro.exe` e `-CLI.exe`), versione 0.3.0.
- Output: sottocartella `AAAA-MM-GG_HH-MM` per ogni elaborazione; scala selezionabile, predefinita 1:1 (PNG fuori formato calibrati, PDF in scala standard che entra in A0); PNG a 300 dpi.
- Tavole più pulite: senza linee di quota, barra di scala, lati della sagoma e scritte interne; DXF senza contorni dei vani né quote. Le misure di porte e finestre restano opzionali.
- Qualità della sagoma: area di lavoro limitata ai prospetti (nel riferimento dei muri), tetto dei pixel adattato alla RAM, copertura piena, muri disegnati come linee singole nitide.
- Viewer: linee di sezione e prospetto bloccate di default, sbloccabili una a una o in gruppo, con trascinamento, spostamento ortogonale, frecce e coordinate numeriche; assi cartesiani con origine e quota 0 impostabili; colore reale RGB per i LAS; pannelli laterali apribili e chiudibili.

## 11. Da verificare / ancora aperto

- **Verifiche limitate**: provato solo su nuvole sintetiche e in un browser di prova, non su rilievi reali né nell'app completa. La qualità reale della sagoma va controllata rielaborando un rilievo vero.
- **Colore**: funziona solo per LAS/LAZ con RGB. Per E57 non è ancora letto.
- **Linee nere interne**: possono essere muri, ma anche arredi alti. Possibile filtro di lunghezza minima (soglia da decidere).
- **Origine degli assi**: serve solo a leggere le coordinate nel viewer, non cambia gli elaborati. La scala del DXF resta in metri.
- **Passi da decidere**: ripubblicare il tag, ricreare `release/0.3.0` dall'ultimo `develop` oppure aprire una 0.3.1, merge su `main`, valutare l'ortofoto a colori per i prospetti.

## 12. Ortofoto dei prospetti (a tile, come PointCab)

Analisi di PointCab Origins 4.2 (cartella `test-lav/Orthophotos`): tile 1000×1000 px a 5 mm/px (5 m di lato),
un pixel per punto senza interpolazione, layer separati (colore C, intensità L, delta D, dati E `.qdim`),
`*-coord.txt` con gli angoli 3D di ogni tile, PDF multi-pagina con statistiche.

Implementato in `tracciato/core/ortho.py` (+ `ortho_report.py` per il PDF, solo matplotlib):
- risoluzione 5 mm, tile 5 m, z-buffer per pixel (vince il punto più vicino alla linea di vista) con colore RGB e intensità;
- filtri: anti-trasparenza (scarta i punti > 12 cm dietro i vicini entro 40 mm), riempimento dei buchi interni (chiusura 80 mm, la sagoma non cresce), maschera di contrasto 0,5;
- elaborazione tile per tile con bordo di 16 px dai vicini; una sola passata sul file, tile allocate dove ci sono punti; se la scena è enorme la risoluzione scende con avviso;
- attivo da `SceneParams.ortho` (casella «Ortofoto a colori dei prospetti» in modalità esterno) o da `python tools/run_ortho.py <nuvola> <cartella>`.

Cartelle prodotte: `<elaborazione>/ortofoto/Prospetto_<n>/{tile/{colore,intensita,profondita,quote},immagini,coordinate,report}`.
Parametri tarati su `test-lav/studio-fabio` (LAS rado, 5 M punti): `fill_mm=80`, `leak_win_mm=40`, `leak_tol=0.12`.
Non fatto: colore per E57 (iter_points non lo legge), esportazione `.qdim`/DXF/DWG, ortofoto per le sezioni.
