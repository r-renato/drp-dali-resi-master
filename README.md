# DALI RESI Master (DRP)

Integrazione Home Assistant per le lampade DALI collegate a un gateway RESI DALI
Ethernet, tramite il protocollo ASCII su TCP.

- Lampade acceso/spento, dimmerabili, a bianco regolabile (DT8 Tc), RGB, RGBW e
  RGBWW (DT8 RGBWAF).
- Zone e gruppi di lampade, usabili come una luce sola.
- Relè di alimentazione acceso da solo quando serve una lampada.
- Pulsanti a muro DALI: lo stato si aggiorna in circa un secondo e, se richiesto,
  il pulsante accende anche il relè.
- Pulsanti a muro come eventi, per usarli anche nelle automazioni.
- Avvisi di guasto per ogni lampada, per il bus DALI e per il gateway.
- Tutte le entità in un solo dispositivo, il gateway.

L'integrazione modifica le impostazioni salvate nelle lampade **solo su richiesta** e non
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

    wall_switches:             # pulsanti a muro, uno per gruppo DALI
      - name: "Kitchen wall switch"
        unique_id: "wall_switch_kitchen"
        dali_group: 2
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
| `dali` | impostazioni che l'alimentatore deve avere, vedi [sotto](#impostazioni-degli-alimentatori) |

**Pulsante a muro** (`wall_switches`, facoltativo)

| Chiave | |
|---|---|
| `name` | nome del pulsante; crea `event.…` |
| `unique_id` | identificativo, da non cambiare |
| `dali_group` | gruppo DALI a cui parla il pulsante, 0-15 |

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
- **Luminosità:** 1-100% copre il campo tra il minimo e il massimo impostati in ogni
  lampada: 100% è il suo massimo, 1% il suo minimo.
- **Luminosità di un gruppo:** media delle lampade dimmerabili accese.
- **Messaggi persi:** alcune lampade perdono il primo messaggio dopo una pausa. Se una
  lampada non segue il suo pulsante, il comando viene ripetuto una volta solo a lei.
- **Tocchi ravvicinati:** una domanda sul bus nello stesso istante di un tocco lo distrugge.
  Dopo ogni tocco le letture si fermano per 1,5 secondi, poi riprendono più distanziate. I
  comandi di Home Assistant non aspettano.
- **Pulsanti a muro:** le lampade di ogni pulsante si conoscono dopo la prima
  lettura a relè acceso; da allora sono ricordate. Il pulsante alterna acceso e
  spento per conto suo: dopo un'accensione dal relè, per spegnere può servire un
  tocco in più.

## Pulsanti a muro come eventi

| Entità | Scatta quando |
|---|---|
| `event.<pulsante>` | qualcuno tocca un pulsante di quel gruppo DALI |
| `event.<lampada>_wall_switch` | un pulsante comanda quella lampada |

Lo stato è l'ora dell'ultimo tocco. Gli attributi `command` (`on`, `off` o vuoto se non è
noto) e `dali_group` descrivono il messaggio inviato. Gli eventi delle lampade nascono da
soli, dopo la prima lettura a relè acceso, solo per quelle che sono in un gruppo DALI.

```yaml
triggers:
  - trigger: state
    entity_id: event.kitchen_wall_switch
    not_from: unavailable
    not_to: unavailable
```

- È solo ascolto: il pulsante comanda le sue lampade come sempre. Scatta anche a relè spento.
- Il pulsante alterna acceso e spento per conto suo: conta il tocco, non `command`.
- Due pulsanti sullo stesso gruppo non si distinguono.
- I comandi di Home Assistant e i messaggi di prima dell'avvio non contano come tocchi.

## Avvisi di guasto

| Entità | |
|---|---|
| `binary_sensor.<lampada>_problem` | problema della lampada; il motivo è in `reasons` |
| `binary_sensor.dali_bus_problem` | corto circuito, sovraccarico o alimentazione DALI assente |
| `binary_sensor.dali_gateway_connection` | il gateway risponde |
| `sensor.dali_lamps_with_problems` | quante lampade hanno un problema; quali in `lamps` |

Motivi: `no_answer` (alimentata ma muta da almeno 3 minuti), `lamp_failure` e
`gear_failure` (segnalati dall'alimentatore per almeno 30 secondi a lampada accesa).

- A relè spento una lampada non si può controllare: resta l'ultimo esito, o sconosciuto se
  non c'è ancora.
- A lampada spenta i guasti segnalati dall'alimentatore non contano: alcuni li segnalano
  sempre da spenti. Vale l'ultimo esito a lampada accesa.
- Se il problema è del bus o del gateway, le lampade non vengono incolpate.
- Il bus viene controllato ogni minuto e segnalato alla seconda lettura di fila.

## Impostazioni degli alimentatori

Lo YAML può dire come deve essere impostato ogni alimentatore. L'integrazione legge i valori
e segnala le differenze; le scrive nelle lampade **solo quando lo chiedi**.

```yaml
          - name: "Kitchen dining table lamp"
            unique_id: "kitchen_table"
            address: 10
            color_mode: brightness
            dali:
              min_level: 50
              max_level: 190
              power_on_level: 0
              bus_failure_level: 0
              fade_time: 1
              fade_rate: 45
              groups: [2]
```

| Chiave | |
|---|---|
| `min_level`, `max_level` | limiti, in livelli DALI 1-254 |
| `power_on_level` | livello quando torna corrente: 0-254 o `last` (l'ultimo) |
| `bus_failure_level` | livello se il bus DALI si guasta: 0-254 o `keep` (resta com'è) |
| `fade_time` | dissolvenza in secondi: 0, 0.7, 1, 1.4, 2, 2.8, 4, 5.7, 8, 11.3, 16, 22.6, 32, 45.3, 64, 90.5 |
| `fade_rate` | livelli al secondo tenendo premuto un pulsante: 358, 253, 179, 127, 89, 63, 45, 32, 22, 16, 11, 8, 6, 4, 3 |
| `groups` | gruppi DALI della lampada; `[]` = nessuno |

Tutte facoltative: una voce che manca non viene controllata.

- `sensor.dali_lamps_different_from_yaml` dice quante lampade sono diverse; quali e in che
  cosa sono in `differences`. In `not_read` ci sono quelle ancora da leggere, per esempio
  perché il relè è spento.
- Ogni luce ha gli attributi `lamp_settings` (valori letti, con le stesse chiavi dello YAML) e
  `lamp_settings_differences`.
- `physical_min_level` in una differenza: lo YAML chiede un minimo più basso di quello che
  l'alimentatore può dare.
- I valori si leggono una volta per ogni avvio. Se li cambi con un altro programma, ricarica
  l'integrazione.

Con `power_on_level: 0` nello YAML, quando il relè dà corrente la lampada deve restare spenta.
Alcuni alimentatori si accendono lo stesso, al loro minimo: l'integrazione li spegne dopo uno o
due secondi, a meno che nel frattempo qualcuno abbia acceso la luce.

### Scrivere le impostazioni nelle lampade

- **Una lampada o una zona:** azione `drp_dali_resi_master.apply_settings` sulla luce, da
  Strumenti per sviluppatori > Azioni. La risposta elenca i valori di prima e quelli nuovi.
- **Tutte:** pulsante `button.dali_apply_yaml_settings`. Se qualcosa resta fuori, un errore
  dice quali lampade e perché.

```yaml
action: drp_dali_resi_master.apply_settings
target:
  entity_id: light.kitchen_wall_lamp
```

- Si scrivono solo le voci diverse, e ogni valore viene riletto subito dopo.
- `groups` **non viene mai scritto**: i pulsanti a muro dipendono da quello.
- Le lampade devono avere corrente: i relè non vengono accesi apposta. Non toglierla finché
  la scrittura non è finita.
- Una lampada spenta resta spenta: alcuni alimentatori si accendono quando cambia il minimo, e
  vengono rispenti subito. Può vedersi un breve lampo.
- Per tornare indietro rimetti nello YAML i valori di prima, riavvia e ripeti.

## Aggiornamento

Fai prima un **backup**.

Per tornare dalla 3.1 alla 3.0 senza ripristinarlo, rimetti la cartella della 3.0 e il
vecchio YAML, elimina la voce dell'integrazione da Impostazioni > Dispositivi e servizi
e riavvia: la 3.0 non sa leggere la voce della 3.1, ma la ricrea dallo YAML.

**Dalla 3.3** — sostituisci la cartella e riavvia. Per tornare alla 3.3 basta rimettere la
sua cartella: le impostazioni già scritte restano nelle lampade.

**Dalla 3.2** — sostituisci la cartella e riavvia; il blocco `dali` è facoltativo. La
percentuale di luminosità ora è riferita ai limiti di ogni lampada: controlla scene e
automazioni che impostano un valore. Per tornare alla 3.2 togli `dali`, che non conosce.

**Dalla 3.1** — sostituisci la cartella e riavvia: le nuove entità compaiono da sole. Per
gli eventi dei pulsanti aggiungi `wall_switches` allo YAML. Per tornare alla 3.1 rimetti la
sua cartella e togli `wall_switches`, che non conosce.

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
| `lamp_settings.py` | impostazioni degli alimentatori: confronto con lo YAML e scrittura |
| `button.py` | pulsante che scrive le impostazioni |
| `event.py` | pulsanti a muro come eventi |
| `health.py` | controllo periodico di gateway e bus |
| `binary_sensor.py` | guasti di lampade, bus e gateway |
| `sensor.py` | versione della configurazione, lampade con problemi |
| `config_flow.py` | creazione della voce dallo YAML |
| `brand/` | icona e logo mostrati da Home Assistant |

## Test

```bash
pip install -r requirements_test.txt
pytest
```

I test usano un gateway simulato (`tests/fake_gateway.py`) su una vera connessione
TCP.
