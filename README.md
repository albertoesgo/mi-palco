# Mi Palco

App personal de deportes (PWA): Real Madrid (fútbol y baloncesto), Unicaja y Philadelphia 76ers.

- Agenda con hora de España y dónde verlo (DAZN, Movistar Plus+, Prime Video, League Pass).
- Fichas de partido: alineaciones sobre el campo, eventos, estadísticas y jugadores.
- Probabilidad de victoria con un modelo Elo propio, forma reciente y cara a cara.
- Sigue cualquier equipo y competición (LaLiga, Premier, Serie A, Bundesliga, Ligue 1, Liga Portugal,
  Champions, Europa League, Liga Endesa, Euroliga, EuroCup y NBA) y mira todos los partidos por día.
- Fichas de jugador con estadísticas de la temporada, tiro, avanzadas (TS%, eFG%, +/-, ratios) y últimos partidos.
- Marcadores, alineaciones y estadísticas en directo al abrir un partido (ESPN y Euroliga).
- Instalable en el móvil: en Safari, Compartir → Añadir a pantalla de inicio.

## Cómo se actualiza

El workflow `.github/workflows/deploy.yml` se ejecuta en cada push a `main` y todos los días
a las 7:42 y 23:42 (hora de Madrid). Ejecuta `build.py`, que descarga los datos de ESPN,
la Euroliga y acb.com, y publica el sitio en GitHub Pages. Los datos generados
(`data.json`, `logos.json`, `details/`, `matches/`, `players/`) no se guardan en el repositorio.

Para lanzarlo a mano: pestaña Actions → «Datos y despliegue» → Run workflow.

## Archivos

- `index.html`: la app (HTML, CSS y JS sin dependencias).
- `sw.js` y `manifest.webmanifest`: lo que la hace instalable y usable sin conexión.
- `build.py`: genera los datos, el Elo y las fichas.
- `tv_overrides.json`: canales confirmados a mano por partido (por ejemplo `"laliga:<id>": {"tv": ["movistar"]}`).

## En local

```bash
pip install beautifulsoup4 pillow
python3 build.py --out .
python3 -m http.server 8000   # abre http://localhost:8000
```
