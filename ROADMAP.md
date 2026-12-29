---
repo: LightYagamiDeveloper/bot-lite-downloader
tags: [roadmap]
---
# Roadmap

## Obiettivo

Bot Telegram self-hosted per scaricare media, con dashboard web.

Stato al 2026-11-17. Le voci sotto riassumono i candidati di [SPEC.md](SPEC.md)
e le priorità di manutenzione: proposte senza date né impegni di consegna, da
confermare prima di implementarle.

## Fatto recente

- Versione 1.2.0 (README), Python 3.12+, licenza MIT.
- 2026-11-21: rianalisi senza soppressioni. `ruff check` e
  `ruff format --check` a esito 0, `pytest` con 152 test superati,
  `bandit -r botlite` con 0 issue. Rimossi i pragma di coverage e corretti i
  rami non sicuri nella validazione initData e nella pubblicazione del brano
  audio.

## In corso

- PR #73 aperta: Node 26 per i test JavaScript.
- Docker Scout e Sonar da rilanciare (piano di manutenzione del 22/12).

## Prossimi passi

1. **Codacy Grade A e qualità del codice**: mantenere 0 issue e rispettare le
   convenzioni docstring D204 / D401 / CCN nei moduli `botlite/` e `tests/`.
2. **Hardening Telegram WebApp**: validazione continua dei dati di
   inizializzazione con finestra anti-replay HMAC-SHA256 e parsing rigoroso
   dei parametri.
3. **Ottimizzazione streaming audio e voice**: transcodifica ffmpeg asincrona
   in pipeline con buffer di memoria limitato.
4. **Isolamento Docker e sessioni**: esecuzione rootless in container e
   rimozione di sessioni persistenti da ambienti non fidati.
5. Rafforzare i controlli di rilascio e mantenere una soglia di copertura.
6. Aggiungere copertura d'integrazione per il trasporto Telegram.
7. Valutare una coda di download persistente e quote per utente.
8. Valutare il passaggio dell'immagine Docker e della CI a Python 3.15, ora
   che i wheel compatibili sono disponibili.
9. Migliorare l'accessibilità della dashboard.

## Problemi noti

- Copertura e controlli di rilascio da rafforzare; le cifre vecchie in
  `SPEC.md` sono istantanee datate, non lo stato attuale della CI.
- Test d'integrazione del trasporto Telegram mancanti.
- Docker Scout e Sonar da rilanciare.

## Blocchi

- Token del bot Telegram per le prove reali.
- Python 3.15: dipende dalla disponibilità dei wheel.

## Fuori ambito

- Supporto a gruppi Telegram aperti/non approvati (policy restrittiva con
  allowlist esplicita).
