# DALI RESI Master (DRP)

Integrazione Home Assistant per le lampade DALI collegate a un gateway RESI DALI
Ethernet, tramite il protocollo ASCII su TCP.

- Gateway e lampade si configurano dall'interfaccia di Home Assistant.
- Lampade acceso/spento, dimmerabili, a bianco regolabile (DT8 Tc), RGB, RGBW e
  RGBWW (DT8 RGBWAF).
- Riconnessione automatica al gateway.
- Lampade alimentate da un interruttore: risultano non disponibili, e non vengono
  lette, finché l'interruttore è spento.

Richiede Home Assistant 2026.12 o successivo.

## Installazione

Con HACS: aggiungi `https://github.com/r-renato/drp-dali-resi-master` come
repository personalizzato di tipo *Integrazione*, installa e riavvia.

A mano: copia `custom_components/drp_dali_resi_master` nella cartella
`custom_components` della configurazione e riavvia.

Poi, da **Impostazioni > Dispositivi e servizi**, aggiungi l'integrazione,
indica host e porta del gateway e aggiungi una lampada per ogni indirizzo breve
DALI (0-63).

## Aggiornamento dalla versione 1 (YAML)

La versione 3 ha un nuovo dominio: `drp_dali_resi_master` al posto di
`drp_light_dali_master`.

1. Fai un backup della configurazione.
2. Elimina la cartella `custom_components/drp_light_dali_master` e installa la
   nuova, `custom_components/drp_dali_resi_master`.
3. In `configuration.yaml` rinomina la chiave `drp_light_dali_master:` in
   `drp_dali_resi_master:`, lasciando invariato il contenuto.
4. Riavvia: gateway e lampade vengono importati una volta sola. Le entità passano
   alla nuova integrazione con lo stesso `entity_id`, lo storico e le
   personalizzazioni.
5. Controlla che ci siano tutte le lampade, poi rimuovi il blocco
   `drp_dali_resi_master` dallo YAML e riavvia.

Se avevi provato la versione 2, segui gli stessi passi e alla fine elimina la voce
della vecchia integrazione da **Impostazioni > Dispositivi e servizi**.

Per tornare alla versione 1, ripristina il backup del punto 1.

### Cosa cambia nel comportamento

| | Versione 1 | Versione 3 |
|---|---|---|
| Cambio di colore senza luminosità | porta la lampada al massimo | mantiene il livello attuale |
| Luminosità | valore 0-255 inviato così com'è | convertita nella scala DALI 0-254 |
| Lampada che non risponde | resta disponibile | non disponibile dopo 3 letture a vuoto |
| Comando non riuscito | solo nel log | errore mostrato da Home Assistant |
| `color_mode` `hs`, `xy`, `white`, `unknown` | accettati ma mai implementati | importati come `brightness` |

Le lampade importate mantengono l'intervallo 1000-10000 K della versione 1: si può
restringere a quello reale modificando la lampada.

## Problemi

Per vedere tutte le richieste e le risposte del gateway:

```yaml
logger:
  logs:
    custom_components.drp_dali_resi_master: debug
```

Se il gateway risponde solo a richieste lente, l'integrazione se ne accorge e
passa ai tempi della versione 1, segnalandolo nel log.

## Struttura

| File | Contenuto |
|---|---|
| `resi_client.py` | trasporto TCP: coda, tentativi, riconnessione |
| `resi_gateway.py` | comandi e risposte DALI del gateway |
| `coordinator.py` | lettura e comandi di una lampada |
| `light.py` | entità luce |
| `config_flow.py` | configurazione e importazione dello YAML |

## Test

```bash
pip install -r requirements_test.txt
pytest
```

I test usano un gateway simulato (`tests/fake_gateway.py`) su una vera connessione
TCP.
