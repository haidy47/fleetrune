# Fleetrune

**Real-time fleet health, safety and compliance, streamed on Condense.**

[![CI](https://github.com/haidy47/workspace/actions/workflows/ci.yml/badge.svg)](https://github.com/haidy47/workspace/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776ab)
![Kafka on Condense](https://img.shields.io/badge/streaming-Kafka%20on%20Condense-231f20)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

Fleetrune watches a mixed fleet of 50 diesel trucks and electric vans driving around Bengaluru. It turns
a raw stream of vehicle telemetry into a handful of clear incidents, each with the right action for the
driver, the workshop and the operations desk. Most health incidents land minutes before the vehicle's own
fault code would. Every stage is a separate app on [Condense](https://www.zeliot.in/), connected by Kafka
topics, and a live dashboard shows the fleet, the incidents and the pipeline itself.

Built for **Configure 2026**, the mobility hackathon by Zeliot and Bosch MPS, by team **zoon**.

> **All data is synthetic.** Every vehicle, driver, zone and event is simulated. Only the road geometry
> is real (© OpenStreetMap contributors, ODbL). Nothing here touches a real vehicle.

## Contents
- [The problem](#the-problem)
- [How Fleetrune solves it](#how-fleetrune-solves-it)
- [Architecture](#architecture)
- [The dashboard](#the-dashboard)
- [Scenarios](#scenarios)
- [Detection rules](#detection-rules)
- [Quick start (local, no Kafka)](#quick-start-local-no-kafka)
- [Configuration](#configuration)
- [Deploying to Condense](#deploying-to-condense)
- [Deploying elsewhere](#deploying-elsewhere)
- [HTTP API](#http-api)
- [Topics and message contracts](#topics-and-message-contracts)
- [Reliability](#reliability)
- [Testing](#testing)
- [Project layout](#project-layout)
- [Limitations](#limitations)
- [Future scope](#future-scope)
- [Security](#security)
- [Data and attribution](#data-and-attribution)
- [Licence](#licence)

## The problem
A fleet operations desk is flooded with signals but starved of decisions.

1. **Alert fatigue.** A telematics platform fires an alert for every threshold crossing, harsh brake and
   geofence event. One overheating truck can produce dozens of alerts in a few minutes, and operators
   learn to ignore them.
2. **Too late to act.** The vehicle's ECU raises a fault code (for example P0217, engine over-temperature)
   only once the damage is starting. By then the choice is a tow or a breakdown on the road.
3. **Signals live in silos.** Engine readings, driver behaviour, battery health and zone rules sit in
   different tools. Nobody joins "coolant is rising" with "the driver ignored the last message" and
   "the nearest workshop is 4 km away".
4. **No closed loop.** Even when someone notices, telling the driver, booking the workshop and checking
   that the driver actually stopped are manual steps that get lost.
5. **Compliance is reactive.** School-zone speeding and heavy trucks in no-entry zones usually turn up in
   a report after the fine has arrived.

## How Fleetrune solves it
| Problem | What Fleetrune does |
|---|---|
| Alert fatigue | Correlates everything about one vehicle and one problem into **a single incident** that updates over time. The dashboard shows the live ratio of raw detections to incidents. |
| Too late to act | Fits a short trend to coolant, oil pressure and battery-pack temperature and **forecasts the time to the limit**, so the warning goes out before the fault code. The dashboard reports the median lead time. |
| Signals in silos | Each incident carries an **evidence chain** joining the forecast, the independent threshold rule, the fault code, zone events and the driver's reaction, with the stages each piece passed through. |
| No closed loop | Every incident **dispatches** a driver notice, a workshop work order and an ops summary. The simulated drivers react; the engine tracks whether they stopped and **escalates** to critical when a notice is ignored. |
| Reactive compliance | Geofence checks every position against school zones (time-of-day speed cap) and a heavy-vehicle no-entry zone, and raises a compliance incident **while the vehicle is still there**. |

### An incident's life
```
Opened (warning) ─► driver told ─► mitigated (driver stopped) ─► resolved
        │                │
        │                └─► ignored ─► escalated (critical) ─► fault code ─► resolved after repair
        └─► confirmed by the threshold rule (via Merge) ─► marked "corroborated"
```
- **Opened** when a forecast, threshold rule, fault code, zone breach or a burst of harsh driving says so.
- **Corroborated** when Merge pairs a health prediction with an independent threshold alert of the same type.
- **Mitigated** when the vehicle has stopped after the notice. **Escalated** if it keeps driving or the fault code fires.
- **Resolved** when the readings recover or the vehicle is charged.
- **Prevented failure** is counted when an incident warned the driver and the fault code never fired.

## Architecture
Nine Condense nodes, built from three apps, connected by ten Kafka topics. Every topic and consumer group
carries the team prefix `zoon_`.

```mermaid
flowchart LR
  SIM["Simulator<br/>fr-sim (input)"] -->|zoon_can_vendor| NORM["Normalise<br/>fr-transform"]
  NORM -->|zoon_telemetry| ENR["Enricher<br/>fr-transform"]
  ENR -->|zoon_events_raw| RTR["Router<br/>fr-transform"]
  ENR -->|zoon_telemetry_enriched| THR["Threshold rule<br/>fr-transform"]
  ENR -->|zoon_telemetry_enriched| GEO["Geofence<br/>fr-transform"]
  RTR -->|zoon_events_health| MRG["Merge<br/>fr-transform"]
  THR -->|zoon_alerts_thermal| MRG
  RTR -->|zoon_events_safety + health| INC["Incident engine<br/>fr-transform"]
  THR -->|zoon_alerts_thermal| INC
  GEO -->|zoon_events_geofence| INC
  MRG -->|zoon_events_context| INC
  ENR -->|zoon_telemetry_enriched| INC
  ENR -->|zoon_telemetry_enriched| DASH["Dashboard<br/>fr-dash (output, HTTPS)"]
  INC -->|zoon_ops: incidents, dispatch| DASH
  INC -->|zoon_ops: driver notices| SIM
  DASH <-->|zoon_ops: commands, acks| SIM
```

| Stage | Node | `APP_ROLE` | Reads | Writes | Job |
|---|---|---|---|---|---|
| Simulator | fr-sim | `sim` | control, dispatch | can.vendor | 50 vehicles on real Bengaluru roads, physics-lite and seeded. Runs scenarios and reacts to driver notices. |
| Normalise | fr-normalise | `normalise` | can.vendor | telemetry | Renames vendor fields to one schema and validates every frame. Bad frames go to the dead-letter queue. |
| Enricher | fr-enricher | `enricher` | telemetry | telemetry.enriched, events.raw | Health score, driver score, EV range, harsh-driving and overspeed events, and time-to-limit forecasts. |
| Router | fr-router | `router` | events.raw | events.safety, events.health | Splits events by kind. |
| Threshold rule | fr-thermal | `thermal` | telemetry.enriched | alerts.thermal | An independent rule: coolant above 105 °C or pack above 52 °C for 30 s. |
| Geofence | fr-geofence | `geofence` | telemetry.enriched | events.geofence | Zone entries, exits and rule breaches. |
| Merge | fr-merge | `merge` | events.health, alerts.thermal | events.context | Pairs a prediction with a threshold alert of the same type, per vehicle. |
| Incident engine | fr-incidents | `incidents` | safety, health, thermal, geofence, context, enriched | ops (incidents, dispatch) | Correlation, lifecycle, escalation, playbook actions, work orders and KPIs. |
| Dashboard | fr-dash | `dash` | telemetry.enriched, ops | ops (commands, ops actions) | FastAPI and Server-Sent Events backend, plus the web app. |

**One image, many roles.** The same Docker image runs every stage, and the `APP_ROLE` environment
variable picks which. On Condense that means three apps: **fr-sim** (input), **fr-transform** (deployed
seven times with different roles) and **fr-dash** (output). Each node gets its own consumer group from its
role, so two nodes built from the same app never share messages.

**Why the no-code stages are custom code.** Normalise, Router, Threshold rule, Geofence and Merge were
designed as Condense's Data Utility, Split, Alerts, Geofence and Merge blocks. The hackathon workspace
offers only custom transforms, so they live in `fleetrune/shims/stages.py` with the same topics and the
same behaviour. They can be swapped back to the no-code blocks one for one where those are available.

## The dashboard
A single page served by fr-dash and updated live over Server-Sent Events.

- **KPI tiles** with 30-minute trend lines: vehicles live, open incidents, alert compression, failures
  prevented, median warning lead time and fleet health.
- **Live map** (Leaflet and OpenStreetMap): every vehicle coloured by status, plus routes, school zones,
  the no-entry zone and service bays. Layer toggles for routes, zones, an incident heat layer and alert halos.
- **Replay** of the last 30 minutes, with a scrubber and 10× playback.
- **Incident feed** with filters (active or all, severity, type). Each card has:
  - a timeline with details on hover
  - the evidence chain, with the stages each piece passed through and the latency per hop
  - the nearest service bay

  Clicking a card flies the map to the vehicle. Clicking the vehicle or driver ID opens a profile.
- **Take it, Release and notes** on any incident. These travel over Kafka, so every viewer sees who owns what.
- **Vehicle and driver profiles**: live readings with sparklines, incident history, messages sent, the
  driver-score trend, "follow on map" and a printable report.
- **Fleet list and search** for vehicles, drivers and zones.
- **Work-order board** (booked, urgent, closed), **EV panel** (charge histogram, hottest packs, EV-capable
  bays) and **zone occupancy**.
- **Scenario buttons** and a demo reel to drive the system live, protected by a passphrase.
- **Pipeline panel**: every Condense stage with its rate, last-seen time and time inside the stage, and
  every topic drawn from the stage that writes it to the stage that reads it.
- **Project view**: a Home/GitHub switch shows this repository inside the page (stats, languages,
  commits, contributors, files and this README), fetched live from the GitHub API.
- Light, dark and system themes. It works on a phone and has keyboard shortcuts.

| Key | Action |
|---|---|
| `j` / `k` | Next or previous incident card, and fly the map to it |
| `Enter` | Open that card's vehicle profile |
| `i` / `f` | Incidents or Fleet tab |
| `/` or `Ctrl`/`⌘` + `K` | Search |
| `r` | Replay on or off |
| `h` | Incident heat layer on or off |
| `g` | Switch between the board and the project view |
| `t` | Cycle the theme |
| `?` | Help |
| `Esc` | Close the profile, help or replay, or leave the project view |

## Scenarios
Each scenario picks a suitable vehicle and changes its physics or its driver, then lets the pipeline find
out on its own. To start one, press a button on the dashboard, send a command to `zoon_ops`, or turn on
the demo reel, which plays all eight on a 12-minute loop.

| Scenario | What happens | What you should see |
|---|---|---|
| Engine overheat | Coolant climbs on a diesel truck | Forecast warning, driver told to pull over, the truck stops, incident mitigated then resolved |
| Overheat, driver ignores | Same, but the driver keeps going | Threshold rule confirms it, escalation to critical, fault code P0217, engine protection pulls the truck over |
| Oil leak | Oil pressure falls | Warning before the low-pressure code, a work order, stop advised |
| EV battery heat | HV pack temperature rises on a van | Battery-thermal incident, stop-in-the-open notice, EV technician |
| EV low charge | Charge drains fast | Range-risk incident, driver sent to the nearest EV-capable bay, resolved once charged |
| Harsh driver | Repeated harsh braking and acceleration | Unsafe-driving incident after three events in 10 minutes, coaching notice |
| School-zone speeding | A van speeds through a school zone | Compliance incident during school hours (07:00–18:00 by default) |
| Truck no-entry breach | A heavy truck enters the CBD no-entry zone | Compliance incident and an instruction to leave by the nearest permitted corridor |

## Detection rules
| Family | Signal | Rule |
|---|---|---|
| Engine thermal | Coolant | Forecast to reach 110 °C; independent rule above 105 °C for 30 s; fault code P0217 |
| Oil | Oil pressure | Forecast to fall below 1.0 bar; fault code P0524 |
| EV battery | HV pack temperature | Forecast to reach 58 °C; independent rule above 52 °C for 30 s; fault code P0A7E |
| EV range | State of charge | Below 20% opens a warning, below 10% makes it critical |
| Driving | Acceleration and speed | Harsh brake at −3.5 m/s² or harder, harsh acceleration at 3.0 m/s² or more, overspeed above 65 km/h (trucks) or 70 km/h (vans). Three events in 10 minutes open an incident |
| Compliance | Position | School zones: 25 km/h cap during school hours. CBD no-entry zone: heavy trucks at any time |

Forecasts use a smoothed per-vehicle trend with a confidence band over a short window. The thresholds are
tuned to the simulator and haven't been validated on real vehicles (see [Limitations](#limitations)).

## Quick start (local, no Kafka)
This runs all nine stages in one process on an in-memory bus, with no credentials.

```bash
git clone https://github.com/haidy47/workspace.git fleetrune && cd fleetrune
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
APP_ROLE=all BUS=memory SCENARIO_TIME_SCALE=2 python -m fleetrune
```

Open <http://localhost:8080> and press a scenario button, or start with `DEMO_REEL=true` for hands-free
incidents. `SCENARIO_TIME_SCALE` speeds scenarios up for a demo; 1 is real time.

Other useful commands:

```bash
ruff check . && pytest -q                    # lint and the full test suite
python -m fleetrune.syncpipe 20              # deterministic offline replay of every scenario
APP_ROLE=create-topics python -m fleetrune   # create the 10 topics on a real cluster (needs KAFKA_*)
```

Requires Python 3.12 or later.

## Configuration
Everything is set through environment variables. No secret has a default, and none is committed.

**Kafka and naming (every node)**

| Variable | Default | Meaning |
|---|---|---|
| `APP_ROLE` | `all` | `sim`, `normalise`, `enricher`, `router`, `thermal`, `geofence`, `merge`, `incidents`, `dash`, `all` (every stage in one process) or `create-topics` |
| `TOPIC_PREFIX` | `zoon_` | Prefix for every topic and consumer group. A trailing `_` or `.` sets the separator |
| `BUS` | `kafka` if a bootstrap is set, else `memory` | `kafka` or `memory` |
| `KAFKA_BOOTSTRAP_SERVERS` | none | Broker list |
| `KAFKA_USERNAME`, `KAFKA_PASSWORD` | none | SASL credentials (secret) |
| `KAFKA_SECURITY_PROTOCOL` | `SASL_SSL` | `SASL_SSL`, `SASL_PLAINTEXT`, `SSL` or `PLAINTEXT` |
| `KAFKA_SASL_MECHANISM` | `SCRAM-SHA-512` | For example `PLAIN` or `SCRAM-SHA-256` |
| `KAFKA_AUTO_OFFSET_RESET` | `latest` | Where a new consumer group starts |
| `KAFKA_IDEMPOTENCE` | `false` | Idempotent producer |
| `TOPIC_<NAME>` | none | Overrides one topic's full name, for example `TOPIC_TELEMETRY=other_name` |
| `TOPIC_PARTITIONS`, `TOPIC_REPLICATION` | `2`, `1` | Used by `create-topics` only |
| `LOG_LEVEL` | `INFO` | Level for the structured JSON logs |

**Simulator (fr-sim)**

| Variable | Default | Meaning |
|---|---|---|
| `FLEET_SIZE` | `50` | Number of vehicles |
| `EV_SHARE` | `0.3` | Share of electric vans |
| `TICK_MS` | `1000` | Telemetry interval per vehicle (minimum 1000) |
| `SIM_SEED` | `2026` | Seed, for repeatable fleets |
| `SCENARIO_TIME_SCALE` | `1` | Speeds scenarios up (2–3 for a short demo) |
| `DEMO_REEL` | `false` | Plays all scenarios on a 12-minute loop |

**Dashboard (fr-dash)**

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | HTTP port |
| `CONTROL_TOKEN` | none | Passphrase for scenario buttons and incident actions. Set it on any shared deployment |
| `CONTROL_MIN_GAP_S` | `3` | Minimum seconds between scenario commands |
| `GITHUB_REPO` | `haidy47/workspace` | Repository shown in the project view |

**Zones (fr-geofence, and fr-sim so its acknowledgements match)**

| Variable | Default | Meaning |
|---|---|---|
| `SCHOOL_HOURS` | from the zone file (07–18) | Overrides school-zone hours, for example `7-19` or `0-24` |

## Deploying to Condense
These steps match the Configure 2026 hackathon workspace: a shared Kafka cluster, a team prefix, and a
limit of 10 deployed connectors and 10 topics per team. Fleetrune uses 9 connectors and 10 topics.

### 1. Create the topics
In the Kafka management portal (team login, hackathon cluster), go to **Topics** and create these:

```
zoon_can_vendor        zoon_telemetry         zoon_telemetry_enriched   zoon_events_raw
zoon_events_geofence   zoon_events_safety     zoon_events_health        zoon_alerts_thermal
zoon_events_context    zoon_ops
```

- **Settings:** keep the ones the organisers fixed (2 partitions, replication 1, 30-minute retention).
- **Ordering:** messages are keyed by vehicle ID, so each vehicle's messages stay in order.
- **`zoon_ops`** carries four low-volume streams, each tagged with `"_ch"`: commands and acks, incidents
  and KPIs, dispatch, and dead letters.

Note the bootstrap URL, security protocol, SASL mechanism, username and password from the portal.

### 2. Create and publish the three apps
For each of **fr-sim**, **fr-transform** and **fr-dash**:

1. **Applications → Create Application**, language Python.
2. In the code server, clone this repository into the workspace root, so `Dockerfile` sits at the top:
   `git clone https://github.com/haidy47/workspace.git .`
3. **Add ENV variables** (listed below). Mark the secrets as required and leave their values for deploy time.
4. **Publish Application** with an image name, a version such as `1.0.0`, and the type. Publishing
   builds the image.

   | App | Type |
   |---|---|
   | fr-sim | Input connector |
   | fr-transform | Transform |
   | fr-dash | Output connector |

**ENVs for every app:**
- `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_USERNAME`, `KAFKA_PASSWORD` (secret)
- `KAFKA_SECURITY_PROTOCOL`, `KAFKA_SASL_MECHANISM`
- `TOPIC_PREFIX=zoon_`
- `APP_ROLE`

### 3. Deploy the nine nodes
Deploy in pipeline order, so each consumer has its topic ready. Give each node its **Title** and `APP_ROLE`:

| # | Title | App | `APP_ROLE` | Extra ENVs |
|---|---|---|---|---|
| 1 | fr-sim | fr-sim | `sim` | `FLEET_SIZE=50`, `SCENARIO_TIME_SCALE=1`, optional `DEMO_REEL` |
| 2 | fr-normalise | fr-transform | `normalise` | |
| 3 | fr-enricher | fr-transform | `enricher` | |
| 4 | fr-router | fr-transform | `router` | |
| 5 | fr-thermal | fr-transform | `thermal` | |
| 6 | fr-geofence | fr-transform | `geofence` | optional `SCHOOL_HOURS` |
| 7 | fr-merge | fr-transform | `merge` | |
| 8 | fr-incidents | fr-transform | `incidents` | |
| 9 | fr-dash | fr-dash | `dash` | `PORT=8080`, `CONTROL_TOKEN`, optional `GITHUB_REPO` |

For fr-dash, turn on **Expose HTTP(S) server** on port **8080**. The pipeline canvas links the blocks
automatically, because the topic names match.

### 4. Check it
1. Each node's **Logs** show `stage started`, then a `stats` line every 30 s.
2. Open the fr-dash URL. The Live dot turns on, 50 vehicles appear, and the pipeline panel shows about
   50 msg/s through Simulator, Normalise and Enricher.
3. Run a scenario with your passphrase and watch the incident appear.

### Updating and rolling back
1. Push the change.
2. In the app, choose **Publish → Update existing** with a new version.
3. Switch **Version** on each deployed node that uses that app.

Rolling back is the same switch the other way, with no rebuild. Published versions are immutable.

### Troubleshooting
| Symptom | Likely cause |
|---|---|
| Node in Error, restarting | A required ENV is missing, often `APP_ROLE` or a Kafka credential. Check its logs |
| Dashboard shows 0 msg/s | fr-dash has no Kafka ENVs, or the HTTP server isn't exposed on 8080 |
| Blocks not linked on the canvas | A topic name doesn't match exactly; check the prefix and underscores |
| "Unknown topic" in logs | The topic doesn't exist or was just recreated; restart the node |
| Old incidents after a restart | fr-dash replays `zoon_ops` from the start; recreate that topic for a clean slate |
| School-zone scenario creates no incident | Outside school hours; set `SCHOOL_HOURS` on fr-geofence |

## Deploying elsewhere
Fleetrune is a plain Python service with a Dockerfile. It runs anywhere that has a container runtime and a
Kafka-compatible broker, such as Apache Kafka, Confluent Cloud, Amazon MSK, Redpanda or Aiven.

**Single container, no Kafka** (a self-contained demo):

```bash
docker build -t fleetrune .
docker run --rm -p 8080:8080 -e APP_ROLE=all -e BUS=memory -e DEMO_REEL=true fleetrune
```

**Single container against a real broker** (all stages in one process, each a real Kafka client):

```bash
docker run --rm -p 8080:8080 \
  -e APP_ROLE=all -e BUS=kafka -e TOPIC_PREFIX=fleetrune_ \
  -e KAFKA_BOOTSTRAP_SERVERS=broker:9092 -e KAFKA_SECURITY_PROTOCOL=SASL_SSL \
  -e KAFKA_SASL_MECHANISM=PLAIN -e KAFKA_USERNAME=... -e KAFKA_PASSWORD=... \
  fleetrune
```

Create the topics first with `APP_ROLE=create-topics`. It is safe to run more than once.

**One container per stage** is how it runs on Condense, and how it would run on Kubernetes or ECS.
- Run the same image nine times, with `APP_ROLE` set to each role.
- Run one replica of each.
- Expose port 8080 only for `dash`.

An example Docker Compose layout with a local broker:

```yaml
services:
  kafka:
    image: docker.redpanda.com/redpandadata/redpanda:v24.2.7
    command: redpanda start --overprovisioned --smp 1 --memory 1G --kafka-addr PLAINTEXT://0.0.0.0:9092 --advertise-kafka-addr PLAINTEXT://kafka:9092
  topics:
    image: fleetrune
    environment: &kafka { BUS: kafka, KAFKA_BOOTSTRAP_SERVERS: "kafka:9092", KAFKA_SECURITY_PROTOCOL: PLAINTEXT, TOPIC_PREFIX: fleetrune_, APP_ROLE: create-topics }
    depends_on: [kafka]
  sim:       { image: fleetrune, environment: { <<: *kafka, APP_ROLE: sim } }
  normalise: { image: fleetrune, environment: { <<: *kafka, APP_ROLE: normalise } }
  enricher:  { image: fleetrune, environment: { <<: *kafka, APP_ROLE: enricher } }
  router:    { image: fleetrune, environment: { <<: *kafka, APP_ROLE: router } }
  thermal:   { image: fleetrune, environment: { <<: *kafka, APP_ROLE: thermal } }
  geofence:  { image: fleetrune, environment: { <<: *kafka, APP_ROLE: geofence } }
  merge:     { image: fleetrune, environment: { <<: *kafka, APP_ROLE: merge } }
  incidents: { image: fleetrune, environment: { <<: *kafka, APP_ROLE: incidents } }
  dash:      { image: fleetrune, environment: { <<: *kafka, APP_ROLE: dash, CONTROL_TOKEN: change-me }, ports: ["8080:8080"] }
```

This Compose file is a starting point; CI doesn't run it. The single-container commands above are the
tested path. Stage state is in memory, so run one replica per stage (see [Limitations](#limitations)).

## HTTP API
Served by fr-dash. When `CONTROL_TOKEN` is set, write endpoints need the `X-Control-Token` header.

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | The dashboard |
| GET | `/healthz` | Liveness, uptime and message count |
| GET | `/api/config` | Prefix, topic names, scenarios, zones, routes, repository |
| GET | `/api/state` | Full snapshot: vehicles, incidents, dispatch, KPIs, trend, pipeline stats |
| GET | `/api/stream` | Server-Sent Events: one snapshot, then deltas |
| GET | `/api/vehicle/{id}` | Vehicle profile: live readings, 30-minute history, incidents, messages |
| GET | `/api/driver/{id}` | Driver profile: score history, driving incidents, coaching messages |
| GET | `/api/replay` | Positions and incidents for the last 30 minutes |
| POST | `/api/scenario` | `{"cmd": "scenario", "scenario": "<name>"}`, `{"cmd": "clear"}` or `{"cmd": "reel", "on": true}`. One every 3 s |
| POST | `/api/incident/{id}/assign` | `{"kind": "take" \| "release" \| "note", "name": "...", "note": "..."}`. One a second |

## Topics and message contracts
| Topic (after the prefix) | Written by | Contents |
|---|---|---|
| `can_vendor` | Simulator | Vendor-style frames (`devId`, `tsMs`, `cltC`, ...) |
| `telemetry` | Normalise | Canonical telemetry |
| `telemetry_enriched` | Enricher | Telemetry plus scores, range and forecasts |
| `events_raw` | Enricher | Detected events |
| `events_safety`, `events_health` | Router | Events split by kind |
| `alerts_thermal` | Threshold rule | Independent threshold alerts |
| `events_geofence` | Geofence | Zone entries, exits and breaches |
| `events_context` | Merge | A prediction paired with a threshold alert |
| `ops` | Incident engine, Dashboard, Simulator, every stage | Incidents and KPIs, dispatch, commands and acks, dead letters |

- **Schemas:** JSON Schemas for every message are in [`schemas/`](schemas/). `tests/test_schemas.py`
  checks every message the pipeline produces against them.
- **Incidents** are versioned upserts with deterministic IDs. Consumers keep the highest version, so
  replays are idempotent.
- **Tracing:** every stage appends a hop to a `_trace` list on the message. The dashboard uses it for the
  per-stage rates and latencies, and for the latency breakdown on each incident.

## Reliability
- **At-least-once processing.** Offsets are stored only after a message is handled. Duplicate and
  out-of-order frames are dropped by event time.
- **Dead letters.** A message that can't be decoded or validated is parked on `zoon_ops` with the reason,
  and the stage carries on.
- **Reconnects.** The Kafka client reconnects on its own, and the stage loop rebuilds clients with
  exponential backoff after a crash.
- **Graceful shutdown.** SIGTERM flushes producers and commits offsets.
- **Observability.** Structured JSON logs with a `stats` line per stage every 30 s, plus the live
  pipeline panel.
- **Fair use of a shared cluster.** Scenario commands are rate-limited and protected by a passphrase.

## Testing
```bash
ruff check . && pytest -q
```

The 106 tests cover:
- the trend and forecast maths, and every detector
- every stage that stands in for a no-code block
- each scenario end to end, from the simulator to the incident, including:
  - lead time before the fault code
  - prevented failures
  - escalation when a notice is ignored
  - no false alarms on a healthy fleet
- schema conformance for every topic
- dead-letter handling, trace stamping and Kafka client configuration
- the dashboard API: profiles, replay, pipeline stats, trends, incident actions and their validation
- a threaded run of the whole local pipeline

GitHub Actions runs lint and tests on every push, then builds the Docker image and smoke-tests it.

## Project layout
```
fleetrune/
  sim/          synthetic fleet, physics, scenarios, OSM routes and zones (data/)
  enricher/     features, health and driver scores, time-to-limit forecasts
  shims/        Normalise, Router, Threshold rule, Geofence and Merge stages
  incidents/    correlation, lifecycle, escalation, playbook, dispatch, KPIs
  dash/         FastAPI + SSE backend and the static web app (Leaflet and Archivo vendored)
  bus.py        Kafka (confluent-kafka) and in-memory buses
  runtime.py    stage contract and resilient run loop (dead letters, tracing, backoff)
  config.py     settings, topic names and shared-topic routing
  syncpipe.py   deterministic single-threaded driver for tests and replays
schemas/        JSON Schema for every message type
scripts/        build the route and zone data from OpenStreetMap
tests/          pytest suite
Dockerfile      one image for every stage
```

## Limitations
- **Synthetic data only.** Thresholds and models are heuristics tuned to the simulator. They haven't been
  validated against real vehicles or real fault histories.
- **Simple forecasting.** A smoothed linear trend over a short window works for steady ramps. It can't
  anticipate failures that have no precursor, and it doesn't learn from past incidents.
- **State in memory.** Each stage keeps per-vehicle state in memory and rebuilds it from the stream after
  a restart. KPI counters restart from zero, and stages can't yet scale beyond one replica.
- **History depends on the ops topic.** The dashboard rebuilds its history by replaying `zoon_ops`.
  Kafka removes old data in whole segments, so older records can outlive the 30-minute retention until
  the topic is recreated.
- **Light security.** The dashboard has no user accounts. Write actions are protected by one shared
  passphrase and rate limits, and the name on "Take it" is self-declared.
- **Coarse geofencing.** Zones are circles and polygons checked on each reading. There's no road-network
  awareness or GPS-drift handling.
- **One city, one fleet.** Routes, zones and service bays are built for Bengaluru, and the stages assume a
  single tenant.
- **The project view needs GitHub.** It calls the public GitHub API from the browser, which allows 60
  unauthenticated requests an hour per IP. Results are cached for 10 minutes.

## Future scope
- **Real devices.** Replace the simulator with Condense's telematics input connectors (Teltonika,
  iTriangle and others). The Normalise stage already isolates vendor field names.
- **Learned models.** Train per-model failure predictors on incident outcomes and run them alongside the
  trend forecast, with drift monitoring.
- **Durable, scalable state.** Keyed state stores or compacted topics, so stages scale out and KPIs
  survive restarts.
- **Real dispatch channels.** Send driver notices by SMS, WhatsApp or an in-cab app, and push work orders
  into a maintenance system, with delivery receipts feeding back into the incident.
- **Routing and charging.** Pick the best workshop or charger by live traffic, bay capacity and charger
  availability rather than distance.
- **Accounts and audit.** Sign-in, roles (dispatcher, workshop, manager) and an audit trail for actions
  and notes.
- **Long-term analytics.** Land incidents and KPIs in a warehouse for weekly reports on driver coaching,
  fleet health and the cost of failures avoided.
- **More rules.** Tyre pressure, idling, fuel theft, cold-chain temperature and driver fatigue.
- **No-code stages.** Move Normalise, Router, Threshold rule, Geofence and Merge onto Condense's no-code
  blocks where the workspace supports them.

## Security
- **Credentials** live only in deployment environment variables (Condense ENVs or your own untracked
  `.env`). Nothing secret is in the repository or in defaults.
- **Write actions:** `CONTROL_TOKEN` is compared in constant time, and scenario commands and incident
  actions are rate-limited.
- **The project view** sanitises the README HTML from GitHub before showing it: no scripts, frames or
  inline handlers, and safe link targets.
- **No personal data:** everything is synthetic, so no personal or vehicle data is processed.

To report a security problem, open a GitHub issue without sensitive details, or contact the repository
owner.

## Data and attribution
| What | Source |
|---|---|
| Telemetry, drivers, faults and behaviours | Generated by `fr-sim` (seeded, synthetic) |
| Road geometry | © OpenStreetMap contributors, ODbL, fetched once by `scripts/build_routes.py` |
| Depots, service bays, school zones, CBD no-entry zone | Synthetic (`scripts/build_geo.py`). The rules imitate common regulations and are not official |
| Fault codes | Standard SAE J2012 / OBD-II codes (P0217, P0524, P0A7E, ...) |
| Map tiles | © OpenStreetMap contributors |
| Map library | [Leaflet](https://leafletjs.com/), BSD-2-Clause, vendored |
| Typeface | [Archivo](https://fonts.google.com/specimen/Archivo), SIL Open Font License, vendored with its licence |

## Licence
MIT. See [LICENSE](LICENSE).

Built for Configure 2026 by Zeliot and Bosch MPS. Condense is a product of Zeliot.
