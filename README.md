# Football Scout Agent

**An AI-assisted football scouting demo.** Give it a full-match video and the match's event data; it picks the key moments, watches them, and writes a scouting report that recommends players: why, the evidence, the risks, the strongest counter-argument, and what to check next.

It is built to **support scouts, not replace them**. The agent watches the matches nobody has time for and turns them into a shortlist with evidence; people still make the call.

> Türkçe: [README.tr.md](README.tr.md)

| Summary | Recommended players |
|---|---|
| ![Report: summary tab](docs/report-summary.png) | ![Report: players tab](docs/report-players.png) |

The report and the command-line interface are in **Turkish**, because the demo was built for a Turkish-speaking scouting team. The rest of this page explains everything in English.

## How it works

```mermaid
flowchart LR
    S[Sofascore<br/>event data] --> M[Pick key<br/>moments]
    Y[YouTube<br/>match video] --> C[Sync match clock<br/>to video time]
    M --> C
    C --> F[Grab frames<br/>around each moment]
    F --> V[Claude vision:<br/>analyse each moment]
    S --> R[Claude: write the<br/>scouting report]
    V --> R
    R --> O[rapor.md +<br/>tabbed rapor.html]
```

1. **Match data.** Lineups with per-player stats, incidents, shot map with xG, live commentary and team stats are fetched from Sofascore.
2. **Key moments.** The most informative moments are chosen from the data: high-xG shots, goals, red cards, VAR decisions and, optionally, a focus player's actions.
3. **Video.** The match is downloaded from YouTube (720p, video only).
4. **Clock sync.** Claude reads the broadcast scoreboard on sampled frames to map match minutes to video time for both halves; the half-time break and pre-match coverage are handled. You can also set the kick-off times by hand.
5. **Moment analysis.** For each moment, Claude looks at a strip of frames together with the event data and the squad list, and reports what is visible, whether it matches the data, and how confident it is.
6. **Report.** Claude writes the scouting report from the stats and the moment analyses, and the script renders it as a tabbed HTML page with the frames.

Every claim in the report is tagged with its source: `[veri]` (data) or `[görüntü]` (video, with a confidence level).

Each step is cached under `runs/<event-id>/`. If a run stops halfway, the next one continues from where it stopped; failed analyses are retried and the report is rewritten on every run.

## Requirements

- Python 3.10 or newer
- `ffmpeg` and `ffprobe`
- [Deno](https://deno.com), only when downloading from YouTube (yt-dlp needs a JavaScript runtime)
- An [Anthropic API key](https://platform.claude.com)

It runs on macOS and on Linux (x86_64 and arm64). On Windows, run it on a Linux VM or in WSL. Native Windows has not been tested.

## Quick start

### macOS

```bash
git clone https://github.com/<you>/football-scout-agent.git
cd football-scout-agent
brew install ffmpeg deno
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # then add your ANTHROPIC_API_KEY
```

### Linux (Ubuntu/Debian, x86_64 or arm64)

```bash
git clone https://github.com/<you>/football-scout-agent.git
cd football-scout-agent
./setup_linux.sh        # ffmpeg, Deno, virtualenv, packages, .env
nano .env               # add your ANTHROPIC_API_KEY
source .venv/bin/activate
```

### Run

```bash
python scout_demo.py \
  --youtube "https://www.youtube.com/watch?v=..." \
  --sofascore "https://www.sofascore.com/football/match/...#id:12345678" \
  --profil "left-back under 23"
```

Then open `runs/12345678/rapor.html`.

## Options

| Option | Meaning |
|---|---|
| `--youtube` | Link to the full-match video |
| `--sofascore` | Sofascore match link ending in `#id:...`, or just the numeric match ID (`--event-id` also works) |
| `--oneri` | How many players to recommend (default 3) |
| `--profil` | The profile you are looking for, e.g. `"centre-back under 25"`; recommendations follow it |
| `--oyuncu` | Optional focus player; the report gets a separate section on them |
| `--h1`, `--h2` | Video time where the first and second half kick off (e.g. `3:12`, `1:02:40`); skips automatic sync |
| `--max-anlar` | Maximum number of moments to analyse (default 14) |
| `--video-yok` | Skip the video and write the report from data only (fallback) |
| `--sadece-html` | Rebuild `rapor.html` from the last run's `rapor.md` without calling the model |
| `--model` | Claude model to use (default from `ANTHROPIC_MODEL` in `.env`) |
| `--yenile` | Fetch the Sofascore data again instead of using the cache |
| `--cikti` | Output folder (default `runs/`) |

## Configuration

All settings live in `.env`; see [`.env.example`](.env.example).

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | Your API key (required) |
| `ANTHROPIC_MODEL` | Model to use (default `claude-sonnet-5-5`) |
| `SCOUT_CLUB` | Club the scout works for; used in the report prompt (optional) |
| `SCOUT_PROXY` | Proxy for Sofascore requests, e.g. `socks5h://127.0.0.1:1080` (optional, see [Running on a remote VM](#running-on-a-remote-vm)) |
| `YOUTUBE_PROXY` | Proxy for YouTube downloads, only if YouTube blocks your server (optional) |

## Output

```text
runs/<event-id>/
├── sofascore/      cached match data (JSON)
├── video.mp4       downloaded match video
├── sync.json       how the match clock was mapped to video time
├── sync_frames/    frames used to read the scoreboard
├── frames/         frames around each key moment
├── analyses/       one JSON analysis per moment
├── moments.json    the selected moments
├── rapor.md        the report (Markdown)
├── rapor.html      the report (tabbed HTML)
└── calisma.json    model usage and run time
```

The HTML report has four tabs:

- **Özet** (summary): match summary, recommended players, team stats card, match flow.
- **Oyuncular** (players): a card per recommendation and a watch list.
- **Kritik anlar** (key moments): the moment table and the frame evidence with "open in video" links.
- **Notlar** (notes): limitations and model usage.

Printing the page shows all tabs one after another.

## Running on a remote VM

This is useful when presenting from a laptop where you cannot install anything, for example a Windows machine with SSH access to a Linux VM.

1. **Set up the VM** with `./setup_linux.sh` and add your key to `.env`.
2. **Route Sofascore through the laptop.** Sofascore blocks cloud/data-centre IP addresses. Connect with a reverse SSH tunnel, so the VM gets a SOCKS proxy that leaves through the laptop's internet connection, and point the demo at it once:

   ```bash
   ssh -R 1080 user@vm                                              # on the laptop (macOS, Linux or Windows)
   echo 'SCOUT_PROXY=socks5h://127.0.0.1:1080' >> .env              # on the VM, once
   curl -s --socks5-hostname 127.0.0.1:1080 https://api.ipify.org  # on the VM: prints the laptop's IP
   ```

   The proxy only listens on the VM's localhost and exists while that SSH session is open. Only the small JSON requests use it; the VM downloads the video itself.
3. **If YouTube blocks the VM too,** either set `YOUTUBE_PROXY` the same way (slow: the whole video passes through the laptop) or prepare the run on a home connection and copy it across: `rsync -av --exclude .DS_Store runs/ user@vm:~/football-scout-agent/runs/`
4. **Show the report.** Start a web server on the VM that listens on localhost only and serves only the run folders: `python3 -m http.server 8000 --bind 127.0.0.1 --directory runs`. VS Code forwards the port automatically; with plain SSH, use `ssh -L 8000:localhost:8000 user@vm`. Then open `http://localhost:8000/<event-id>/rapor.html` on the laptop. Do not serve the project folder itself or open the port to the internet: the project folder contains your `.env`.

With the cache in place, a run only rewrites the report. To show the agent watching the moments live, delete `runs/<event-id>/analyses/` before running.

## Cost and time

A typical run makes about 16 model calls: one to read the scoreboard, one per key moment, and one for the report. Most input tokens are images. Every run prints its real token usage and saves it in `calisma.json` and on the report's Notes tab. See [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) for current rates.

## Troubleshooting

- **Sofascore returns 403.** On a cloud server, use `SCOUT_PROXY` (see [Running on a remote VM](#running-on-a-remote-vm)). Otherwise open the URLs from the error message in a browser and save each JSON response under `runs/<event-id>/sofascore/` with the file name given in the message, then run again.
- **Sync failed or frames show the wrong moment.** Find the kick-off of both halves in the video and pass them with `--h1` and `--h2`. The detected values and scoreboard readings are in `runs/<event-id>/sync.json`.
- **YouTube download fails.** Update yt-dlp with `pip install -U "yt-dlp[default]"` and check Deno with `deno --version`.
- **Start over.** Delete `runs/<event-id>/`, or just one sub-folder such as `analyses/`.

## Limitations and responsible use

- **This is a demo.** A single match is a small sample; the report recommends players to follow, not to sign.
- **There is no player tracking.** Who did what comes from the event data; the frames visually confirm or question it. Off-the-ball movement and defensive shape are not assessed.
- **Model output can be wrong.** Claims are tagged with their source and confidence so that a scout can check them.
- **Sofascore's API is unofficial and undocumented.** It may change or block requests at any time. Respect Sofascore's terms of use.
- **Use only footage you are allowed to use.** Videos, frames and reports stay in `runs/`, which is never committed.

## Security

- API keys belong only in `.env`. It is listed in `.gitignore`, and `setup_linux.sh` makes it readable by your user only.
- `.env.example` contains placeholders only. Never commit a real key; if one leaks, revoke it in the Anthropic Console.

## Project layout

```text
scout_demo.py      the whole pipeline (single file)
setup_linux.sh     one-time setup for Ubuntu/Debian
requirements.txt   Python packages
.env.example       configuration template
docs/              screenshots for this README
```

Built with the [Claude API](https://platform.claude.com) and [yt-dlp](https://github.com/yt-dlp/yt-dlp). Match data from [Sofascore](https://www.sofascore.com).
