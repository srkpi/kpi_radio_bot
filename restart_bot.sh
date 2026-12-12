#!/bin/bash

# Always work from the repo directory, wherever the script was started from
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" || exit 1

LOGFILE="/tmp/restart_debug.log"
PORT=8000

port_pids() {
  ss -ltnpH "sport = :$PORT" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u
}

# Make sure the previous instance is really gone: tmux kill-session does not
# guarantee that uvicorn (and its ffmpeg) have exited.
free_port() {
  for sig in TERM KILL; do
    pids=$(port_pids)
    [ -z "$pids" ] && return 0
    echo "Port $PORT is busy (pids: $pids), sending SIG$sig"
    kill -"$sig" $pids 2>/dev/null
    for _ in $(seq 1 15); do
      sleep 1
      [ -z "$(port_pids)" ] && return 0
    done
  done
  return 1
}

{
  echo "Restart script started at $(date)"

  sleep 2

  if tmux has-session -t 0 2>/dev/null; then
    echo "Killing existing tmux session '0'"
    tmux kill-session -t 0
  else
    echo "No existing session found"
  fi

  if ! free_port; then
    echo "Port $PORT is still busy, aborting restart"
    exit 1
  fi

  # An orphaned ffmpeg keeps the icecast mount busy (403 Forbidden for the new one)
  pkill -f 'ffmpeg .*icecast://' 2>/dev/null && sleep 1

  echo "Starting new tmux session"
  tmux new-session -s 0 -d -c "$PWD" "/home/radio/.local/bin/poetry run uvicorn app.main:app 2>&1 | tee -a bot.log"

  echo "tmux new-session exit code: $?"
  echo "Restart script completed at $(date)"
} >> "$LOGFILE" 2>&1
