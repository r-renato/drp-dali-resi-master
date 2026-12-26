# DALI RESI Master (DRP)

Integrazione Home Assistant per le lampade DALI collegate a un gateway RESI DALI
Ethernet, tramite il protocollo ASCII su TCP.

- Lampade acceso/spento, dimmerabili, a bianco regolabile (DT8 Tc), RGB, RGBW e
  RGBWW (DT8 RGBWAF).
- Zone e gruppi di lampade, usabili come una luce sola.
- Relè di alimentazione acceso da solo quando serve una lampada.
- Pulsanti a muro DALI: lo stato si aggiorna in circa un secondo e, se richiesto,
  il pulsante accende anche il relè.
- Tutte le entità in un solo dispositivo, il gateway.

L'integrazione **non modifica mai** le impostazioni salvate nelle lampade e non
invia comandi ai gruppi DALI, che restano riservati ai pulsanti a muro: li legge
soltanto, per sapere quali lampade comanda ogni pulsante.

Richiede Home Assistant 2026.12 o successivo.

## Installazione

Con HACS: aggiungi `https://github.com/r-renato/drp-dali-resi-master` come
repository personalizzato di tipo *Integrazione* e installa.

A mano: copia `custom_components/drp_dali_resi_master` nella cartella
`custom_components` della configurazione.

Poi scrivi la configurazione nello YAML e riavvia.

## Configurazione

Si configura **solo nello YAML**, che viene riletto a ogni riavvio.

```yaml
# Storico della configurazione
#   1.0.0  2026-12-25  prima versione
drp_dali_resi_master:
  - name: "DALI RESI Master"
    version: "1.0.0"
    host: 192.168.7.5
    port: 502
    scan_interval: 60

    lamps:                     # lampade fuori dalle zone
      - name: "Living emergency lamp"
        unique_id: "living_emergency"
        address: 30
        color_mode: color_temp

    zones:
      - name: "Kitchen"
        unique_id: "zone_kitchen"
        switch: switch.kitchen_power
        wall_switch_power: true
        lamps:
          - name: "Kitchen wall lamp"
            unique_id: "kitchen_wall"
            address: 16
            color_mode: onoff
          - name: "Kitchen dining table lamp"
            unique_id: "kitchen_table"
            address: 10
            color_mode: brightness
          - name: "Kitchen pillar lamp"
            unique_id: "kitchen_pillar"
            address: 20
            color_mode: rgb
        groups:
          - name: "Kitchen tavolo"
            unique_id: "group_kitchen_table"
            lamps: [10, 20]
```

**Gateway**

| Chiave | |
|---|---|
| `name` | nome del dispositivo |
| `version` | versione della tua configurazione, mostrata in un sensore di diagnostica |
| `host`, `port` | indirizzo del gateway; la porta predefinita è 502 |
| `scan_interval` | secondi tra due letture di una lampada (predefinito 30, minimo 5) |
| `timeout` | attesa massima di una risposta, in secondi (predefinito 3) |

**Zona**

| Chiave | |
|---|---|
| `name` | nome della zona |
| `unique_id` | se c'è, crea la luce `light.zone_…` con tutte le lampade della zona |
| `switch` | relè che alimenta le lampade |
| `wall_switch_power` | `true`: a relè spento, toccare un pulsante a muro accende il relè e le sue lampade |
| `lamps` | lampade della zona |
| `groups` | gruppi, con `name`, `unique_id` e gli indirizzi delle lampade; creano `light.group_…` |

**Lampada**

| Chiave | |
|---|---|
| `name`, `unique_id` | nome e identificativo: non cambiare l'`unique_id`, o la luce diventa un'altra |
| `address` | indirizzo breve DALI, 0-63 |
| `color_mode` | `onoff`, `brightness`, `color_temp`, `rgb`, `rgbw` o `rgbww` |
| `scan_interval` | solo se diverso da quello del gateway |
| `min_kelvin`, `max_kelvin` | intervallo di una lampada `color_temp` (predefinito 1000-10000) |

Una lampada può stare in più gruppi della sua zona. Una lampada tolta dallo YAML
sparisce da Home Assistant al riavvio.

## Comportamento

- **Relè spento:** lampade, gruppi e zone risultano spenti e si possono accendere.
  L'integrazione accende il relè, aspetta le lampade e accende solo quelle
  richieste, spegnendo le altre che si accendono da sole con l'alimentazione. Il
  relè non viene mai spento. Se lo accendi tu, le lampade restano come sono.
- **Relè non raggiungibile:** le sue luci sono non disponibili.
- **Attributi:** `power_supply` (`on`/`off`) e `power_supply_entity` indicano il
  relè; `lamp_dali_groups` i gruppi DALI letti dalla lampada; `group_entities` le
  lampade di una zona o di un gruppo.
- **Lampade `onoff`:** in un gruppo portato al 30% vengono accese e basta.
- **Luminosità di un gruppo:** media delle lampade dimmerabili accese.
- **Messaggi persi:** alcune lampade perdono il primo messaggio dopo una pausa. Se una
  lampada non segue il suo pulsante, il comando viene ripetuto una volta solo a lei.
- **Pulsanti a muro:** le lampade di ogni pulsante si conoscono dopo la prima
  lettura a relè acceso; da allora sono ricordate. Il pulsante alterna acceso e
  spento per conto suo: dopo un'accensione dal relè, per spegnere può servire un
  tocco in più.

## Aggiornamento

Fai prima un **backup**.

Per tornare dalla 3.1 alla 3.0 senza ripristinarlo, rimetti la cartella della 3.0 e il
vecchio YAML, elimina la voce dell'integrazione da Impostazioni > Dispositivi e servizi
e riavvia: la 3.0 non sa leggere la voce della 3.1, ma la ricrea dallo YAML.

**Dalla 3.0** — sostituisci la cartella dell'integrazione, passa al nuovo formato
YAML mantenendo gli stessi `unique_id` e riavvia. Le luci conservano `entity_id`,
nome, storico e area; i dispositivi delle singole lampade spariscono. Le automazioni
che usano il *dispositivo* di una lampada, e non la luce, vanno rifatte.

**Dalla 1** (`drp_light_dali_master`) — elimina la vecchia cartella, rinomina la
chiave dello YAML in `drp_dali_resi_master` e riavvia. Le entità passano alla nuova
integrazione con lo stesso `entity_id`.

Il vecchio formato con `lights`, `slave` e `switch_constraint` funziona ancora, ma
senza zone, gruppi e pulsanti a muro.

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
| `config.py` | formato dello YAML e controlli |
| `coordinator.py` | lettura e comandi di una lampada |
| `power.py` | relè di alimentazione |
| `bus_monitor.py` | ascolto dei pulsanti a muro |
| `light.py` | lampade, zone e gruppi |
| `sensor.py` | versione della configurazione |
| `config_flow.py` | creazione della voce dallo YAML |

## Test

```bash
pip install -r requirements_test.txt
pytest
```

I test usano un gateway simulato (`tests/fake_gateway.py`) su una vera connessione
TCP.
