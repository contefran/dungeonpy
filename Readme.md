![Banner](docs/Screenshots/Banner.png)

![Python](https://img.shields.io/badge/python-3.11+-blue)
![License](https://img.shields.io/badge/license-GPL--3.0-green)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows-lightgrey)

A Dungeon Master toolkit for virtual tabletop D&D sessions. DungeonPy runs two synchronized interfaces — a **combat tracker** and an **interactive 2D map** — and supports a **multiplayer mode** where the DM hosts a server and players connect as clients, each seeing only what their character would see.

> **No Python required.** Download the pre-built binary for your platform from the [Releases](../../releases) page and run it directly.

---

## Contents

- [Screenshots](#screenshots)
- [Features](#features)
- [Installation](#installation)
- [Usage](#usage)
- [Map Creator](#map-creator)
- [Token Composer](#token-composer)
- [DM Setup — Hosting a Session](#dm-setup--hosting-a-session)
- [How to Use DungeonPy](#how-to-use-dungeonpy)
- [Security](#security)
- [Map Format](#map-format)
- [Save File Format](#save-file-format)
- [Command-line Reference](#command-line-reference)
- [License](#license)

---

## Screenshots

| Combat Tracker | 2D Map (DM/Players) | Areas of Effect |
|:-:|:-:|:-:|
| ![Tracker](docs/Screenshots/Tracker_screen.png) | ![Maps](docs/Screenshots/All_screenshots.png) | ![AoE](docs/Screenshots/Open_AoE.png) |

---

## Features

### Combat Tracker
- Initiative-ordered combatant table with HP, turn tracking, and round counter
- Standard D&D conditions displayed as icons (Blinded, Charmed, Frightened, Invisible, Hidden, etc.)
- Conditions can be given a duration in rounds and expire on their own
- Add, remove, duplicate, and edit combatants mid-session; temporary hit points
- Undo and redo for the DM, covering the tracker and the map
- Load and save sessions as JSON files
- Private chat with each player, opened from the tracker

### 2D Map
- Tile-based grid renderer (floor, wall, void, wooden door, iron door, secret door, trap, grass)
- Token placement, drag-and-drop movement, and zoom (20–120 px per tile)
- Right-click pan, minimap, and per-tile fog of war
- Map objects: place furniture and decorations with configurable width × height in tiles
- Lighting system: place light sources with configurable radius, color, and intensity; light is blocked by walls and travels in straight lines (LOS-aware). Each light has a small handle on the DM's map to move it, put it out or light it again, or remove it. A lit area is seen from any distance, but only along a clear line: light never shows what is behind a wall
- **Carried light**: the DM can give any character a light of a chosen radius (a torch, a lantern) that moves with its token and lights the way for everyone who can see it
- **Area of Effect overlays**: place sphere, cone, or line AoEs with configurable size and color; AoE spread is blocked by walls and closed doors (LOS-aware); players can place their own AoEs when permitted by the DM. A player sees an AoE on the tiles their character has in sight
- **Ruler**: measure a distance in feet between two tiles (5 ft per tile, diagonals counted 5-10-5); dragging a token shows how far it moves
- **Dice mat**: the DM and the players throw d4 to d100 from the map window. The server rolls. A throw is seen by whoever threw it and by the DM, not by the other players

### Visibility System
- **Fog of war**: players only see tiles within their token's line of sight
- **Dark and lit maps**: a map is dark unless the DM marks it as lit (daylight). On a dark map characters see only what a light falls on — patches of light in a black room — and creatures standing in the dark stay hidden. On a lit map everyone sees everything in line of sight, with no limit of distance
- **Darkvision**: the DM can give any character Darkvision. On a dark map that character sees everything in line of sight within its range, lit or not, creatures included. The range is 12 tiles (60 ft) unless the DM changes it, for everyone or for one character. Magical Darkness stops it
- **Invisible** condition: the token is hidden from players unless they have the *See Invisible* condition, or *True Sight* and the creature is within its range
- **Darkness**: a zone of magical darkness the DM can place. Characters cannot see into it, through it, or out of it, and it swallows light. The **True Sight** condition sees through it, within its range
- **True Sight**: a condition with a range, 24 tiles (120 ft) unless the DM changes it for that character. Within the range the character sees in the dark, through magical Darkness, and Invisible creatures; beyond it, the ordinary rules apply. As a condition it can be given a duration
- **Magical Light**: a zone of light the DM can place, which Darkness cannot stop. Where the two overlap they cancel each other
- **Hidden** condition: the token is invisible to all players, regardless of conditions

### Multiplayer
- DM hosts a WebSocket server; players connect as clients over a local network or the internet
- Players receive a live-updated map view restricted to their character's LOS
- The restriction is the server's, not the player's program's: each player is sent only what their character knows — the tiles it has seen, the creatures in sight, the doors as last seen — so a tampered program has nothing more to show (see [Security](#security))
- A connection dialog lets players enter their name and the DM's address without touching the command line
- Chat system: private between the DM and each player. The DM has one tab per player character, with per-tab unread notifications; players cannot write to each other. The conversations are kept by the DM's session and saved with it: a player who reconnects, even from another computer, gets their own conversation back
- Optional session password that players must enter to join
- **Player identity**: on first connection, the Token Composer opens so the player picks a portrait and a frame color; the resulting token icon is saved locally and the identity (color + portrait) is registered with the server. On reconnect the identity is restored automatically — no re-selection needed.

### Token Composer
- Standalone portrait-to-token tool (`Tools/token_composer.py`)
- Scrollable portrait browser (thumbnails from `Assets/Portraits/`) plus a **Browse…** picker
- Drag the portrait to position it inside the circular frame; scroll wheel to zoom
- Choose a frame color from presets (Gold, Silver, Red, Blue, Green, Purple) or free-pick any color
- Preview is pixel-accurate: what you see is what gets saved
- Outputs a 512 × 512 RGBA PNG to `Assets/Combatants/`
- Called automatically when a new player connects; can also be run standalone

### Session Persistence
- Full save/load of combatants, map state (open doors, revealed traps, each character's explored tiles and what it has seen of the doors), light sources, AoEs, placed objects and the chat with each player
- Autosave every two minutes, to four rotating files (`Savegames/autosave_1.json` … `autosave_4.json`)

### Map Creator
- Standalone tile-based map editor — draw rooms, walls, doors, and terrain by hand
- Freehand paint mode and rectangle-fill mode for fast room layout
- Zoom (8–120 px per tile), pan, undo/redo (Ctrl+Z / Ctrl+Y)
- Saves directly to the `.txt` format read by DungeonPy
- Load and edit existing maps

---

## Installation

### Pre-built Binary (recommended)

Download the zip for your platform from the [Releases](../../releases) page. No Python required.

**Linux**
```bash
unzip dungeonpy-linux.zip
cd dungeonpy
./dungeonpy
```

**Windows**

Extract `dungeonpy-windows.zip` and double-click `dungeonpy.exe`.

### From Source

Requires Python 3.11+ on Linux or Windows.

```bash
git clone https://github.com/contefran/DungeonPy.git
cd DungeonPy
pip install -e .
```

Or without editable install:
```bash
pip install -r requirements.txt
```

For development (adds pytest and ruff):
```bash
pip install -r requirements-dev.txt
```

Dependencies:

| Package | Role |
|---------|------|
| `pygame` | Map renderer |
| `PySimpleGUI` | Tracker and chat UI |
| `Pillow` | Image loading and scaling |
| `websockets` | Multiplayer networking |
| `cryptography` | TLS certificate generation |
| `numpy` | Token composer image processing |
| `scipy` | Token composer frame masking |

---

---

## Usage

### Starting the application

**Binary**
```bash
./dungeonpy          # Linux
dungeonpy.exe        # Windows (or double-click)
```

**From source**
```bash
python3 run_dnd_py.py
```

Launch DungeonPy and a startup dialog appears. Select your role:

- **Dungeon Master** — opens the tracker and hosts a server that players can connect to. The map window opens when a map is loaded or shown.
  - **Start a new game** — starts an empty session: add combatants and load a map from the tracker.
  - **Load a previous game** — the field is pre-filled with the example session (`Savegames/combat_tracker_example.json`); click **Browse** to pick another save file from `Savegames/` (or anywhere else).
  - Enter an optional session password: players will have to enter it to join (leave blank to allow anyone to join).
- **Player** — enter your character name, the DM's address and the session password if the DM set one, then connect.

### Advanced: command-line flags

Users can skip the launcher by passing flags directly:

```bash
python3 run_dnd_py.py --mode dm
python3 run_dnd_py.py --mode player --name "Aeriael" --host 192.168.1.10
```

**DM flags**

| Flag | Description |
|------|-------------|
| `--port` | WebSocket port (default: `8765`) |
| `--password` | Session password (prompted if omitted) |
| `--cert` / `--key` | Paths to a custom TLS certificate and key |

**Player flags**

| Flag | Description |
|------|-------------|
| `--name` | Your character name |
| `--host` | DM's IP address or hostname |
| `--port` | WebSocket port (default: `8765`) |
| `--password` | The session password, if the DM set one |
| `--insecure` | Skip TLS certificate verification (for self-signed certs) |

> Your color is the frame color you pick in the Token Composer on first connection, and it is restored each time you reconnect. There is no `--color` flag.

Started with `--mode dm`, DungeonPy asks for the password in the terminal and loads the example session.

---

## Map Creator

`generate_map.py` is a standalone tool for drawing maps that DungeonPy can load. Run it separately from the main application — no server or session needed.

```bash
python3 generate_map.py                  # start with a blank map (size dialog appears)
python3 generate_map.py Maps/dungeon.txt # open and edit an existing map
```

| Action | How |
|--------|-----|
| Paint a tile | Left-click or drag (Free mode) |
| Fill a rectangle | Switch to **Rect** mode, then click and drag |
| Select tile type | Click a tile button in the left toolbar |
| Pan | Right-click drag |
| Zoom | Scroll wheel |
| Undo / Redo | Ctrl+Z / Ctrl+Y (or Ctrl+Shift+Z) |
| Save | Ctrl+S — saves to the current file |
| Save as new file | Ctrl+Shift+S or **Save As** button |
| Open existing map | Ctrl+O or **Open** button |
| New map | Ctrl+N or **New** button |

Maps are saved as `.txt` files in `Maps/` and can be loaded directly into a DungeonPy session via **Load Map** in the tracker.

---

## Token Composer

The Token Composer creates the player token icons that appear on the map. It is launched automatically the first time a player connects, but can also be run standalone:

```bash
python3 Tools/token_composer.py
```

Place portrait images (PNG/JPG) in `Assets/Portraits/`. The composer shows thumbnails of everything in that folder — click one to select it, or use **Browse…** to pick a file from anywhere.

| Control | Action |
|---------|--------|
| Click a portrait thumbnail | Select that portrait |
| Browse… | Pick a portrait from any location |
| Drag on the preview | Reposition the portrait inside the frame |
| Scroll wheel | Zoom the portrait in/out (centered on the frame) |
| Color presets / Pick color… | Choose the frame tint color |
| Name field | Set the output filename (without `.png`) |
| Save token | Composite and save to `Assets/Combatants/` |

The frame color becomes the player's identity color — it appears as the token border color on the map and as the row highlight in the tracker. Pure white is reserved and cannot be selected. Each player must use a unique color and a unique portrait; NPCs are not subject to these constraints.

---

## DM Setup — Hosting a Session

Follow these steps the first time you host a multiplayer session.

### 1. Start the server

Launch DungeonPy, select **Dungeon Master**, choose **Start a new game** or **Load a previous game**, enter an optional password, and click **Launch**. The tracker opens and the server starts listening for players immediately. The map window opens later, when you load a map or click **Show Map**.

### 2. TLS certificate (first run only)

On the very first launch, DungeonPy automatically generates a self-signed TLS certificate (`dm_cert.pem`) and private key (`dm_key.pem`) in the working directory. You will see:

```
[DungeonPy] Generating self-signed TLS certificate ...
[DungeonPy] Certificate saved to dm_cert.pem / dm_key.pem
```

This only happens once. The same files are reused for all future sessions. Keep them private and do not commit them to version control.

### 3. Find your IP address

> **Testing on the same machine?** Use `127.0.0.1` as the DM address. Run DungeonPy twice — once as DM, once as Player — in two separate terminals or by double-clicking the binary twice.

**LAN session** (everyone on the same network):
```bash
hostname -I        # shows your local IP, e.g. 192.168.1.42
```

**Internet session** (players connecting remotely):
```bash
curl ifconfig.me   # shows your public IP
```

DungeonPy also supports IPv6 addresses:
```bash
ip -6 addr show | grep "scope global"
```
Select the non-temporary option and wrap it in square brackets when sharing, e.g. `[2a02:xxxx:...]:8765`.

### 4. Forward the port (internet sessions only)

On your router, create a port forwarding rule. It really depends on the specific router, but as a general rule it should be something like:

| Setting | Value |
|---------|-------|
| Protocol | TCP |
| External port | 8765 |
| Internal IP | your machine's LAN IP (the one from `hostname -I`)|
| Internal port | 8765 |

LAN sessions do not require port forwarding.

### 5. Share the address with players

Tell your players to connect to:
```
<your-ip>:<your-port> (e.g. 192.168.1.1:8765)
```

They enter this in the **DM address** field of the Player connection dialog. For LAN sessions the local IP is enough; for internet sessions use the public IP (or IPv6 wrapped in square brackets).

Players must run the **same version** of DungeonPy as you do. A player's program is sent the map piece by piece as their character explores it, in a form older versions do not understand: an older player program would show no map.

### 6. Load a map and start the session

1. In the tracker, click **Load Map** and select a `.txt` map file from `Maps/`. Loading a map starts a new scene: player characters are kept, other combatants are removed, and every token must be placed again
2. The map window opens — click empty tiles to place tokens for each combatant
3. A player's map opens as soon as their own token is placed. **Hide Map** / **Show Map** in the tracker closes and reopens the map for everyone, you included
4. Players will see only the tiles their token can see (fog of war). A new map is dark: place light sources, or tick **Lit** in the tracker for daylight

After **loading a saved session** the map starts hidden: click **Show Map** to open it, for you and for the players.

---

## How to Use DungeonPy

### Combat Tracker (DM)

| Action | How |
|--------|-----|
| Add a combatant | Fill in Name, Initiative, HP → **Add New** |
| Edit a combatant | Click the row → modify fields → **Apply Stats** |
| Duplicate a combatant | Select the row → **Duplicate** — adds a fresh copy ("Goblin" → "Goblin 2") with the same stats and icon, at full HP, without conditions, waiting to be placed on the map |
| Delete a combatant | Select the row → **Delete Selected** |
| Wound / Heal | Select row → enter value → **Wound** or **Heal** |
| Give temporary hit points | Select row → type the amount in **Temp** → **Apply Stats**. Shown in the table as `12 (+5)`. Damage takes them first; healing never restores them. Clear the field to remove them |
| Apply a condition | Select row → tick the condition checkbox. A dialog asks for a duration in rounds (leave it blank for a permanent condition). It applies immediately; untick to remove |
| Change the initiative order | Select row → **Move Up** / **Move Down** |
| Give a character Darkvision | Select row → tick **Darkvision** (applies immediately). On a dark map the character then sees everything in line within its range, lit or not |
| Set the Darkvision range for everyone | **Default Darkvision range** slider (below the map buttons): 12 tiles, i.e. 60 ft, unless you move it |
| Give a character its own Darkvision range | Select row → with **Darkvision** ticked, untick **Default** next to the slider → move the slider (applies immediately; tick **Default** to go back) |
| Give a character a torch or lantern | Select row → move the **Carried light** slider (applies immediately; 0 = none). A torch is 8 tiles (40 ft), a lantern 12 (60 ft). The light moves with the token and everyone with a clear line sees what it lights |
| Give a character True Sight | Select row → tick the **True Sight** condition (with a duration, or blank for permanent). The **True Sight range** slider below the conditions then comes to life: 24 tiles unless you move it (applies immediately). Within that range the character sees in the dark, through magical Darkness, and Invisible creatures |
| Advance the turn | **Next Char** — moves the active marker down the initiative order |
| Go back | **Prev Char** |
| Undo a mistake | **Undo** (or Ctrl+Z in the map window) — takes back the last change, yours or a player's: damage, edits, turns, token moves, doors, objects, lights, AoEs. Players' fog goes back with it. Up to 50 steps |
| Redo | **Redo** (or Ctrl+Y in the map window) — re-applies what was just undone |
| Save the session | **Export** — choose a JSON file, in `Savegames/` by default. The session is also autosaved every two minutes |
| Load a session | **Load** — restores combatants, turn, and map state (doors, lights, objects, AoEs, what each character has explored). The map starts hidden: click **Show Map** |
| Load a map | **Load Map** — starts a new scene on that map |
| Show or hide the map | **Show Map** / **Hide Map** — for everyone, you included |
| Light the map (daylight) | Tick **Lit** (next to Show Map) |
| Open chat | **Open Chat** / **Close Chat** — one tab per player character; unread messages are flagged |
| Allow a player to move | **Connected Players** table → select the player → **Toggle Movement** |
| Allow a player to highlight tiles | **Connected Players** table → select the player → **Toggle Selection** |
| Allow a player to place AoEs | **Connected Players** table → select the player → **Toggle AoE** |

Conditions with a duration (e.g. Invisible for 2 rounds) expire automatically at the correct initiative tick — no manual tracking needed.

---

### Map — DM

| Action | How |
|--------|-----|
| Load a map | Tracker → **Load Map** |
| Place a token | With **SEL** active, click an empty floor tile (places the next unplaced combatant, named at the bottom of the map) |
| Move a token | Drag it to a new tile |
| Select a token | Click it — syncs selection with the tracker |
| Open or shut a door | Click a door tile. The same click opens a secret door and reveals a trap. A player's map shows the change when their character sees it: until then it keeps the door as it was last seen, a secret door as a wall and a trap as plain floor |
| Highlight a tile | **HL** → click a tile (click again to remove it). **CLR** removes all your highlights |
| Measure a distance | **RULER** → drag from one tile to another. Dragging a token also shows how far it has moved. Only you see your measurements |
| Zoom | Scroll wheel |
| Pan | Right-click drag |
| Add a light source | **LIT+** → set radius, color, intensity → click a tile |
| Move a light source | With **SEL** active, drag the small **×** disc in the middle of the light's tile to another tile. A light can be carried around the room like a torch this way |
| Put out or light a light source | With **SEL** active, click the small green button beside the **×** disc. Put out, the light stays where it is (its button turns grey and struck through) but lights nothing; click again to light it |
| Remove a light source | With **SEL** active, click the **×** disc |
| Place an object | **OBJ+** → pick an image and its size → click a tile |
| Remove an object | **OBJ-** → click the object |
| Add an AoE | **AOE** → pick shape, size, color → click to place (sphere: one click; cone/line: click anchor then click direction) |
| Cast Darkness | **AOE** → pick **Darkness (blocks sight)** at the end of the color list → place it, then click its **eye** button: it takes effect only once shown to the players. Give a character the **True Sight** condition in the tracker to let it see through, as far as its True Sight range |
| Cast Magical Light | **AOE** → pick **Magical Light (cancels Darkness)** → place it, then click its **eye** button. It lights its area like a light source. Where it overlaps Darkness the two cancel: those tiles are neither dark nor lit by it, and the rest of the Darkness stays |
| Move an AoE | Drag the **×** handle at the anchor |
| Turn a cone or a line | Drag the **↺** handle at its tip |
| Remove an AoE | Click the **×** handle at the anchor |
| Toggle AoE visibility for players | Click the **eye** button beside the AoE handle. Your AoEs start hidden from the players |
| Show/hide map | Tracker → **Show Map** / **Hide Map** |
| Light the map (daylight) | Tracker → tick **Lit** (next to Show Map). Maps are dark by default: characters see only tiles within a light's radius (and, with Darkvision, within its range), so place lights where the players should see. Ticked is daylight: characters see everything in line of sight, however far |
| Point all players at a spot | **POINT** → click a tile: every player's view centers there |
| Throw dice | **DICE** → choose how many of each die → **Roll**. You also see every player's throws here; the label turns gold when one arrives while the mat is closed |
| Undo / Redo | Ctrl+Z / Ctrl+Y |

---

### Map — Player

When you launch DungeonPy and select **Player**, a dialog asks for your character name, the DM's address and the session password (leave it blank if the DM set none). Once connected:

**First connection** — the Token Composer opens automatically. Pick a portrait from the grid (or click **Browse…**), drag it to position it inside the frame, choose a frame color, and click **Save token**. Your token icon is saved to `Assets/Combatants/` and your identity (color + portrait) is registered with the server. If your chosen color or portrait is already taken by another player you will be prompted to pick a different one.

**Returning player** — if the DM's session already has your identity on file, the composer is skipped and your color and icon are restored automatically.

| Action | How |
|--------|-----|
| Move your token | Drag it (only when the DM has enabled movement), onto a tile your character has seen; a door must have been seen open |
| Select a token | Click a token you see (only when the DM has enabled selection). The DM and the players who also see it are shown your selection |
| Highlight a tile | **HL** → click a tile (only when the DM has enabled selection). **CLR** removes your highlights |
| Place an AoE | **AOE** (only when the DM has enabled AoE placement). The colors include black, e.g. to mark where you want to cast Darkness; the Darkness zone itself is placed by the DM |
| Remove your AoE | Click the **×** handle on your own AoE |
| Measure a distance | **RULER** → drag from one tile to another. Dragging your token also shows how far it has moved. Only you see your measurements |
| Center the view on your token | **CTR** |
| Throw dice | **DICE** → choose how many of each die → **Roll**. Only you and the DM see the result |
| Toggle chat | **CHAT** in the map toolbar |
| Quit | **Quit** button in the chat window, or close the map |

Your map opens once the DM has placed your token and the map is shown; until then only the chat window is open.

You see only the tiles your character can currently see. Tiles you have seen before remain as an almost black memory, and tiles you have never seen are black. Doors are drawn as your character last saw them: a door opened or shut out of sight changes on your map only when you see it again (an open door you look through to a lit room counts as seen). This memory is kept by the DM's session, so it is still there after you reconnect. On a dark map you see only what a light falls on; the rest of the room stays dark even right next to you — unless your character has **Darkvision**, which shows everything in line within its range, lit or not. Creatures with the **Invisible** condition are hidden unless your character has **See Invisible**, or **True Sight** and they are within its range; creatures with the **Hidden** condition are never visible on your map. A creature that leaves your character's sight disappears from your map, and so do the other players' characters: you are not shown where they went, nor whose turn it is unless you see them. A zone of magical **Darkness** shows as solid blackness: you cannot see into it or past it. Standing inside one, your whole map goes black — only the grid, tile highlights and your own token remain — until you step out. The **True Sight** condition sees through it, and in the dark, as far as its range goes: Darkness beyond that range is as solid as for anyone else.

---

## Security

DungeonPy uses **TLS-encrypted WebSocket connections** (`wss://`) between the DM server and player clients. All traffic — map state, token positions, chat — is encrypted in transit.

### Transport encryption (TLS)

All connections use TLS. There are two ways to handle the certificate:

**Self-signed certificate (default)**
On first launch, DungeonPy auto-generates a self-signed RSA-2048 / SHA-256 certificate valid for 10 years, saved as `dm_cert.pem` and `dm_key.pem`. No setup required. Because the certificate is not issued by a trusted CA, players must skip verification by ticking *Skip TLS verification* in the connection dialog (or passing `--insecure`). The box is ticked by default in the launcher. One would assume that a software meant to be used for a d&d session among friends wouldn't pose a security risk, but since this is a cruel world:

**Custom certificate (recommended for internet sessions)**
If you own a domain and have a certificate from a trusted CA (e.g. Let's Encrypt), pass it to the DM server:
```bash
python3 run_dnd_py.py --mode dm --cert /path/to/cert.pem --key /path/to/key.pem
```
Players connecting to a trusted certificate do not need `--insecure`.

> **Keep `dm_key.pem` private.** It is listed in `.gitignore` and must never be committed or shared. If it is compromised, delete both `.pem` files and restart the server to regenerate them.

### Password protection

The DM is prompted for a session password on every startup. If set:
- Players must enter the correct password in the connection dialog (or pass `--password`) to join.
- A missing or wrong password is rejected at the handshake level — the connection is closed before any game state is transmitted, and the player is told the password was wrong.
- The password lets someone in as a player and nothing more. DM powers are not available over the network at all: the tracker and the DM's map work inside the server program itself.

Leaving the password blank disables authentication entirely, which is suitable for a closed group on a trusted LAN but not recommended for internet sessions.

### Permission model

Even after connecting, players have limited capabilities by default:

| Action | Default | DM can change |
|--------|---------|---------------|
| Move own token, where the character has seen | Locked | ✓ per-player toggle |
| Select tokens in sight / highlight tiles | Locked | ✓ per-player toggle |
| Place / remove own AoEs | Locked | ✓ per-player toggle |
| Advance turn, edit combatants, load maps | Never | — (DM only) |

A player's client cannot act for another player, cannot do what is reserved for the DM, and cannot connect under a name that is already connected.

### Keeping your maps and sessions to yourself

The program and its example maps are public; your own maps and saved sessions are yours. A player who had them could start the program as DM and look through them, so do not hand out your `Maps/` and `Savegames/` folders, and do not publish campaign maps where your players can read them. Players need neither folder: their map arrives over the network.

While playing, a connected player's program is sent only what their character knows of the map: the tiles it has seen, the objects standing on them, the glow of the lights and the areas of effect in sight, the doors as last seen. A room never entered, a secret door never seen open, a trap not yet revealed, a light or an area of effect out of sight are simply not there in the player's program, so a modified program has nothing more to show (it can tell how large the map is, no more). The same goes for the creatures: a player's program is told of its own character and of the tokens that character sees right now, each reduced to what shows on the map (no hit points, no notes, no turn order). A creature that walks out of sight is simply gone from the player's program, which is not told where it went; the other player characters are no exception. And a player can only move their token where their character has been able to see.

### Summary

| Scenario | Recommended settings |
|----------|----------------------|
| LAN session, trusted group | DM: blank password · Player: `--insecure` |
| LAN session, untrusted group | DM: set password · Player: `--insecure` |
| Internet session, self-signed cert | DM: set password · Player: `--insecure` |
| Internet session, trusted CA cert | DM: `--cert`/`--key` + password · Player: no flags |

---

## Map Format

Maps are plain-text `.txt` files in `Maps/`. Each character represents one tile:

| Code | Tile |
|------|------|
| `0` | Void (impassable, not rendered) |
| `1` | Floor |
| `2` | Wall |
| `3` | Wooden door |
| `4` | Iron door |
| `5` | Secret door (looks like a wall until opened) |
| `6` | Trap (looks like floor until revealed) |
| `g` | Grass |

---

## Save File Format

Session files are JSON and live in `Savegames/`:

```json
{
  "initiative": [
    { "name": "Aeriael", "initiative": 18, "hp": 30, "conditions": [], "pos": [3, 5],
      "icon": "Aeriael.png", "color": "#228822", "portrait_source": "Elf_09.png", "is_pc": true,
      "darkvision": true, "sight_radius": null, "true_sight_radius": 24, "carried_light": 0 }
  ],
  "active_index": 0,
  "turn": 1,
  "map_path": "Maps/dungeon.txt",
  "door_states": { "22,23": "open" },
  "iron_door_states": {},
  "secret_door_states": {},
  "trap_states": {},
  "map_objects": [
    { "pos": [7, 2], "icon": "Chest.png", "width": 1, "height": 1 }
  ],
  "light_sources": [
    { "pos": [4, 4], "radius": 5, "color": "warm", "alpha": 80 },
    { "pos": [9, 2], "radius": 3, "color": "warm", "alpha": 60, "off": true }
  ],
  "aoe_areas": [
    { "id": 1, "shape": "sphere", "anchor": [6, 4], "size": 3,
      "angle": 0.0, "aperture": 53.0, "color": "red", "owner": null, "hidden": false }
  ],
  "visibility_radius": 12,
  "map_lit": false,
  "explored_tiles": { "Aeriael": [[3, 5], [4, 5]] },
  "chat_log": { "Aeriael": [ { "from": "DM", "text": "Roll for stealth." },
                            { "from": "Aeriael", "text": "17!" } ] }
}
```

`map_path` names the map relative to the program's folder when the map is inside it (as the maps in `Maps/` are), so a saved session can be started from anywhere, moved with the folder, or opened on another machine. A map kept elsewhere is saved with its full path. An older save holding a full path from another machine still loads if a map of that name is in `Maps/`.

`initiative` is the list of combatants. `known_doors` (not shown above) holds, for each player, the doors and traps their character has seen and the state each was last seen in. `chat_log` holds each player's conversation with the DM (the latest 500 messages); a player is only ever sent their own.

Doors and traps are saved as `"row,column": "open"` or `"closed"`, one table per kind (wooden, iron, secret doors; for a trap, open means revealed), so a session resumes with its doors as they were left. A save made before this was stored loads with every door shut. `explored_tiles` is each character's fog-of-war memory. The map always starts hidden after a load, so the DM can set up before showing it.

A light source with `"off": true` is put out: it keeps its place but lights nothing. `carried_light` is the radius in tiles of the light the character carries (0 or absent means none); it is not listed in `light_sources`, which holds only the lights placed on the map. `true_sight_radius` is the range of the True Sight condition for that character (absent means 24); it counts only while the character has the condition. `darkvision` says whether a character sees in the dark (absent, as in older saves, means no). `visibility_radius` is the default Darkvision range in tiles. A combatant's `sight_radius` overrides it for that character; `null` (or absent) means "use the default". The two key names are older than Darkvision: they used to hold a general sight radius, and are kept so that existing saves still load.

---

## Command-line Reference

```
python3 run_dnd_py.py [--mode MODE] [--dir PATH] [--verbose] [--super_verbose]
                      [--host HOST] [--port PORT]
                      [--name NAME]
                      [--password PASSWORD]
                      [--insecure] [--cert FILE] [--key FILE]
```

With no flags at all, the graphical launcher opens.

| Flag | Default | Description |
|------|---------|-------------|
| `--mode` | `dm` | `dm` (host a session) or `player` (connect to one) |
| `--dir` | `./` (the binary's own folder in a pre-built release) | Base directory for `Assets/`, `Maps/` and `Savegames/` |
| `--verbose` | off | Timestamped event logging |
| `--super_verbose` | off | Per-combatant comparison logs |
| `--host` | — | Player: the DM's IP address or hostname. Asked for in a dialog if omitted |
| `--port` | `8765` | WebSocket port |
| `--name` | — | Player: your character name. Asked for in a dialog if omitted |
| `--password` | — | DM: the session password (asked for in the terminal if omitted; blank = none). Player: the password the DM set, if any |
| `--insecure` | off | Player: skip TLS certificate verification (needed with the default self-signed certificate) |
| `--cert` / `--key` | `dm_cert.pem` / `dm_key.pem` | DM: TLS certificate and private key; generated on first launch if missing |

---

## Future Work

- **Meshnet play** — out-of-the-box support for overlay networks (e.g. Tailscale, ZeroTier) so players can connect without port forwarding
- **Public dice rolls** — an option to show a throw to all players (throws are seen by the thrower and the DM today)

---

## License

GPL-3.0-or-later — see [LICENSE](LICENSE).
