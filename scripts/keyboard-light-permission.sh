#!/bin/sh
# Digidaw: the keyboard's RGB (Linuwu-Sense, acer-wmi) writable by the video group, so the light goes off at bedtime / when going out
set -e
cat > /etc/udev/rules.d/90-digidaw-keyboard-light.rules <<'RULE'
# Digidaw: Acer Nitro keyboard RGB (Linuwu-Sense) writable by the video group
ACTION=="add|bind", SUBSYSTEM=="platform", KERNEL=="acer-wmi", RUN+="/usr/bin/sh -c 'chgrp video /sys/devices/platform/acer-wmi/four_zoned_kb/four_zone_mode /sys/devices/platform/acer-wmi/four_zoned_kb/per_zone_mode && chmod g+w /sys/devices/platform/acer-wmi/four_zoned_kb/four_zone_mode /sys/devices/platform/acer-wmi/four_zoned_kb/per_zone_mode'"
RULE
for f in /sys/devices/platform/acer-wmi/four_zoned_kb/four_zone_mode /sys/devices/platform/acer-wmi/four_zoned_kb/per_zone_mode; do
    chgrp video "$f"; chmod g+w "$f"
done
echo selesai
