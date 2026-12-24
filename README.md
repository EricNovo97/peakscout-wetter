# peakscout-wetter

Wetter- und Schneedaten für «Wohin morgen?» auf [peakscout.ch](https://peakscout.ch).
`wetter.py` läuft fünfmal am Tag und schreibt `morgen.json`. Alle Werte ohne Gewähr.

## Quellen

- Wetter: [MeteoSchweiz](https://www.meteoschweiz.admin.ch), Lokalprognosen, CC BY 4.0. Zusammengefasst pro Skigebiet.
- Schnee: [WSL-Institut für Schnee- und Lawinenforschung SLF](https://www.slf.ch), CC BY 4.0.
  Die Schneehöhe pro Skigebiet ist unsere Schätzung aus den Messstationen im Umkreis, keine Messung des SLF.

## Felder in `morgen.json`

`stand`: Zeitpunkt der Prognose. Pro Gebiet `schnee` (cm, geschätzt) auf `hoehe` (m) und pro Tag:
`sonne` (Stunden, 9 bis 16 Uhr), `nass` (mm), `boe` (km/h), `temp` (°C), `neu` (cm Neuschnee bis 9 Uhr).
