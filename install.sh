#!/usr/bin/env bash
# Installer for agent-video-reader across DSH, Antigravity, Codex, Claude Code, and generic agents.
#
# Usage:
#   bash install.sh [options]
#
# Options:
#   --hosts LIST    Comma-separated targets: dsh,antigravity,codex,claude,agents (default: all)
#   --install-cli   Install video-reader and video-reader-mcp via `uv tool install -e` (auto-adds mlx on Apple Silicon)
#   --mcp           Include 'mcp' extra when used with --install-cli
#   --dry-run       Print planned actions without modifying files
#   --uninstall     Remove symlinks managed by this script
#   -h, --help      Show this help message
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILL_NAME="agent-video-reader"
SKILL_SRC="$REPO_DIR/skills/$SKILL_NAME"

HOSTS="dsh,antigravity,codex,claude,agents"
INSTALL_CLI=0
INSTALL_MCP=0
DRY_RUN=0
UNINSTALL=0

usage() {
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --hosts)
      HOSTS="$2"
      shift 2
      ;;
    --install-cli)
      INSTALL_CLI=1
      shift
      ;;
    --mcp)
      INSTALL_MCP=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

run_cmd() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

target_for_host() {
  case "$1" in
    dsh)         echo "$HOME/.dsh/skills/$SKILL_NAME" ;;
    antigravity) echo "$HOME/.gemini/config/skills/$SKILL_NAME" ;;
    codex)       echo "$HOME/.codex/skills/$SKILL_NAME" ;;
    claude)      echo "$HOME/.claude/skills/$SKILL_NAME" ;;
    agents)      echo "$HOME/.agents/skills/$SKILL_NAME" ;;
    *)
      echo "Unknown host: $1 (expected: dsh,antigravity,codex,claude,agents)" >&2
      return 1
      ;;
  esac
}

if [ ! -f "$SKILL_SRC/SKILL.md" ]; then
  echo "Error: skill source not found at $SKILL_SRC/SKILL.md" >&2
  exit 1
fi

if [ "$INSTALL_CLI" -eq 1 ]; then
  if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv is required for --install-cli (or install manually with pip install -e '.[mlx,mcp]')." >&2
    exit 1
  fi
  EXTRAS=""
  if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then
    EXTRAS="mlx"
  else
    EXTRAS="faster-whisper"
  fi
  if [ "$INSTALL_MCP" -eq 1 ]; then
    EXTRAS="${EXTRAS},mcp"
  fi
  run_cmd uv tool install --force -e "${REPO_DIR}[${EXTRAS}]"
fi

IFS=',' read -r -a HOST_ARR <<< "$HOSTS"
for raw_host in "${HOST_ARR[@]}"; do
  host="$(echo "$raw_host" | tr -d '[:space:]')"
  [ -z "$host" ] && continue
  link_path="$(target_for_host "$host")"
  parent_dir="$(dirname "$link_path")"

  if [ "$UNINSTALL" -eq 1 ]; then
    if [ -L "$link_path" ]; then
      echo "Removing symlink [$host]: $link_path"
      run_cmd rm -f "$link_path"
    else
      echo "Skipping [$host]: $link_path is not a symlink"
    fi
    continue
  fi

  run_cmd mkdir -p "$parent_dir"
  if [ -L "$link_path" ]; then
    run_cmd rm -f "$link_path"
  elif [ -e "$link_path" ]; then
    backup_path="${link_path}.bak-$(date +%Y%m%d-%H%M%S)"
    echo "Backing up existing directory [$host]: $link_path -> $backup_path"
    run_cmd mv "$link_path" "$backup_path"
  fi
  echo "Linking [$host]: $link_path -> $SKILL_SRC"
  run_cmd ln -s "$SKILL_SRC" "$link_path"
done

if [ "$UNINSTALL" -eq 0 ]; then
  echo ""
  echo "Done. Skill '$SKILL_NAME' installed for: $HOSTS"
  echo "Next steps:"
  echo "  - Verify CLI: video-reader --help"
  echo "  - Verify MCP server: video-reader-mcp (stdio)"
  echo "  - See README.md for MCP config snippets (DSH, Antigravity, Codex, Claude Code)."
fi
