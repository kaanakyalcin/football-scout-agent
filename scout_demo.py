#!/usr/bin/env python3
"""Scouting demo: a YouTube match video plus Sofascore match data -> an AI scouting report.

Steps (each one is cached under runs/<event-id>/, so a re-run continues where it stopped):
  1. Sofascore: event, lineups (with player stats), incidents, shot map, commentary, team stats
  2. Moments: pick the key moments from the event data (shots by xG, goals, red cards, focus player)
  3. Video: download from YouTube (720p, video only)
  4. Sync: map the match clock to video time (read from the scoreboard by the model, or --h1/--h2),
     then grab frames around each moment
  5. Analysis: the model looks at each moment's frames together with the event data
  6. Report: the model writes a Turkish scouting report; rendered to HTML with the frames

Usage:
  python scout_demo.py --youtube URL --sofascore URL [--oyuncu "Player Name"] [--profil "..."]
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = "claude-sonnet-5-5"
SOFASCORE_API = "https://www.sofascore.com/api/v1"
SOFASCORE_PARTS = {
    "event": "",
    "lineups": "/lineups",
    "incidents": "/incidents",
    "shotmap": "/shotmap",
    "comments": "/comments",
    "statistics": "/statistics",
}
HALF_SECONDS = 45 * 60


class DemoError(Exception):
    """An error with a message meant for the person running the demo."""


def log(msg: str) -> None:
    print(f"[scout] {msg}", flush=True)


# --------------------------------------------------------------------------- config

def load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_file)
        return
    except ImportError:
        pass
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def parse_clock(text: Optional[str]) -> Optional[float]:
    """'1:02:40', '62:40' or '3760' -> seconds."""
    if not text:
        return None
    parts = [float(p) for p in str(text).strip().split(":")]
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def fmt_video_time(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def youtube_id(url: str) -> Optional[str]:
    m = re.search(r"(?:v=|youtu\.be/|/live/|/embed/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else None


# --------------------------------------------------------------------------- Sofascore

def parse_event_id(sofascore: Optional[str], event_id: Optional[int]) -> int:
    if event_id:
        return int(event_id)
    if sofascore:
        if sofascore.strip().isdigit():
            return int(sofascore.strip())
        m = re.search(r"#id:(\d+)", sofascore) or re.search(r"/event/(\d+)", sofascore)
        if m:
            return int(m.group(1))
    raise DemoError(
        "Sofascore maç ID'si bulunamadı. Linkin sonunda '#id:12345678' olmalı ya da --event-id ile verin."
    )


def http_get_json(url: str) -> Any:
    # Sofascore blocks cloud/data-centre IPs; SCOUT_PROXY sends its requests through another connection,
    # e.g. an SSH tunnel from a laptop (ssh -R 1080 user@vm, then SCOUT_PROXY=socks5h://127.0.0.1:1080).
    proxy = os.environ.get("SCOUT_PROXY", "").strip() or None
    try:
        from curl_cffi import requests as creq  # browser-like TLS, Sofascore blocks plain clients
    except ImportError:
        creq = None
        if proxy:
            raise DemoError("SCOUT_PROXY için curl_cffi gerekli: pip install -r requirements.txt") from None
    if creq is not None:
        try:
            resp = creq.get(url, impersonate="chrome", timeout=30, proxy=proxy)
        except Exception as e:  # connection-level failure (e.g. the tunnel is not open)
            hint = (f" SCOUT_PROXY={proxy} ayarlı: tünel açık mı? (dizüstünden: ssh -R 1080 kullanici@vm)"
                    if proxy else "")
            raise DemoError(f"Sofascore'a bağlanılamadı: {type(e).__name__}: {str(e)[:200]}.{hint}") from None
        status, body = resp.status_code, resp.text
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, body = r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            status, body = e.code, ""
    if status != 200:
        hint = ("" if proxy or status != 403 else
                "\nBulut sunucusundaysanız Sofascore bu IP'yi engelliyor olabilir: README'deki SCOUT_PROXY (SSH tüneli) "
                "yöntemini kullanın.")
        raise DemoError(f"Sofascore {status} döndürdü: {url}{hint}")
    return json.loads(body)


def fetch_sofascore(event_id: int, run_dir: Path, refresh: bool) -> dict:
    folder = run_dir / "sofascore"
    folder.mkdir(parents=True, exist_ok=True)
    data = {}
    for name, suffix in SOFASCORE_PARTS.items():
        path = folder / f"{name}.json"
        if refresh or not path.exists():
            url = f"{SOFASCORE_API}/event/{event_id}{suffix}"
            try:
                payload = http_get_json(url)
            except DemoError as e:
                if name in ("comments", "shotmap", "statistics"):
                    log(f"Uyarı: {name} alınamadı ({e}); onsuz devam ediliyor.")
                    payload = {}
                else:
                    raise DemoError(
                        f"{e}\nÇözüm: bu adresi tarayıcıda açıp JSON'u {path} olarak kaydedin ve tekrar çalıştırın."
                    ) from None
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        data[name] = json.loads(path.read_text(encoding="utf-8"))
    return data


@dataclass
class Player:
    name: str
    side: str  # home / away
    team: str
    number: str
    position: str
    substitute: bool
    minutes: int
    rating: Optional[float]
    stats: dict
    age: Optional[int] = None
    market_value: Optional[float] = None  # EUR, Sofascore estimate


@dataclass
class Match:
    event_id: int
    home: str
    away: str
    home_score: int
    away_score: int
    competition: str
    season: str
    round: Optional[int]
    date: str
    venue: str
    kits: dict
    players: list
    team_stats: dict  # period -> list of (name, home, away)
    shots: list
    incidents: list
    comments: list

    def team(self, side: str) -> str:
        return self.home if side == "home" else self.away


def build_match(event_id: int, raw: dict) -> Match:
    ev = raw["event"].get("event", {})
    home = ev.get("homeTeam", {}).get("name", "Ev sahibi")
    away = ev.get("awayTeam", {}).get("name", "Deplasman")
    lineups = raw.get("lineups", {})
    start = ev.get("startTimestamp")
    players, kits = [], {}
    for side, team in (("home", home), ("away", away)):
        block = lineups.get(side, {})
        kits[side] = {
            "team": team,
            "shirt": block.get("playerColor", {}).get("primary"),
            "number": block.get("playerColor", {}).get("number"),
            "goalkeeper": block.get("goalkeeperColor", {}).get("primary"),
            "formation": block.get("formation"),
        }
        for p in block.get("players", []):
            stats = p.get("statistics") or {}
            info = p.get("player", {})
            born = info.get("dateOfBirthTimestamp")
            age = int((start - born) // (365.25 * 86400)) if start and born else None
            value = (info.get("proposedMarketValueRaw") or {}).get("value") or info.get("proposedMarketValue")
            players.append(
                Player(
                    name=info.get("name", "?"),
                    side=side,
                    team=team,
                    # the matchday shirt number, not the profile number (they differ for many players)
                    number=str(p.get("shirtNumber") or p.get("jerseyNumber") or info.get("jerseyNumber") or "?"),
                    position=p.get("position") or info.get("position") or "?",
                    substitute=bool(p.get("substitute")),
                    minutes=int(stats.get("minutesPlayed") or 0),
                    rating=stats.get("rating"),
                    stats=stats,
                    age=age,
                    market_value=float(value) if value else None,
                )
            )
    team_stats = {}
    for period in raw.get("statistics", {}).get("statistics", []):
        rows = []
        for group in period.get("groups", []):
            for item in group.get("statisticsItems", []):
                rows.append((item.get("name"), item.get("home"), item.get("away")))
        team_stats[period.get("period", "ALL")] = rows
    return Match(
        event_id=event_id,
        home=home,
        away=away,
        home_score=ev.get("homeScore", {}).get("current", 0),
        away_score=ev.get("awayScore", {}).get("current", 0),
        competition=ev.get("tournament", {}).get("uniqueTournament", {}).get("name")
        or ev.get("tournament", {}).get("name", ""),
        season=ev.get("season", {}).get("name", ""),
        round=(ev.get("roundInfo") or {}).get("round"),
        date=time.strftime("%d.%m.%Y", time.gmtime(start)) if start else "",
        venue=(ev.get("venue") or {}).get("name", ""),
        kits=kits,
        players=players,
        team_stats=team_stats,
        shots=raw.get("shotmap", {}).get("shotmap", []),
        incidents=raw.get("incidents", {}).get("incidents", []),
        comments=raw.get("comments", {}).get("comments", []),
    )


# --------------------------------------------------------------------------- moments

@dataclass
class Moment:
    id: str
    half: int
    clock: float  # match clock in seconds (second half continues from 45:00)
    minute: str
    kind: str
    side: Optional[str]
    player: Optional[str]
    summary: str
    precise: bool
    score: float = 0.0
    video_time: Optional[float] = None
    frames: list = field(default_factory=list)


def minute_label(time_min: Optional[int], added: Optional[int]) -> str:
    if time_min is None:
        return "?"
    if added and added < 100:
        return f"{time_min}+{added}'"
    return f"{time_min}'"


def half_of(time_min: int, added: Optional[int]) -> int:
    # Sofascore counts second-half minutes from 46'; 45' and 45+x' are first half
    return 1 if time_min <= 45 else 2


SHOT_RESULT = {"goal": "gol", "save": "kaleci kurtardı", "miss": "dışarı", "block": "bloklandı", "post": "direkten döndü"}
BODY = {"right-foot": "sağ ayak", "left-foot": "sol ayak", "head": "kafa", "other": "diğer"}
SITUATION = {"assisted": "pasla gelen", "regular": "akan oyun", "fast-break": "hızlı hücum", "set-piece": "duran top",
             "corner": "korner", "free-kick": "serbest vuruş", "throw-in-set-piece": "taç sonrası", "penalty": "penaltı"}


def select_moments(match: Match, focus: Optional[str], limit: int) -> list:
    moments: list[Moment] = []
    for s in match.shots:
        t, added = s.get("time"), s.get("addedTime")
        if t is None:
            continue
        xg = float(s.get("xg") or 0)
        result = s.get("shotType", "")
        name = (s.get("player") or {}).get("name")
        clock = float(s.get("timeSeconds") if s.get("timeSeconds") is not None else (t - 1) * 60 + 30)
        score = xg + (3 if result == "goal" else 0) + (0.5 if focus and name and focus.lower() in name.lower() else 0)
        moments.append(
            Moment(
                id="",
                half=half_of(t, added),
                clock=clock,
                minute=minute_label(t, added),
                kind="gol" if result == "goal" else "şut",
                side="home" if s.get("isHome") else "away",
                player=name,
                summary=(
                    f"{name} şutu, {BODY.get(s.get('bodyPart'), s.get('bodyPart', ''))}, "
                    f"{SITUATION.get(s.get('situation'), s.get('situation', ''))}; sonuç: {SHOT_RESULT.get(result, result)}; xG {xg:.2f}"
                ),
                precise=s.get("timeSeconds") is not None,
                score=score,
            )
        )
    for inc in match.incidents:
        kind = inc.get("incidentType")
        t, added = inc.get("time"), inc.get("addedTime")
        if t is None or kind not in ("card", "penalty", "varDecision"):
            continue
        cls = inc.get("incidentClass", "")
        if kind == "card" and cls not in ("red", "yellowRed"):
            continue
        name = (inc.get("player") or {}).get("name") or inc.get("playerName")
        moments.append(
            Moment(
                id="",
                half=half_of(t, added),
                clock=float(inc.get("timeSeconds") or (t - 1) * 60 + 30),
                minute=minute_label(t, added),
                kind="kırmızı kart" if kind == "card" else kind,
                side="home" if inc.get("isHome") else "away",
                player=name,
                summary=f"{kind} {cls} {name or ''}".strip(),
                precise=inc.get("timeSeconds") is not None,
                score=2.0,
            )
        )
    if focus:
        for c in match.comments:
            text, t = c.get("text", ""), c.get("time")
            name = (c.get("player") or {}).get("name", "")
            if t is None or not (focus.lower() in text.lower() or focus.lower() in name.lower()):
                continue
            if c.get("type") in ("scoreChange", "shotOffTarget", "shotOnTarget", "attemptBlocked", "attemptSaved") and any(
                m.player and focus.lower() in m.player.lower() and abs(m.clock - ((t - 1) * 60 + 30)) < 90 for m in moments
            ):
                continue  # already covered by the shot map
            moments.append(
                Moment(
                    id="",
                    half=1 if t <= 45 else 2,
                    clock=float((t - 1) * 60 + 30),
                    minute=f"{t}'",
                    kind="odak oyuncu",
                    side="home" if c.get("isHome") else "away",
                    player=name or focus,
                    summary=f"Maç anlatımı: {text}",
                    precise=False,
                    score=0.6,
                )
            )
    moments.sort(key=lambda m: m.score, reverse=True)
    picked: list[Moment] = []
    for m in moments:  # keep the stronger of two moments a few seconds apart: they share frames
        if any(p.half == m.half and abs(p.clock - m.clock) < 15 for p in picked):
            continue
        picked.append(m)
        if len(picked) == limit:
            break
    picked.sort(key=lambda m: m.clock)
    for i, m in enumerate(picked, 1):
        m.id = f"m{i:02d}"
    return picked


# --------------------------------------------------------------------------- video

def require_tool(name: str, hint: str) -> str:
    path = shutil.which(name)
    if not path:
        raise DemoError(f"'{name}' bulunamadı. Kurulum: {hint}")
    return path


def download_video(url: str, run_dir: Path) -> Path:
    existing = sorted(run_dir.glob("video.*"))
    existing = [p for p in existing if p.suffix in (".mp4", ".webm", ".mkv")]
    if existing:
        return existing[0]
    require_tool("deno", "macOS: brew install deno · Linux: ./setup_linux.sh  (yt-dlp YouTube için Deno istiyor)")
    try:
        import yt_dlp
    except ImportError:
        raise DemoError("yt-dlp kurulu değil: pip install -r requirements.txt") from None
    log("Video indiriliyor (720p, sessiz)…")
    opts = {
        "format": "bv*[height<=720][ext=mp4]/bv*[height<=720]/b[height<=720]/b",
        "outtmpl": str(run_dir / "video.%(ext)s"),
        "quiet": True,
        "noprogress": False,
        "noplaylist": True,
    }
    youtube_proxy = os.environ.get("YOUTUBE_PROXY", "").strip()
    if youtube_proxy:  # the video then travels through the proxy's connection: slow over a laptop tunnel
        opts["proxy"] = youtube_proxy
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except yt_dlp.utils.DownloadError as e:
        message = str(e).removeprefix("ERROR: ")
        if "not a bot" in message or "Sign in to confirm" in message:
            hint = ("YouTube bu makinenin IP adresini engelliyor (bulut sunucularında sık görülür). Çözüm: SSH tüneli "
                    "açıkken .env'e YOUTUBE_PROXY=socks5h://127.0.0.1:1080 ekleyin ya da videoyu başka bir makinede "
                    f"indirip {run_dir / 'video.mp4'} olarak kopyalayın.")
        else:
            hint = "'pip install -U \"yt-dlp[default]\"' ile güncelleyip tekrar deneyin."
        raise DemoError(f"Video indirilemedi: {message[:300]}\n{hint}") from None
    files = [p for p in run_dir.glob("video.*") if p.suffix in (".mp4", ".webm", ".mkv")]
    if not files:
        raise DemoError("Video indirilemedi. 'pip install -U yt-dlp' ile güncelleyip tekrar deneyin.")
    return files[0]


def video_duration(video: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(video)],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(out.stdout.strip())


def extract_frame(video: Path, at: float, out: Path, width: int) -> Path:
    if not out.exists():
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, at):.2f}", "-i", str(video),
             "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "3", str(out)],
            check=True,
        )
    return out


# --------------------------------------------------------------------------- model

class Analyst:
    def __init__(self, model: str):
        try:
            import anthropic
        except ImportError:
            raise DemoError("anthropic paketi kurulu değil: pip install -r requirements.txt") from None
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise DemoError("ANTHROPIC_API_KEY tanımlı değil. .env dosyasına ekleyin (.env.example'a bakın).")
        self.client = anthropic.Anthropic(max_retries=4)
        self.model = model
        self.usage = {"input": 0, "output": 0, "calls": 0}

    def ask(self, prompt: str, images: tuple = (), max_tokens: int = 4000, system: Optional[str] = None) -> str:
        content: list = []
        for img in images:
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg",
                           "data": base64.b64encode(Path(img).read_bytes()).decode()},
            })
        content.append({"type": "text", "text": prompt})
        kwargs = {"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]}
        if system:
            kwargs["system"] = system
        text = ""
        for _ in range(3):
            # streaming: long reports would otherwise hit the SDK's non-streaming time limit
            with self.client.messages.stream(**kwargs) as stream:
                resp = stream.get_final_message()
            self.usage["input"] += resp.usage.input_tokens
            self.usage["output"] += resp.usage.output_tokens
            self.usage["calls"] += 1
            text = "".join(block.text for block in resp.content if getattr(block, "type", "") == "text")
            if resp.stop_reason != "max_tokens":
                return text
            kwargs["max_tokens"] = min(kwargs["max_tokens"] * 2, 32000)
            log(f"    yanıt uzunluk sınırına takıldı, {kwargs['max_tokens']} token sınırıyla yeniden isteniyor")
        log("    uyarı: yanıt hâlâ uzunluk sınırında, kesik olabilir")
        return text


def extract_json(text: str) -> Any:
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1)
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        raise ValueError("Model yanıtında JSON bulunamadı")
    start = min(starts)  # the outermost value opens first
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except json.JSONDecodeError:
        closer = "}" if text[start] == "{" else "]"
        return json.loads(text[start:text.rfind(closer) + 1])


# --------------------------------------------------------------------------- sync

SYNC_VERSION = 2


def cluster_center(values: list, tolerance: float = 20.0) -> tuple:
    """The centre of the largest group of values that agree within +-tolerance seconds, and its size."""
    best: list = []
    for v in values:
        group = [w for w in values if abs(w - v) <= tolerance]
        if len(group) > len(best):
            best = group
    return (statistics.median(best), len(best)) if best else (None, 0)


def sync_video(video: Path, duration: float, run_dir: Path, analyst: Optional[Analyst],
               h1: Optional[str], h2: Optional[str]) -> dict:
    path = run_dir / "sync.json"
    if h1 and h2:
        result = {"h1": parse_clock(h1), "h2": parse_clock(h2), "method": "elle", "version": SYNC_VERSION}
        path.write_text(json.dumps(result), encoding="utf-8")
        return result
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("version") == SYNC_VERSION:
            return cached
    if analyst is None:
        raise DemoError("Zaman eşleme için --h1 ve --h2 verin.")
    log("    skor tabelasından maç saati okunuyor…")
    folder = run_dir / "sync_frames"
    folder.mkdir(exist_ok=True)
    step = max(90.0, duration / 60)
    times = [t for t in frange(60.0, duration - 30, step)][:60]
    frames = [extract_frame(video, t, folder / f"s{i:02d}.jpg", 960) for i, t in enumerate(times)]
    prompt = (
        "Bunlar bir futbol maçı yayınından eşit aralıklarla alınmış kareler. Her karede yayın grafiğindeki "
        "oyun saatini ve devreyi oku. Bazı yayınlar ikinci yarıda saati 45:00'ten devam ettirir, bazıları "
        "00:00'dan yeniden başlatır (ör. '2T 01:32', '2H 01:32'). Saati tabelada gördüğün gibi yaz; devreyi "
        "tabeladaki işaretten (1T/2T, 1H/2H, 1st/2nd) ya da saatten çıkar. Maç öncesi geri sayım, devre arası, "
        "reklam, tekrar görüntüsü ya da oyun saati görünmüyorsa saat için null yaz.\n"
        "Sadece JSON dizi döndür: [{\"i\": 0, \"yari\": 1, \"saat\": \"08:14\"}, "
        "{\"i\": 1, \"yari\": null, \"saat\": null}, …]. "
        f"Toplam {len(frames)} kare var, i 0'dan başlar."
    )
    readings = extract_json(analyst.ask(prompt, tuple(frames), max_tokens=8000))
    first, second, kept = [], [], []
    for r in readings if isinstance(readings, list) else []:
        try:
            i, clock = int(r.get("i")), parse_clock(r.get("saat"))
            half = int(r["yari"]) if r.get("yari") not in (None, "") else None
        except (TypeError, ValueError, KeyError):
            continue
        if clock is None or not 0 <= i < len(times):
            continue
        t = times[i]
        if half == 2 or (half is None and clock >= 48 * 60):
            into_half = clock - HALF_SECONDS if clock >= HALF_SECONDS else clock  # both clock styles
            second.append(t - into_half)
        elif half == 1:
            first.append(t - clock)
        else:
            continue  # half unknown and clock under 48:00: ambiguous
        kept.append({"t": round(t, 1), "yari": half, "saat": r.get("saat")})
    h1_off, n1 = cluster_center(first)
    h2_off, n2 = cluster_center(second)
    if n1 < 2:
        raise DemoError("Skor tabelasından ilk yarının saati okunamadı. --h1 ve --h2 ile başlama anlarını verin.")
    if n2 < 2:
        raise DemoError("İkinci yarının başlangıcı bulunamadı. --h2 ile verin (videoda ikinci yarının başladığı an).")
    gap = h2_off - h1_off
    if not (HALF_SECONDS <= gap <= HALF_SECONDS + 50 * 60):
        raise DemoError(
            f"Okunan yarı başlangıçları tutarsız (1. yarı {fmt_video_time(h1_off)}, 2. yarı {fmt_video_time(h2_off)}). "
            "--h1 ve --h2 ile verin."
        )
    result = {"h1": h1_off, "h2": h2_off, "method": "skor tabelası", "version": SYNC_VERSION,
              "uyusan_okuma": [n1, n2], "okumalar": kept}
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def frange(start: float, stop: float, step: float):
    t = start
    while t < stop:
        yield t
        t += step


def to_video_time(m: Moment, sync: dict) -> float:
    if m.half == 1:
        return sync["h1"] + m.clock
    return sync["h2"] + (m.clock - HALF_SECONDS)


# --------------------------------------------------------------------------- analysis

def roster_text(match: Match) -> str:
    lines = []
    for side in ("home", "away"):
        kit = match.kits[side]
        lines.append(
            f"{kit['team']} — forma rengi #{kit['shirt']}, numara rengi #{kit['number']}, "
            f"kaleci #{kit['goalkeeper']}, diziliş {kit['formation']}"
        )
        played = [p for p in match.players if p.side == side and p.minutes > 0]
        lines.append("  " + ", ".join(f"{p.number} {p.name} ({p.position})" for p in played))
    return "\n".join(lines)


def analyse_moment(analyst: Analyst, match: Match, m: Moment, roster: str, out: Path) -> dict:
    key = f"{m.summary}|{round(m.video_time or 0)}"  # a cached analysis is reused only for the same moment
    if out.exists():
        cached = json.loads(out.read_text(encoding="utf-8"))
        if cached.get("anahtar") == key and not cached.get("hata"):
            return cached
    team = match.team(m.side) if m.side else ""
    prompt = f"""Sen bir futbol scout'usun. Aşağıdaki kareler {match.home}–{match.away} maçında {m.minute} civarındaki bir andan,
yaklaşık 2'şer saniye arayla alındı (ilk kare olaydan önce).
Olay verisi: {m.summary} (takım: {team}).
Kadrolar ve formalar:
{roster}

Sadece karelerde gerçekten gördüğünü yaz; göremediğin şeyi tahmin etme. Forma numarası okunamıyorsa "okunamadı" de.
Sadece JSON döndür:
{{"gorunen": "kısa, somut anlatım (2-3 cümle)",
 "veriyle_uyumlu": true | false | null,
 "oyuncular": [{{"isim": "kadrodan isim ya da null", "numara": "7 ya da okunamadı", "takim": "...", "gozlem": "ne yaptı"}}],
 "scout_notu": "oyuncu değerlendirmesi için anlamlı tek gözlem",
 "guven": "yüksek | orta | düşük"}}"""
    result, error = None, None
    for _ in range(2):  # one retry: a malformed answer is usually a one-off
        try:
            result = extract_json(analyst.ask(prompt, tuple(m.frames), max_tokens=4000))
            if isinstance(result, dict):
                break
            error, result = "yanıt beklenen biçimde değil", None
        except Exception as e:
            error = str(e)
    if not isinstance(result, dict):  # one bad moment must not stop the demo; not cached, retried next run
        result = {"gorunen": "Bu an analiz edilemedi.", "veriyle_uyumlu": None, "oyuncular": [],
                  "scout_notu": "", "guven": "düşük", "hata": error}
    result["anahtar"] = key
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


STAT_LABELS = [
    ("rating", "puan"), ("accuratePass", "isabetli pas"), ("totalPass", "pas"), ("keyPass", "kilit pas"),
    ("goals", "gol"), ("goalAssist", "asist"), ("expectedGoals", "xG"), ("expectedAssists", "xA"),
    ("onTargetScoringAttempt", "isabetli şut"), ("shotOffTarget", "isabetsiz şut"),
    ("bigChanceCreated", "büyük fırsat yarattı"), ("bigChanceMissed", "büyük fırsat kaçırdı"),
    ("duelWon", "ikili kazandı"), ("duelLost", "ikili kaybetti"), ("aerialWon", "hava kazandı"),
    ("aerialLost", "hava kaybetti"), ("wonTackle", "başarılı müdahale"), ("totalTackle", "müdahale"),
    ("interceptionWon", "top kesme"), ("totalClearance", "uzaklaştırma"), ("ballRecovery", "top kazanma"),
    ("wonContest", "başarılı çalım"), ("totalContest", "çalım denemesi"), ("challengeLost", "çalım yedi"),
    ("dispossessed", "top kaptırdı"), ("possessionLostCtrl", "top kaybı"), ("accurateCross", "isabetli orta"),
    ("totalCross", "orta"), ("accurateLongBalls", "isabetli uzun top"), ("totalLongBalls", "uzun top"),
    ("saves", "kurtarış"), ("goalsPrevented", "gol önleme"), ("fouls", "faul"), ("errorLeadToAShot", "şuta giden hata"),
]


def players_text(match: Match) -> str:
    lines = []
    order = {"G": 0, "D": 1, "M": 2, "F": 3}
    for p in sorted(match.players, key=lambda p: (p.side != "home", p.substitute, order.get(p.position, 4))):
        if p.minutes <= 0:
            continue
        stats = []
        for key, label in STAT_LABELS:
            value = p.stats.get(key)
            if value in (None, 0, 0.0):
                continue
            stats.append(f"{label} {round(value, 2) if isinstance(value, float) else value}")
        age = f"{p.age} yaş" if p.age else "yaş ?"
        value = fmt_eur(p.market_value) if p.market_value else "değer ?"
        lines.append(f"- {p.name} | {p.team} #{p.number} | {p.position} | {age} | piyasa değeri {value} | "
                     f"{p.minutes} dk | " + ", ".join(stats))
    return "\n".join(lines)


def fmt_eur(value: float) -> str:
    return f"€{value / 1e6:.1f} milyon".replace(".", ",") if value >= 1e6 else f"€{value / 1e3:.0f} bin"


def team_stats_text(match: Match) -> str:
    out = []
    for period, title in (("ALL", "Maç"), ("1ST", "1. yarı"), ("2ND", "2. yarı")):
        rows = match.team_stats.get(period)
        if not rows:
            continue
        wanted = {"Ball possession", "Expected goals", "Big chances", "Total shots", "Shots on target",
                  "Goalkeeper saves", "Corner kicks", "Passes", "Final third entries", "Touches in penalty area",
                  "Duels", "Aerial duels", "Tackles", "Interceptions", "Clearances", "Fouls"}
        picked = [f"{n}: {h}–{a}" for n, h, a in rows if n in wanted]
        seen, uniq = set(), []
        for item in picked:
            if item not in seen:
                seen.add(item)
                uniq.append(item)
        out.append(f"{title}: " + "; ".join(uniq))
    return "\n".join(out)


def write_report(analyst: Analyst, match: Match, moments: list, analyses: dict, focus: Optional[str],
                 profile: Optional[str], picks: int, out: Path) -> str:
    moment_lines = []
    for m in moments:
        a = analyses.get(m.id, {})
        vt = f"video {fmt_video_time(m.video_time)}" if m.video_time is not None else "video yok"
        moment_lines.append(
            f"- {m.minute} ({vt}) {m.kind} — veri: {m.summary}\n"
            f"  görüntü: {a.get('gorunen', 'görüntü yok')} | veriyle uyumlu: {a.get('veriyle_uyumlu')} | "
            f"scout notu: {a.get('scout_notu', '')} | güven: {a.get('guven', '-')}"
        )
    profile_rule = (
        f"- Kulübün aradığı profil: {profile}. Önerileri öncelikle bu profile uyan oyunculardan seç; "
        "uyan oyuncu yoksa bunu açıkça yaz ve en yakın adayları öner."
        if profile else
        "- Profil verilmedi: pozisyon fark etmeksizin bu maçta en güçlü bireysel sinyali veren oyuncuları seç."
    )
    focus_part = (
        f"\n## Odak oyuncu: {focus}\nBu oyuncuyu ayrıntılı değerlendir: rolü, güçlü ve zayıf yönleri, "
        "kanıtlar, öneri ve izlenmesi gereken konular.\n" if focus else ""
    )
    club = os.environ.get("SCOUT_CLUB", "").strip()
    team = f"{club} scout ekibi" if club else "bir futbol kulübünün scout ekibi"
    prompt = f"""Sen {team} için çalışan bir scout'sun. Aşağıdaki maçın verisinden ve maç görüntülerinden
çıkarılan gözlemlerden Türkçe bir scouting raporu yaz. Raporun ana çıktısı OYUNCU ÖNERİSİ: maçı değil, oyuncuları
değerlendir. Okuyucu scout ekibi ve transfer komitesi; kısa, somut, profesyonel yaz.

MAÇ: {match.home} {match.home_score}–{match.away_score} {match.away} | {match.competition} {match.season}, {match.round}. hafta | {match.date} | {match.venue}

TAKIM İSTATİSTİKLERİ
{team_stats_text(match)}

OYUNCULAR (sahaya çıkanlar: takım, forma no, pozisyon, yaş, piyasa değeri, dakika, maç istatistikleri)
{players_text(match)}

KİLİT ANLAR (veri + görüntü gözlemi)
{chr(10).join(moment_lines) or '- yok'}

ÖNERİ KURALLARI
- Tam {picks} oyuncu öner. Her iki takımdan da aday olabilir.
{profile_rule}
- En az 45 dakika oynamış oyuncuları tercih et. Genç ve değeri makul oyuncular artı puandır.
- Kararı takımın sonucuna değil oyuncunun bireysel katkısına göre ver; pozisyonuna uygun rakamları kullan
  (stoper: ikili, hava topu, top kesme, uzaklaştırma, pas isabeti; kanat/forvet: şut, xG, çalım, kilit pas; vb.).
- Sadece yukarıdaki bilgileri kullan; rakam uydurma. Her tespitin sonuna kaynağını yaz: [veri] ya da [görüntü].
  Görüntü gözleminin güveni düşükse bunu belirt.
- Tek maça dayanıyor: kesin transfer hükmü verme; öneri "Takip et" ya da "İzle" olsun ve sonraki adımı yaz.

ÇIKTI (Markdown, bu sırayla):
# Scouting Raporu — {match.home} {match.home_score}-{match.away_score} {match.away}
## Özet
2-3 cümle: maçın kısa resmi ve kimleri neden öneriyoruz.
## Önerilen oyuncular
Her oyuncu için:
### <sıra>. <İsim> — <Takım>, <pozisyon>, <yaş> yaş, <piyasa değeri>
- **Neden:** oyuncunun bu maçtaki en güçlü yanı
- **Kanıt:** 2-4 madde, rakam ve görüntü gözlemleri
- **Risk / gelişim alanı:**
- **Karşı görüş:** bu öneriye yapılabilecek en güçlü itiraz
- **Öneri:** Takip et / İzle — sonraki adım (kaç maç daha, neye bakılmalı)
{focus_part}
## Takip listesi
Tablo: Oyuncu | Takım | Poz. | Yaş | Öncelik | Neden. Önerilenler + izlenmeye değer 3-5 oyuncu daha.
## Maçın akışı
En fazla 4 madde.
## Kilit anlar
Tablo, kronolojik sırayla, en fazla 8 satır: Dakika | Ne oldu | Görüntüde görülen
## Sınırlamalar
En fazla 3 madde."""
    report = analyst.ask(prompt, max_tokens=12000)
    out.write_text(report, encoding="utf-8")
    return report


# --------------------------------------------------------------------------- html

CSS = """
*{box-sizing:border-box}
body{margin:0;background:#F7F5EE;color:#0B1A3A;font:16px/1.55 -apple-system,'Segoe UI',Inter,Arial,sans-serif}
header{background:#0B1A3A;color:#F7F5EE;padding:26px 48px 18px}
header .eyebrow{color:#FFD400;font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase}
header h1{margin:6px 0 0;font-size:28px} header p{margin:6px 0 0;color:#B8C2D9}
nav.tabs{position:sticky;top:0;z-index:5;display:flex;gap:4px;overflow-x:auto;background:#0B1A3A;
  padding:0 48px;border-bottom:4px solid #FFD400}
nav.tabs button{font:inherit;font-weight:600;color:#B8C2D9;background:none;border:0;padding:12px 18px;
  cursor:pointer;border-radius:8px 8px 0 0;white-space:nowrap}
nav.tabs button:hover{color:#F7F5EE}
nav.tabs button[aria-selected=true]{background:#FFD400;color:#0B1A3A}
nav.tabs button:focus-visible{outline:3px solid #F7F5EE;outline-offset:-3px}
nav.tabs .n{display:inline-block;margin-left:6px;padding:0 7px;border-radius:999px;font-size:12px;
  background:rgba(247,245,238,.15)}
nav.tabs button[aria-selected=true] .n{background:#0B1A3A;color:#FFD400}
.no-js nav.tabs{display:none}
main{max-width:1100px;margin:0 auto;padding:8px 48px 64px}
h2{border-bottom:3px solid #FFD400;padding-bottom:4px;margin-top:32px}
table{border-collapse:collapse;width:100%;margin:12px 0;background:#FFFDF7}
th{background:#0B1A3A;color:#F7F5EE;text-align:left;padding:8px}
td{border-bottom:1px solid #DDD6C1;padding:8px;vertical-align:top}
code{background:#EFEBDD;padding:1px 4px;border-radius:4px}
.chips{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}
.chip{display:flex;gap:10px;align-items:center;background:#FFFDF7;border:1px solid #DDD6C1;border-radius:999px;
  padding:6px 8px 6px 14px;color:inherit;text-decoration:none;font-weight:600}
.chip:hover{border-color:#0B1A3A}
.karne{display:grid;grid-template-columns:70px 1fr 70px;gap:8px 14px;align-items:center;max-width:620px;
  background:#FFFDF7;border:1px solid #DDD6C1;border-radius:12px;padding:16px 20px}
.karne .team{font-weight:800} .karne .h{text-align:right;font-weight:700} .karne .a{font-weight:700}
.karne .l{text-align:center;font-size:13px;color:#44506B}
.karne .bar{display:flex;height:6px;border-radius:3px;overflow:hidden;margin-top:3px;background:#DDD6C1}
.karne .bar i{display:block;background:#0B1A3A} .karne .bar i+i{background:#FFD400}
.pcards{display:grid;gap:16px;margin-top:16px}
.pcard{background:#FFFDF7;border:1px solid #DDD6C1;border-left:6px solid #FFD400;border-radius:12px;
  padding:16px 22px;scroll-margin-top:72px}
.phead{display:flex;align-items:center;gap:14px}
.pnum{flex:none;width:38px;height:38px;border-radius:50%;background:#0B1A3A;color:#FFD400;display:grid;
  place-items:center;font-weight:800}
.phead h3{margin:0;font-size:20px} .pmeta{color:#44506B;font-size:14px}
.pcard ul{margin:12px 0 0;padding-left:20px} .pcard ul ul{margin:4px 0 6px} .pcard li{margin:3px 0}
.verdict{margin-left:auto;flex:none;padding:3px 12px;border-radius:999px;font-weight:700;font-size:13px;
  white-space:nowrap;border:2px solid #0B1A3A}
.verdict.takip{background:#FFD400;border-color:#FFD400} .verdict.izle{background:transparent}
.moment{background:#FFFDF7;border:1px solid #DDD6C1;border-radius:12px;padding:14px;margin:14px 0}
.moment h3{margin:0 0 6px} .strip{display:flex;gap:6px;overflow-x:auto;margin:8px 0}
.strip img{height:110px;border-radius:6px}
.meta{color:#44506B;font-size:14px} .tag{background:#FFD400;padding:1px 8px;border-radius:10px;font-weight:700;font-size:13px}
.muted{color:#44506B}
.run{color:#44506B;font-size:14px;background:#FFFDF7;border:1px solid #DDD6C1;border-radius:12px;padding:12px 16px}
@media (max-width:700px){header,nav.tabs{padding-left:16px;padding-right:16px} main{padding:8px 16px 48px}
  .phead{flex-wrap:wrap} .verdict{margin-left:52px}}
@media print{nav.tabs{display:none} [role=tabpanel][hidden]{display:block!important}
  .pcard,.moment{break-inside:avoid} header{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""

TAB_JS = """
document.documentElement.classList.replace('no-js', 'js');
const tabs = [...document.querySelectorAll('nav.tabs [role=tab]')];
const ids = tabs.map(t => t.dataset.tab);
function show(id) {
  if (!ids.includes(id)) id = ids[0];
  for (const t of tabs) {
    const on = t.dataset.tab === id;
    t.setAttribute('aria-selected', on);
    t.tabIndex = on ? 0 : -1;
    document.getElementById('p-' + t.dataset.tab).hidden = !on;
  }
}
function go(id) { show(id); history.replaceState(null, '', '#' + id); }
tabs.forEach((t, i) => {
  t.addEventListener('click', () => { go(t.dataset.tab); window.scrollTo({top: 0}); });
  t.addEventListener('keydown', e => {
    const step = {ArrowRight: 1, ArrowLeft: -1}[e.key];
    if (!step) return;
    const next = tabs[(i + step + tabs.length) % tabs.length];
    next.focus(); next.click();
  });
});
for (const a of document.querySelectorAll('a[data-tab]')) {
  a.addEventListener('click', e => {
    e.preventDefault();
    go(a.dataset.tab);
    document.getElementById(a.getAttribute('href').slice(1))?.scrollIntoView({behavior: 'smooth', block: 'start'});
  });
}
window.addEventListener('hashchange', () => show(location.hash.slice(1)));
show(location.hash.slice(1));
"""

# Report sections ("## " headings) are placed on tabs by words in their heading; the first matching tab wins,
# and a section that matches none goes to the last tab.
TABS = [
    ("ozet", "Özet", ("özet", "akış")),
    ("oyuncular", "Oyuncular", ("öneri", "oyuncu", "odak", "takip")),
    ("anlar", "Kritik anlar", ("kilit", "kritik", "anlar")),
    ("notlar", "Notlar", ()),
]
KEY_STATS = [("Ball possession", "Topla oynama"), ("Expected goals", "xG"), ("Total shots", "Şut"),
             ("Shots on target", "İsabetli şut"), ("Big chances", "Büyük fırsat"),
             ("Touches in penalty area", "Ceza sahasında temas"), ("Corner kicks", "Korner")]
KIND_LABELS = {"varDecision": "VAR", "penalty": "penaltı", "goal": "gol"}
VERDICT = re.compile(r"Öneri\s*:?\s*\**\s*:?\s*\**\s*(Takip et|İzle)", re.IGNORECASE)


def tidy_markdown(md: str) -> str:
    """Undo two habits of model output that break Python-Markdown: a ```markdown fence around the whole
    report, and lists or tables that start right under a paragraph line without a blank line."""
    md = re.sub(r"^\s*```(?:markdown|md)?[ \t]*\n", "", md)
    md = re.sub(r"\n```\s*$", "\n", md)
    block = re.compile(r"^\s*(?:[-*+] |\d+\. |\|)")
    out: list = []
    for line in md.splitlines():
        nested = re.match(r"^( +)([-*+] |\d+\. )", line)
        if nested:  # Python-Markdown nests lists at 4 spaces; models often indent by 2
            line = " " * (4 * round(len(nested.group(1)) / 2)) + line.lstrip()
        prev = out[-1] if out else ""
        if block.match(line) and prev.strip() and not block.match(prev) and not prev.lstrip().startswith("#"):
            out.append("")
        out.append(line)
    return "\n".join(out)


def md_html(text: str) -> str:
    try:
        import markdown
    except ImportError:
        return "<pre>" + html.escape(text) + "</pre>"
    return markdown.markdown(text, extensions=["tables", "sane_lists"])


def split_report(report_md: str) -> tuple:
    """The report's title, and its "## " sections grouped by tab: {tab id: [(heading, markdown body)]}."""
    title, sections, heading, lines = None, [], "", []
    for line in tidy_markdown(report_md).splitlines():
        if title is None and not sections and not heading and line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            sections.append((heading, lines))
            heading, lines = line[3:].strip(), []
        else:
            lines.append(line)
    sections.append((heading, lines))
    groups: dict = {tab: [] for tab, _, _ in TABS}
    for heading, body_lines in sections:
        body = "\n".join(body_lines).strip()
        if not heading and not body:
            continue
        key = heading.casefold().replace("̇", "")  # "İ".casefold() leaves a combining dot
        tab = "ozet" if not heading else next((t for t, _, words in TABS if any(w in key for w in words)), TABS[-1][0])
        groups[tab].append((heading, body))
    return title, groups


def player_cards(body: str) -> tuple:
    """A "### n. Name — details" list of recommendations as cards; returns (html, [(anchor, name, verdict)])."""
    parts = re.split(r"^### +", body, flags=re.M)
    out, picks = [md_html(parts[0])] if parts[0].strip() else [], []
    cards = []
    for i, chunk in enumerate(parts[1:], 1):
        head, _, rest = chunk.partition("\n")
        m = re.match(r"(?:(\d+)[.)]\s*)?(.+?)(?:\s+[—–-]\s+(.*))?$", head.strip())
        number, name, details = (m.group(1) or str(i)), m.group(2).strip(" *"), (m.group(3) or "").strip(" *")
        found = VERDICT.search(rest)
        verdict = found.group(1).capitalize() if found else ""
        badge = (f'<span class="verdict {"takip" if verdict.lower().startswith("takip") else "izle"}">'
                 f'{html.escape(verdict)}</span>' if verdict else "")
        anchor = f"oyuncu-{i}"
        cards.append(f'<article class="pcard" id="{anchor}"><div class="phead"><span class="pnum">{html.escape(number)}</span>'
                     f'<div><h3>{html.escape(name)}</h3><div class="pmeta">{html.escape(details)}</div></div>{badge}</div>'
                     f'{md_html(rest)}</article>')
        picks.append((anchor, name, verdict))
    out.append(f'<div class="pcards">{"".join(cards)}</div>')
    return "".join(out), picks


def sort_minute_tables(md: str) -> str:
    """Sort the rows of a Markdown table by the minute in its first cell (45+2' after 45'); the model
    does not always keep its moment table in order. Rows without a minute keep their place at the end."""
    lines, out, i = md.split("\n"), [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1]):
            j = i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1

            def minute(row: str) -> tuple:
                m = re.match(r"^\s*\|\s*(\d+)(?:\s*\+\s*(\d+))?", row)
                return (0, int(m.group(1)), int(m.group(2) or 0)) if m else (1, 0, 0)

            out += lines[i:i + 2] + sorted(lines[i + 2:j], key=minute)
            i = j
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out)


def first_number(text: Any) -> Optional[float]:
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", str(text))
    return float(m.group(1)) if m else None


def stats_card(match: Match) -> str:
    rows = {}
    for name, home, away in match.team_stats.get("ALL", []):
        rows.setdefault(name, (home, away))
    cells = [f'<div class="h team">{html.escape(match.home)}</div><div></div><div class="a team">{html.escape(match.away)}</div>']
    for key, label in KEY_STATS:
        if key not in rows:
            continue
        home, away = rows[key]
        h, a = first_number(home), first_number(away)
        bar = ""
        if h is not None and a is not None and h >= 0 and a >= 0 and h + a > 0:
            bar = f'<div class="bar"><i style="width:{100 * h / (h + a):.1f}%"></i><i style="flex:1"></i></div>'
        cells.append(f'<div class="h">{html.escape(str(home))}</div><div class="l">{html.escape(label)}{bar}</div>'
                     f'<div class="a">{html.escape(str(away))}</div>')
    return f'<h2>Maç karnesi</h2><div class="karne">{"".join(cells)}</div>' if len(cells) > 1 else ""


def frame_src(frame: str, run_dir: Path) -> str:
    try:
        return Path(frame).relative_to(run_dir).as_posix()
    except ValueError:  # the run folder was moved or renamed since the frames were taken
        return f"frames/{Path(frame).name}"


def moment_cards(moments: list, analyses: dict, vid: Optional[str], run_dir: Path) -> list:
    cards = []
    for m in sorted(moments, key=lambda m: (m.half, m.clock)):
        a = analyses.get(m.id, {})
        imgs = "".join(
            f'<img src="{html.escape(frame_src(f, run_dir))}" alt="{html.escape(m.minute)} kare {i + 1}" loading="lazy">'
            for i, f in enumerate(m.frames)
        )
        link = ""
        if vid and m.video_time is not None:
            link = (f' · <a href="https://www.youtube.com/watch?v={vid}&t={int(max(0, m.video_time - 6))}s" '
                    f'target="_blank" rel="noopener">videoda aç ({fmt_video_time(m.video_time)})</a>')
        seen = a.get("gorunen") or ("Bu an için görüntü yok." if not m.frames else "")
        note = a.get("scout_notu", "")
        cards.append(
            f'<div class="moment"><h3>{html.escape(m.minute)} · {html.escape(KIND_LABELS.get(m.kind, m.kind))} '
            f'<span class="tag">güven: {html.escape(str(a.get("guven", "-")))}</span></h3>'
            f'<div class="meta">Veri: {html.escape(m.summary)}{link}</div>'
            + (f'<div class="strip">{imgs}</div>' if imgs else "")
            + f'<div><b>Görüntüde:</b> {html.escape(str(seen))}</div>'
            + (f'<div><b>Scout notu:</b> {html.escape(str(note))}</div>' if note else "")
            + "</div>"
        )
    return cards


def render_html(match: Match, report_md: str, moments: list, analyses: dict, youtube: Optional[str],
                run_dir: Path, usage: dict, elapsed: float) -> Path:
    title, groups = split_report(report_md)
    picks: list = []

    def sections(tab: str) -> list:
        out = []
        for heading, body in groups[tab]:
            if tab == "oyuncular" and re.search(r"^### ", body, re.M):
                content, found = player_cards(body)
                picks.extend(found)
            else:
                content = md_html(sort_minute_tables(body) if tab == "anlar" else body)
            out.append((f"<h2>{html.escape(heading)}</h2>" if heading else "") + content)
        return out

    players = sections("oyuncular")
    summary = sections("ozet")
    chips = "".join(
        f'<a class="chip" href="#{anchor}" data-tab="oyuncular">{html.escape(name)}'
        + (f'<span class="verdict {"takip" if verdict.lower().startswith("takip") else "izle"}">{html.escape(verdict)}</span>'
           if verdict else "")
        + "</a>"
        for anchor, name, verdict in picks
    )
    summary[1:1] = [f'<h2>Önerilen oyuncular</h2><div class="chips">{chips}</div>'] if chips else []
    summary.insert(min(len(summary), 2), stats_card(match))

    cards = moment_cards(moments, analyses, youtube_id(youtube) if youtube else None, run_dir)
    key_moments = sections("anlar") + [
        f'<h2>Görüntü kanıtı</h2>' + ("".join(cards) or '<p class="muted">Bu çalıştırmada görüntü kullanılmadı.</p>')]

    cost = (f'Model çağrısı: {usage["calls"]}, girdi {usage["input"]:,} token, çıktı {usage["output"]:,} token. '
            f'Toplam süre: {elapsed / 60:.1f} dk.' if usage.get("calls") else "Model kullanımı bu sayfa için kayıtlı değil.")
    run_info = (f'<h2>Çalıştırma</h2><div class="run">Kaynaklar: maç verisi Sofascore'
                f'{", görüntü YouTube" if youtube else ""}. {cost} Demo amaçlıdır.</div>')
    panels = {
        "ozet": summary,
        "oyuncular": players or ['<p class="muted">Raporda oyuncu önerisi bölümü yok.</p>'],
        "anlar": key_moments,
        "notlar": sections("notlar") + [run_info],
    }
    counts = {"oyuncular": len(picks), "anlar": len(cards)}
    nav = "".join(
        f'<button role="tab" id="t-{tab}" data-tab="{tab}" aria-controls="p-{tab}" aria-selected="{str(i == 0).lower()}">'
        f'{label}{f"<span class=n>{counts[tab]}</span>" if counts.get(tab) else ""}</button>'
        for i, (tab, label, _) in enumerate(TABS)
    )
    body = "".join(
        f'<section role="tabpanel" id="p-{tab}" aria-labelledby="t-{tab}">{"".join(panels[tab])}</section>'
        for tab, _, _ in TABS
    )
    heading = title or f"Scouting Raporu — {match.home} {match.home_score}-{match.away_score} {match.away}"
    where = " · ".join(x for x in (match.competition, match.date, match.venue) if x)
    page = f"""<!DOCTYPE html><html lang="tr" class="no-js"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(heading)}</title><style>{CSS}</style></head><body>
<header><div class="eyebrow">Yapay zekâ destekli scouting</div><h1>{html.escape(heading)}</h1>
<p>{html.escape(where)}</p></header>
<nav class="tabs" role="tablist" aria-label="Rapor bölümleri">{nav}</nav>
<main>{body}</main><script>{TAB_JS}</script></body></html>"""
    out = run_dir / "rapor.html"
    out.write_text(page, encoding="utf-8")
    return out


def rerender_html(event_id: int, run_dir: Path, youtube: Optional[str]) -> Path:
    """Rebuild rapor.html from the files of the last full run, without calling the model."""
    report = run_dir / "rapor.md"
    if not report.exists():
        raise DemoError(f"{report} yok: önce --sadece-html olmadan bir kez çalıştırın.")
    match = build_match(event_id, fetch_sofascore(event_id, run_dir, False))
    moments_file = run_dir / "moments.json"
    moments = [Moment(**d) for d in json.loads(moments_file.read_text(encoding="utf-8"))] if moments_file.exists() else []
    analyses = {}
    for m in moments:
        f = run_dir / "analyses" / f"{m.id}.json"
        if m.frames and f.exists():
            analyses[m.id] = json.loads(f.read_text(encoding="utf-8"))
    info_file = run_dir / "calisma.json"
    info = json.loads(info_file.read_text(encoding="utf-8")) if info_file.exists() else {}
    usage = info.get("usage") or {"calls": 0, "input": 0, "output": 0}
    return render_html(match, report.read_text(encoding="utf-8"), moments, analyses, youtube or info.get("youtube"),
                       run_dir, usage, info.get("elapsed", 0.0))


# --------------------------------------------------------------------------- main

def main(argv: Optional[list] = None) -> int:
    load_env()
    ap = argparse.ArgumentParser(description="Yapay zekâ scouting demosu")
    ap.add_argument("--youtube", help="Maç videosunun YouTube linki")
    ap.add_argument("--sofascore", help="Sofascore maç linki (#id:12345678 ile) ya da maç ID'si")
    ap.add_argument("--event-id", type=int, help="Sofascore maç ID'si")
    ap.add_argument("--oyuncu", help="Odak oyuncu (ör. 'Oyuncu Adı')")
    ap.add_argument("--h1", help="Videoda 1. yarının başladığı an (ör. 3:12 ya da 0:03:12)")
    ap.add_argument("--h2", help="Videoda 2. yarının başladığı an (ör. 1:02:40)")
    ap.add_argument("--oneri", type=int, default=3, help="Önerilecek oyuncu sayısı (varsayılan 3)")
    ap.add_argument("--profil", help="Aranan profil, ör. '25 yaş altı stoper' (isteğe bağlı)")
    ap.add_argument("--max-anlar", type=int, default=14, help="İncelenecek en fazla an (varsayılan 14)")
    ap.add_argument("--video-yok", action="store_true", help="Videosuz çalış: sadece veriden rapor")
    ap.add_argument("--yenile", action="store_true", help="Sofascore verisini yeniden çek")
    ap.add_argument("--sadece-html", action="store_true",
                    help="Model çağırmadan, son çalıştırmanın rapor.md'sinden rapor.html'i yeniden üret")
    ap.add_argument("--model", default=os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL))
    ap.add_argument("--cikti", default=str(ROOT / "runs"), help="Çıktı klasörü")
    args = ap.parse_args(argv)

    started = time.time()
    try:
        event_id = parse_event_id(args.sofascore, args.event_id)
        run_dir = Path(args.cikti) / str(event_id)
        run_dir.mkdir(parents=True, exist_ok=True)

        if args.sadece_html:
            out = rerender_html(event_id, run_dir, args.youtube)
            log(f"Bitti: {out}")
            return 0

        log(f"1/6 Sofascore verisi (maç {event_id})")
        match = build_match(event_id, fetch_sofascore(event_id, run_dir, args.yenile))
        log(f"    {match.home} {match.home_score}-{match.away_score} {match.away}, "
            f"{sum(1 for p in match.players if p.minutes > 0)} oyuncu sahaya çıktı")

        analyst = Analyst(args.model)
        moments = select_moments(match, args.oyuncu, args.max_anlar)
        log(f"2/6 {len(moments)} kilit an seçildi")

        use_video = bool(args.youtube) and not args.video_yok
        if use_video:
            require_tool("ffmpeg", "macOS: brew install ffmpeg · Linux: sudo apt install ffmpeg")
            require_tool("ffprobe", "macOS: brew install ffmpeg · Linux: sudo apt install ffmpeg")
            log("3/6 Video")
            video = download_video(args.youtube, run_dir)
            duration = video_duration(video)
            log(f"    {video.name}, {fmt_video_time(duration)}")
            log("4/6 Zaman eşleme")
            sync = sync_video(video, duration, run_dir, analyst, args.h1, args.h2)
            log(f"    1. yarı {fmt_video_time(sync['h1'])}, 2. yarı {fmt_video_time(sync['h2'])} ({sync['method']})")
            frames_dir = run_dir / "frames"
            frames_dir.mkdir(exist_ok=True)
            for m in moments:
                m.video_time = to_video_time(m, sync)
                offsets = (-6, -4, -2, 0, 2, 4) if m.precise else (-45, -30, -15, 0, 15)
                m.frames = [
                    extract_frame(video, m.video_time + o, frames_dir / f"t{round((m.video_time + o) * 10):07d}.jpg", 1280)
                    for o in offsets
                    if 0 <= m.video_time + o < duration
                ]
        else:
            log("3-5/6 Video atlandı (--video-yok)")
        (run_dir / "moments.json").write_text(
            json.dumps([asdict(m) for m in moments], ensure_ascii=False, indent=1, default=str), encoding="utf-8")

        analyses: dict = {}
        if use_video:
            log(f"5/6 Yapay zekâ {len(moments)} anı izliyor…")
            roster = roster_text(match)
            adir = run_dir / "analyses"
            adir.mkdir(exist_ok=True)
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = {m.id: pool.submit(analyse_moment, analyst, match, m, roster, adir / f"{m.id}.json")
                           for m in moments if m.frames}
                for mid, fut in futures.items():
                    analyses[mid] = fut.result()
                    log(f"    {mid} tamam")

        log("6/6 Rapor yazılıyor…")
        report = write_report(analyst, match, moments, analyses, args.oyuncu, args.profil, args.oneri,
                              run_dir / "rapor.md")
        elapsed = time.time() - started
        out = render_html(match, report, moments, analyses, args.youtube, run_dir, analyst.usage, elapsed)
        (run_dir / "calisma.json").write_text(json.dumps(
            {"youtube": args.youtube, "usage": analyst.usage, "elapsed": elapsed}, ensure_ascii=False), encoding="utf-8")
        log(f"Bitti: {out}")
        log(f"Model çağrısı {analyst.usage['calls']}, girdi {analyst.usage['input']:,} / çıktı {analyst.usage['output']:,} token")
        return 0
    except DemoError as e:
        print(f"\nHata: {e}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as e:
        print(f"\nffmpeg/ffprobe hatası: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
