# AoE4 Replay Launcher

Play **any kind of Age of Empires IV replay**: current, old, custom, or modded.
When a patch has made a replay incompatible with your game, the launcher reads
the game version from the replay and rebuilds that version from official Steam
files.

**Requirements** · Windows and Age of Empires IV installed through Steam. Your own copy works, and so does one shared with you through Steam Families.

| Replay type | Supported | What to expect |
|---|:---:|---|
| **Current patch** | ✅ | Plays immediately, with no game files to download and no Steam sign-in. |
| **Past patches** | ✅ | Plays on the exact build used to record the match, prepared for you. |
| **Custom games** | ✅ | Browse recent matches in their own tab or import a replay file. |
| **Modded games** | ✅ | Plays with the mods it was recorded with, and links to any that are missing. |

## Download and installation

### [⬇️ Download AoE4 Replay Launcher](https://github.com/EKYavsil/AoE4-Replay-Launcher/releases/latest/download/AoE4ReplayLauncher.zip)

1. Extract the **entire ZIP** to a writable location such as your Desktop.
   Avoid `Program Files` and don't run the launcher from inside the archive.
2. Double-click **`AoE4 Replay Launcher.exe`** in the main folder.
   The copy in the `current` subfolder starts automatically.
3. When prompted, allow a one-time Steam restart so the launcher can apply the game's
   [Steam launch options](#how-the-launcher-starts-the-game).

> [!WARNING]
> **Windows SmartScreen** may show “Windows protected your PC” because the
> release is unsigned. This warning is common for free, open-source apps
> distributed without a digital signature. If you downloaded the launcher
> from this repository, select **More info** → **Run anyway**.

**Built in the open.** The ZIP isn't put together on someone's computer.
GitHub Actions builds it straight from the source code in this repository, only
after the automated tests pass, and publishes it itself. You can read the
[build steps](https://github.com/EKYavsil/AoE4-Replay-Launcher/blob/main/.github/workflows/release.yml)
and see [every build](https://github.com/EKYavsil/AoE4-Replay-Launcher/actions/workflows/release.yml).

![AoE4 Replay Launcher desktop panel](docs/main.png)

## Features

- **Find a match.** Search by player name or profile ID, browse match history
  by page, or filter by date, game mode, and civilization. Select two players to
  see their head-to-head games. You can also find a player’s custom games
  in a separate tab and download their replays.
- **Check match details.** See the date, mode, map, civilizations, and winner
  before downloading a replay.
- **Watch or import replays.** Download matches through the official Relic API
  or open local `.rec` and `.gz` files. Play or delete downloads from the panel.
- **Read the match chat.** Open the chat of a downloaded replay without
  starting the game. The launcher also gathers the other players' messages
  while their replays are still available.
- **Play Guess the Elo.** Watch three ranked 1v1 replays with player names
  hidden. Guess the target player’s MMR in each match to earn up to 15,000
  points per round.
- **Manage disk space.** Check how much space saved builds use and keep
  selected versions ready for offline playback.

**Looking for an older custom game?** Relic only shows each player’s ten
most recent custom games, even if you browse more pages. Import the replay
file manually if the match is missing.

**Missing a mod?** The game can silently fall back to its default rules,
causing playback to diverge from the original match. The launcher blocks
playback and shows the missing mod's name and page. Subscribe to the mod
in the game's Mods browser, then try again.

## Guess the Elo

Can you tell a player's rating from the way they play? Each game hides the
players' names in three random ranked 1v1 matches drawn from across the
ladder. All three matches use your installed game version.

![Guess the Elo with three ranked matches](docs/guess-the-elo.png)

1. Select **New Game**, then press **Watch** on the first match.
2. Watch **Target**. The launcher turns off Free Camera so you see where
   the player was looking.
3. Enter your MMR estimate and select **Lock in guess** at any point during
   playback. The match card reveals the players, map, and actual MMR.
4. Repeat for the remaining two matches and try to beat your saved best score.

A guess within **25 MMR** earns **5,000 points**. Outside that range, the
score drops by 10 points per MMR of error and reaches zero at 500 MMR off.
A perfect game earns **15,000 points**.

## Steam sign-in and privacy

The launcher asks you to sign in only when it needs to download historical
game files. Steam verifies that your account has access to Age of Empires IV,
owned or shared through Steam Families, before providing them.

The recommended method is to scan the QR code and approve the sign-in
in the Steam mobile app. You can also sign in with a username and password
through the Steam downloader.

The launcher never stores your Steam password. It may cache your account
name and Steam's remembered sign-in data locally for future downloads.

## How it works

### Rebuilding a historical version

AoE4 replays require the exact game build used to record them. For an older
replay, the launcher follows these steps.

```mermaid
flowchart TD
    A["Read the build number from the replay"] --> B["Look up the Steam depot manifest"]
    B --> C{"Is the delta stored locally?"}
    C -->|No| D["Download required Steam files and store the delta in restic"]
    D --> E["Restore the delta"]
    C -->|Yes| E
    E --> F["Combine historical files with unchanged files from the installed game"]
    F --> G["Launch through Steam using the replay date"]
```

The **delta** contains only files that differ from your current installation.
The launcher uses hard links to combine unchanged game files with restored
historical files, avoiding a full copy of the game for every patch.

A scheduled job records new Steam manifests. The launcher refreshes its
build map at startup so it can support new patches without an application update.

### How the launcher starts the game

Starting AoE4 directly can leave it with an incomplete Steam session and
cause longer replays to crash. The launcher uses Steam's **Launch Options**
to run a small helper called `steamshim.exe` inside a full Steam session.

For historical matches, the helper starts the rebuilt game through RunAsDate
using the replay's original date. Current matches launch directly through Steam.

When you press **Play** in Steam without
requesting a replay, the helper starts the game normally and reapplies any
custom launch options you already had.

### Storage and deduplication

The first launch of an older build can take time. Your connection determines
download speed, while disk performance affects how quickly the launcher
restores files and assembles the build.

| Build state | When you can play again |
|---|---|
| **Ready in the current session** | Play again immediately while the launcher remains open. |
| **Saved after playback** | Play immediately, even offline, across sessions. |
| **Unsaved when the launcher closes** | The launcher removes the assembled build but keeps the delta in restic. It can rebuild locally without another download. |

AoE4's `.sga` archives are already compressed, but consecutive versions share
much of the same data. [restic](https://restic.net/) uses content-defined
deduplication to store shared chunks once. As a result, a Steam download
can be larger than the space it ultimately adds to the cache.

Measurements from approximately one year of historical builds showed the
following savings.

| Measurement | Result |
|---|---:|
| Raw delta data | ~140 GB |
| Stored after deduplication | ~55 GB |
| **Disk space saved** | **~61%** |

## Building from source

```console
git clone https://github.com/EKYavsil/AoE4-Replay-Launcher
cd AoE4-Replay-Launcher
```

Run **`setup.bat`** from the repository root. It finds Python 3.12 or newer,
creates a virtual environment, installs the project in editable mode, and
creates `config.local.toml`. Changes pulled with `git pull` take effect
without rerunning setup.

If Python is missing, setup offers to install it through `winget`, which may
prompt for administrator approval. You can also install Python 3.12+ from
[python.org](https://www.python.org/downloads/), select **Add python.exe to
PATH**, and run setup again. Creating the virtual environment and installing
the project require no special permissions.

Open **`AoE4-Replay-Launcher.vbs`** to start the desktop panel, or play a
local replay from the command line.

```console
aoe4replay watch "C:\path\to\replay.rec"
```

## CLI commands

| Command | Purpose |
|---|---|
| `aoe4replay panel` | Open the desktop panel. |
| `aoe4replay watch <replay.rec>` | Reconstruct the required build and play the replay. |
| `aoe4replay add <replay.rec>` | Download and store the required build without launching it. |
| `aoe4replay ingest <cache-dir>` | Import an existing `delta_*` cache into restic. |
| `aoe4replay check` | Verify the integrity of the restic repository. |
| `aoe4replay list` | List stored builds and restic snapshots. |
| `aoe4replay reindex` | Rebuild the reusable-file index. |

## External tools

The launcher downloads these tools from their official sources on first use.

| Tool | Purpose | Official source |
|---|---|---|
| restic (BSD-2-Clause) | Store and restore historical deltas | [GitHub releases](https://github.com/restic/restic/releases) |
| DepotDownloader | Download historical files from Steam | [GitHub releases](https://github.com/SteamRE/DepotDownloader/releases) |
| RunAsDate (complete x64 package) | Start historical builds with the replay date | [NirSoft](https://www.nirsoft.net/utils/run_as_date.html) |

## License and third-party notice

The original source code and documentation in this repository are licensed under
the MIT License.

Third-party tools, dependencies, game files, assets, names, and trademarks remain
subject to their respective licenses and terms. See [LICENSE](LICENSE) for
the complete notices.

This project does not distribute Age of Empires IV game files. Historical files
are downloaded directly from Steam for users who own the game and remain subject
to the applicable Steam and game terms.

This project is not endorsed by, sponsored by, or affiliated with Microsoft,
World's Edge, Relic Entertainment, Steam, or Valve.
