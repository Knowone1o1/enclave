# Roadmap and feature map

## Products
- **Enclave Key** — USB-C key: small local model, encrypted vault, agent with approval gate.
- **Enclave Base** — boot-from-drive Linux for an old gaming PC. Stateless compute: runs a
  bigger model on the GPU, stores nothing readable. Encrypted link only the paired key unlocks.
- **Enclave Station** — a ready-made Base PC for people without spare hardware.

Main competitor: Ghost AI's Core (personal AI computer, always-on agent, 50+ integrations,
wearables, cameras, home devices, screen history, own browser). Our difference: the Core
holds your data; with Enclave only the key can read it, even the home server can't.

## How Ghost's features map to Enclave
| Ghost Core | Enclave version |
|---|---|
| 50+ tools | Connectors added one by one, all behind the approval gate. Home Assistant covers most smart-home devices. |
| Wearables | Health import on unlock (key-only) → later Base sealed inbox. Daily summaries in Python, not raw data to the model. |
| Screen history | Opt-in, text summaries only while the key is plugged in, app blocklist. |
| Cameras | Local vision model on the Base, events only, video never leaves home. |
| Always-on, proactive | Check on unlock + every 20 min; Base runs only pre-approved standing rules while the key is away; home dock mode for full 24/7. |
| Own browser | Sandboxed Playwright browser on the Base; anything submitted needs approval. |

## Autonomy levels
1. **Suggest** (default): propose actions, wait for approval.
2. **Standing rules**: approved once with the PIN, then run for their exact action.
3. **Base while away**: runs only standing rules on live sensor data, no vault access.
Never automatic: payments, sending messages, deleting data, locks, alarms.

## Use cases to build toward
Morning brief · deadline guard · meeting prep · inbox triage (drafts only) · money watch
(subscriptions, renewals; never pays) · travel changes · group coordination · home
(heating, open-window alerts, energy) · health trends (patterns, no diagnosis).
