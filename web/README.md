# Web pública (prototip)

Pàgina estàtica que mostra els indicadors del datamart sense consultar la base de dades.

1. Exporta les dades (amb el Docker en marxa i el venv actiu, des de l'arrel del projecte):

       python web/export.py

   Escriu `web/data/dades.json` a partir de les vistes `dw.v_*` i de `f_reserva_dia` i `f_episodi_tensio`.

2. Prova-la en local (el navegador no deixa llegir el JSON obrint l'HTML directament):

       python -m http.server 8000 --directory web

   i obre http://localhost:8000

3. Per publicar-la, n'hi ha prou de servir la carpeta `web/` (GitHub Pages, Vercel...).
   El pas següent és automatitzar l'ETL + exportació un cop al dia (p. ex. GitHub Actions).
