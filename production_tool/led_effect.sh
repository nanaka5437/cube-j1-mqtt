#!/system/bin/sh
# led_effect.sh - RGB LED control for Cube J1 via sysfs
#
# Usage:
#   led_effect rainbow [cycles] [step_deg] [delay_ms]
#   led_effect pulse   [color_name] [cycles]
#   led_effect blink   [color_name] [count]
#   led_effect set     <r> <g> <b>
#
# Each command saves the current LED state and restores it on exit.

LED_R=/sys/class/leds/red/brightness
LED_G=/sys/class/leds/green/brightness
LED_B=/sys/class/leds/blue/brightness

HAVE_USLEEP=0
if command -v usleep >/dev/null 2>&1; then
    HAVE_USLEEP=1
fi

sleep_us() {
    if [ "$HAVE_USLEEP" -eq 1 ]; then
        usleep "$1"
    else
        sleep 1
    fi
}

is_uint() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
        *) return 0 ;;
    esac
}

led_rgb() {
    [ -n "$1" ] && [ -w "$LED_R" ] && echo "$1" > "$LED_R" 2>/dev/null
    [ -n "$2" ] && [ -w "$LED_G" ] && echo "$2" > "$LED_G" 2>/dev/null
    [ -n "$3" ] && [ -w "$LED_B" ] && echo "$3" > "$LED_B" 2>/dev/null
}

led_saved=0
orig_r=0
orig_g=0
orig_b=0

led_save() {
    [ -r "$LED_R" ] && orig_r=$(cat "$LED_R" 2>/dev/null)
    [ -r "$LED_G" ] && orig_g=$(cat "$LED_G" 2>/dev/null)
    [ -r "$LED_B" ] && orig_b=$(cat "$LED_B" 2>/dev/null)
    led_saved=1
    # A trapped signal does not end the script by itself, so exit explicitly
    # and let the EXIT trap restore the LED.
    trap 'led_restore' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

led_restore() {
    if [ "$led_saved" -eq 1 ]; then
        led_rgb "$orig_r" "$orig_g" "$orig_b"
        led_saved=0
    fi
}

# Integer HSV->RGB  (H:0-359, S:0-255, V:0-255)
# Prints: R G B
hsv_to_rgb() {
    h=$1 s=$2 v=$3
    if [ "$s" -eq 0 ]; then
        printf '%d %d %d\n' "$v" "$v" "$v"
        return
    fi
    i=$((h / 60))
    f=$((h % 60))
    p=$(( v * (255 - s) / 255 ))
    q=$(( v * (255 - s * f / 60) / 255 ))
    t=$(( v * (255 - s * (60 - f) / 60) / 255 ))
    case $i in
        0) printf '%d %d %d\n' "$v" "$t" "$p" ;;
        1) printf '%d %d %d\n' "$q" "$v" "$p" ;;
        2) printf '%d %d %d\n' "$p" "$v" "$t" ;;
        3) printf '%d %d %d\n' "$p" "$q" "$v" ;;
        4) printf '%d %d %d\n' "$t" "$p" "$v" ;;
        *) printf '%d %d %d\n' "$v" "$p" "$q" ;;
    esac
}

cmd_rainbow() {
    cycles=${1:-3}
    step=${2:-5}      # degrees per frame (5=smooth, 15=fast)
    delay_ms=${3:-40} # ms per frame

    if ! is_uint "$cycles" || ! is_uint "$step" || ! is_uint "$delay_ms" || [ "$step" -le 0 ]; then
        echo "Invalid rainbow arguments (step must be > 0)" >&2
        exit 1
    fi

    led_save

    total=$(( cycles * 360 / step ))
    i=0
    while [ "$i" -lt "$total" ]; do
        h=$(( (i * step) % 360 ))
        rgb=$(hsv_to_rgb "$h" 255 255)
        if [ -n "$rgb" ]; then
            # shellcheck disable=SC2086
            set -- $rgb
            led_rgb "$1" "$2" "$3"
        fi
        sleep_us $(( delay_ms * 1000 ))
        i=$(( i + 1 ))
    done

    led_restore
}

cmd_pulse() {
    color=${1:-white}
    cycles=${2:-3}

    if ! is_uint "$cycles"; then
        echo "Invalid pulse cycles: $cycles" >&2
        exit 1
    fi

    case "$color" in
        red)     br=255; bg=0;   bb=0   ;;
        green)   br=0;   bg=255; bb=0   ;;
        blue)    br=0;   bg=0;   bb=255 ;;
        cyan)    br=0;   bg=255; bb=255 ;;
        magenta) br=255; bg=0;   bb=255 ;;
        yellow)  br=255; bg=180; bb=0   ;;
        *)       br=255; bg=255; bb=255 ;;
    esac

    led_save

    i=0
    while [ "$i" -lt "$cycles" ]; do
        v=0
        while [ "$v" -le 255 ]; do
            led_rgb $(( br * v / 255 )) $(( bg * v / 255 )) $(( bb * v / 255 ))
            sleep_us 20000
            v=$(( v + 5 ))
        done
        v=255
        while [ "$v" -ge 0 ]; do
            led_rgb $(( br * v / 255 )) $(( bg * v / 255 )) $(( bb * v / 255 ))
            sleep_us 20000
            v=$(( v - 5 ))
        done
        i=$(( i + 1 ))
    done

    led_restore
}

cmd_blink() {
    color=${1:-white}
    count=${2:-6}

    if ! is_uint "$count"; then
        echo "Invalid blink count: $count" >&2
        exit 1
    fi

    case "$color" in
        red)     br=255; bg=0;   bb=0   ;;
        green)   br=0;   bg=255; bb=0   ;;
        blue)    br=0;   bg=0;   bb=255 ;;
        cyan)    br=0;   bg=255; bb=255 ;;
        magenta) br=255; bg=0;   bb=255 ;;
        yellow)  br=255; bg=180; bb=0   ;;
        *)       br=255; bg=255; bb=255 ;;
    esac

    led_save

    i=0
    while [ "$i" -lt "$count" ]; do
        led_rgb "$br" "$bg" "$bb"
        sleep_us 300000
        led_rgb 0 0 0
        sleep_us 300000
        i=$(( i + 1 ))
    done

    led_restore
}

case "${1:-rainbow}" in
    rainbow) [ $# -gt 0 ] && shift; cmd_rainbow "$@" ;;
    pulse)   shift; cmd_pulse   "$@" ;;
    blink)   shift; cmd_blink   "$@" ;;
    set)     led_rgb "${2:-0}" "${3:-0}" "${4:-0}" ;;
    *)
        echo "Usage: led_effect {rainbow|pulse|blink|set} [args...]" >&2
        exit 1
        ;;
esac
