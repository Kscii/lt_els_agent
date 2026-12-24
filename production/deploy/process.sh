# Shared process helpers. One pidfile per local service.
running() {
    local file="$ELS_STATE/$1.pid" pid
    [[ -s $file ]] || return 1
    pid=$(cat "$file")
    [[ $pid =~ ^[0-9]+$ ]] && [[ -r /proc/$pid/cmdline ]] &&
      tr '\0' ' ' < "/proc/$pid/cmdline" | grep -qF -- "python -m $2 "
}
stop_process() {
    local file="$ELS_STATE/$1.pid"
    if running "$1" "$2"; then
        kill -TERM "$(cat "$file")"
        for i in $(seq 1 130); do running "$1" "$2" || break; sleep 1; done
        if running "$1" "$2"; then echo "$1 still running" >&2; return 1; fi
        rm -f "$file"
    fi
}
start_process() {
    local log="$ELS_STATE/$1.log" file="$ELS_STATE/$1.pid"
    if running "$1" "$2"; then "$3"; return; fi
    nohup setsid "$python" -m "$2" </dev/null >>"$log" 2>&1 &
    echo "$!" > "$file"
    for i in $(seq 1 45); do
        sleep 1
        running "$1" "$2" || break
        if "$3" 2>/dev/null; then echo "$1 ready ($(cat "$file"))"; return 0; fi
    done
    tail -12 "$log" >&2; stop_process "$1" "$2"; return 1
}
