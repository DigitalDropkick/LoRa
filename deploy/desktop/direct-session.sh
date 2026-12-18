#!/bin/bash
set -euo pipefail
umask 077
export HOME=/tmp/desktop DISPLAY=:81 XDG_RUNTIME_DIR=/tmp/runtime
export JAVA_TOOL_OPTIONS="-Duser.home=$HOME -Dskiko.renderApi=SOFTWARE -Xmx900m"
mkdir -p "$HOME" "$XDG_RUNTIME_DIR"
sock=/tmp/display
Xtigervnc "$DISPLAY" -geometry 1024x744 -depth 24 -nolisten tcp -rfbport -1 -rfbunixpath "$sock" -rfbunixmode 0660 -SecurityTypes None -AcceptCutText=0 -SendCutText=0 -SendPrimary=0 -SetPrimary=0 -ac &
for i in {1..50};do if xdpyinfo >/dev/null 2>&1 && test -S "$sock";then break;fi;sleep .2;done
test -S "$sock"
chmod 660 "$sock"
matchbox-window-manager -use_titlebar no >/dev/null 2>&1 &
"/opt/meshdeck-gui-2.8.5/opt/meshtastic-desktop/bin/Meshtastic Desktop" >/dev/null 2>&1 &
wait -n
exit 1
