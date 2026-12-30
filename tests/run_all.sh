#!/usr/bin/env bash
# Run Digidaw tests with temporary profiles, dummy audio, and only local Python sockets.
# Exit code 0 = all passed.
#   tests/run_all.sh                      all suites in parallel (default: 4 workers)
#   DIGIDAW_TEST_JOBS=1 tests/run_all.sh  serial execution
#   tests/run_all.sh tests/test_hud.py    select one or more suites
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
PY="${DIGIDAW_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/digidaw/venv}/bin/python"
JOBS="${DIGIDAW_TEST_JOBS:-4}"
[[ -x "$PY" ]] || { echo "Python Digidaw tidak ditemukan di $PY. Atur DIGIDAW_VENV atau jalankan ./setup_digidaw.sh." >&2; exit 2; }
[[ "$JOBS" =~ ^[1-9][0-9]*$ ]] || { echo "DIGIDAW_TEST_JOBS harus bilangan bulat positif." >&2; exit 2; }

RUN_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/digidaw-tests.XXXXXX")" || exit 1
trap 'rm -rf "$RUN_ROOT"' EXIT

suites=(tests/test_*.py)
if (( $# )); then
    suites=("$@")
    for t in "${suites[@]}"; do
        [[ "$t" =~ ^tests/test_[[:alnum:]_]+\.py$ && -f "$t" ]] || { echo "Suite tidak ditemukan: $t" >&2; exit 2; }
    done
fi
pids=()
active=0

run_one() {
    local idx="$1"
    local t="$2"
    local work="$RUN_ROOT/suite_$idx"
    local tmp="$work/tmp"
    local home="$work/home"
    mkdir -p -m 700 "$home" "$tmp" "$work/run" || return 1
    local rc
    env -i PATH="$PATH" LANG="${LANG:-C.UTF-8}" TZ="${TZ:-Asia/Jakarta}" \
        HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" \
        XDG_CACHE_HOME="$home/.cache" XDG_STATE_HOME="$home/.local/state" XDG_RUNTIME_DIR="$work/run" \
        SDL_AUDIODRIVER=dummy ALSA_CONFIG_PATH=/dev/null HF_HUB_OFFLINE=1 CUDA_VISIBLE_DEVICES="" \
        OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
        DIGIDAW_RUNTIME_DIR="$work/runtime" \
        TMPDIR="$tmp" \
        PYTHONPATH=. \
        timeout --kill-after=5 300 "$PY" -u tests/run_offline.py "$t" >"$work/out.txt" 2>&1
    rc=$?
    if (( rc == 124 || rc == 137 )); then
        echo "Timeout: $t melewati batas 300 detik." >>"$work/out.txt"
    fi
    if [[ $rc -eq 0 ]] && grep -q "semua lulus" "$work/out.txt"; then
        echo "0" >"$work/rc"
    else
        echo "1" >"$work/rc"
    fi
}

for idx in "${!suites[@]}"; do
    run_one "$idx" "${suites[$idx]}" &
    pids+=("$!")
    ((active++))
    if (( active >= JOBS )); then
        wait -n 2>/dev/null || wait "${pids[0]}"
        ((active--))
    fi
done
wait

failed=()
for idx in "${!suites[@]}"; do
    t="${suites[$idx]}"
    work="$RUN_ROOT/suite_$idx"
    if [[ -f "$work/rc" && "$(cat "$work/rc")" == "0" ]]; then
        printf '  ✓ %s\n' "$t"
    else
        printf '  ✗ %s\n' "$t"
        if [[ -f "$work/out.txt" ]]; then
            if grep -qE "✗|Error|assert|Timeout:" "$work/out.txt"; then
                grep -E "✗|Error|assert|Timeout:" "$work/out.txt" | tail -10 | sed 's/^/      /'
            else
                tail -8 "$work/out.txt" | sed 's/^/      /'
            fi
        fi
        failed+=("$t")
    fi
done

if (( ${#failed[@]} )); then
    echo "GAGAL: ${failed[*]}"
    exit 1
fi
echo "semua tes lulus"
