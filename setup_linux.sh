#!/usr/bin/env bash
# One-time setup on Ubuntu/Debian (x86_64 or arm64): ffmpeg, Deno, a Python virtualenv and the packages.
# Safe to run again.
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\n==> %s\n' "$*"; }

say "System packages (ffmpeg, python3-venv, unzip, curl)"
missing=()
for pkg in ffmpeg python3-venv python3-pip unzip curl; do
  dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if ((${#missing[@]})); then
  sudo apt-get update
  sudo apt-get install -y "${missing[@]}"
else
  echo "already installed"
fi

say "Python version"
python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit(f"Python 3.10+ is required, found {sys.version.split()[0]} (Ubuntu 22.04 or newer ships it).")
print(sys.version.split()[0])
PY

say "Deno (yt-dlp needs a JavaScript runtime for YouTube)"
mkdir -p "$HOME/.local/bin"
export PATH="$HOME/.local/bin:$PATH"
if command -v deno >/dev/null 2>&1; then
  deno --version | head -1
else
  case "$(uname -m)" in
    aarch64|arm64) target="aarch64-unknown-linux-gnu" ;;
    x86_64|amd64) target="x86_64-unknown-linux-gnu" ;;
    *) echo "Unsupported CPU architecture: $(uname -m)" >&2; exit 1 ;;
  esac
  tmp="$(mktemp -d)"
  curl -fsSL -o "$tmp/deno.zip" "https://github.com/denoland/deno/releases/latest/download/deno-$target.zip"
  unzip -q -o "$tmp/deno.zip" -d "$HOME/.local/bin"
  chmod +x "$HOME/.local/bin/deno"
  rm -rf "$tmp"
  deno --version | head -1
fi
if ! grep -qs 'football-scout-agent: local bin' "$HOME/.bashrc"; then
  # shellcheck disable=SC2016  # $HOME and $PATH are meant to expand when .bashrc runs
  printf '\n# football-scout-agent: local bin (deno)\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$HOME/.bashrc"
fi

say "Python virtualenv and packages"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt
.venv/bin/python -c "import anthropic, yt_dlp, curl_cffi, markdown, dotenv; print('packages ok')"

say "API key file"
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example: add your ANTHROPIC_API_KEY to it."
else
  echo ".env already exists, left unchanged"
fi
chmod 600 .env

cat <<'TXT'

Setup complete. Next:
  source .venv/bin/activate
  nano .env            # set ANTHROPIC_API_KEY (and SCOUT_CLUB if you like)
  python scout_demo.py --help
Open a new shell (or run: source ~/.bashrc) so that deno is on PATH in later sessions.
TXT
