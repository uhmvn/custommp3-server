#!/bin/sh
# CustomMP3 server for ZimaOS, CasaOS and any Linux with Docker.
#   Install or update:  curl -fsSL https://raw.githubusercontent.com/uhmvn/custommp3-server/main/install.sh | sudo sh
#   Change the code:    ... | sudo sh -s -- code
#   Status and log:     ... | sudo sh -s -- status
#   Remove everything:  ... | sudo sh -s -- remove
set -eu

REPO=uhmvn/custommp3-server
IMAGE=python:3.13-slim
NAME=custommp3-server
WEB_IMAGE=chromedp/headless-shell:stable
WEB=custommp3-browser
WEB_PORT=${CM_WEB_PORT:-9322}
PORT=${CM_PORT:-8765}
if [ -d /DATA ]; then DIR=/DATA/AppData/$NAME; else DIR=/opt/$NAME; fi

say() { printf '%s\n' "$*"; }
die() { printf 'Lỗi: %s\n' "$*" >&2; exit 1; }

ask_code() {
    CODE=${CM_CODE:-}
    [ -n "$CODE" ] || [ -r /dev/tty ] || die "cần chạy trong cửa sổ dòng lệnh để nhập mã"
    say "Trên máy CustomMP3, mở Cài đặt, Server nhạc để xem mã 10 số."
    tries=0
    while :; do
        [ -n "${CM_CODE:-}" ] || { printf 'Nhập mã 10 số: ' >/dev/tty; read -r CODE </dev/tty || die "chưa nhập mã"; }
        CODE=$(printf '%s' "$CODE" | tr -d ' .\r-')
        case $CODE in
            *[!0-9]*) ;;
            ??????????) return ;;
        esac
        tries=$((tries + 1))
        if [ -n "${CM_CODE:-}" ] || [ $tries -ge 5 ]; then die "mã phải có đúng 10 chữ số"; fi
        say "Mã phải có đúng 10 chữ số, thử lại."
    done
}

save_code() {
    mkdir -p "$DIR/data"
    rm -f "$DIR/data/key"   # a new code also ends what the old one gave out
    (umask 077; printf '%s\n' "$CODE" > "$DIR/data/code")
    chown -R 65534:65534 "$DIR/data"
}

# A Chrome without a window, for the browser on the device. Only this machine can reach it.
start_browser() {
    docker rm -f $WEB >/dev/null 2>&1 || true
    docker image inspect $WEB_IMAGE >/dev/null 2>&1 || { say "Chưa tải được trình duyệt, các phần khác vẫn dùng được."; return; }
    mkdir -p "$DIR/browser"
    rm -f "$DIR"/browser/Singleton*
    chown 65534:65534 "$DIR/browser"
    docker run -d --name $WEB --hostname $WEB --restart unless-stopped -p "127.0.0.1:$WEB_PORT:9222" \
        --user 65534:65534 --read-only --tmpfs /tmp --shm-size 256m --memory 1g --cap-drop ALL --security-opt no-new-privileges \
        --log-opt max-size=2m --log-opt max-file=2 -e HOME=/tmp -v "$DIR/browser:/profile" \
        $WEB_IMAGE --user-data-dir=/profile --mute-audio >/dev/null || { docker rm -f $WEB >/dev/null 2>&1 || true; say "Trình duyệt không chạy được, các phần khác vẫn dùng được."; }
}

start() {
    docker rm -f $NAME >/dev/null 2>&1 || true
    docker run -d --name $NAME --restart unless-stopped --network host \
        --user 65534:65534 --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
        --log-opt max-size=5m --log-opt max-file=2 \
        -e PORT="$PORT" -e BROWSER="http://127.0.0.1:$WEB_PORT" -e HOME=/data -v "$DIR/app:/app:ro" -v "$DIR/data:/data" \
        $IMAGE sh /app/run.sh >/dev/null || die "Docker không chạy được chương trình"
    say "Đang khởi động, lần đầu mất khoảng một phút..."
    n=0
    until curl -fs -m 3 "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q custommp3-server; do
        n=$((n + 1))
        if [ $n -ge 90 ]; then
            docker logs --tail 20 $NAME >&2 || true
            die "server chưa trả lời ở cổng $PORT. Nếu cổng đã có chương trình khác dùng, chạy lại với CM_PORT=8790"
        fi
        sleep 2
    done
}

finish() {
    ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)
    say ""
    say "Server đã chạy. Trang theo dõi: http://${ip:-địa-chỉ-server}:$PORT (đăng nhập bằng mã 10 số)"
    say "Đang chờ máy CustomMP3 kết nối, tối đa 40 giây..."
    n=0
    while [ $n -lt 20 ]; do
        if curl -fs -m 3 "http://127.0.0.1:$PORT/health" | grep -q '"device": true'; then say "Máy CustomMP3 đã kết nối."; return; fi
        n=$((n + 1))
        sleep 2
    done
    say "Chưa thấy máy. Kiểm tra máy đang bật, cùng mạng Wi-Fi với server và mã đã nhập đúng."
    say "Máy vẫn tự tìm server, khi thấy sẽ tự nối. Nhập lại mã: chạy lệnh cài, thêm  -s -- code  sau chữ sh."
}

main() {
    [ "$(id -u)" = 0 ] || die "cần quyền quản trị, hãy dùng: curl ... | sudo sh"
    command -v docker >/dev/null 2>&1 || die "máy này chưa có Docker"
    docker info >/dev/null 2>&1 || die "Docker chưa chạy"
    case ${1:-install} in
    install)
        [ -s "$DIR/data/code" ] || { ask_code; NEW=1; }
        say "Đang tải chương trình..."
        tmp=$(mktemp -d /tmp/custommp3.XXXXXX)
        trap 'rm -rf "$tmp"' EXIT
        if [ -n "${CM_SRC:-}" ]; then cp -R "$CM_SRC/app" "$tmp/app"
        else
            curl -fsSL "https://github.com/$REPO/archive/refs/heads/main.tar.gz" -o "$tmp/src.tgz" || die "không tải được từ GitHub"
            tar -xzf "$tmp/src.tgz" -C "$tmp" || die "tệp tải về bị hỏng"
            mv "$tmp"/custommp3-server-*/app "$tmp/app"
        fi
        [ -s "$tmp/app/server.py" ] || die "tệp tải về bị thiếu"
        docker pull -q $IMAGE >/dev/null || docker image inspect $IMAGE >/dev/null 2>&1 || die "không tải được $IMAGE"
        say "Đang tải trình duyệt, lần đầu khoảng 230 MB..."
        docker pull -q $WEB_IMAGE >/dev/null || true
        mkdir -p "$DIR"
        [ -z "${NEW:-}" ] || save_code
        if [ ! -f "$DIR/data/channels.json" ]; then cp "$tmp/app/channels.json" "$DIR/data/channels.json"; chown 65534:65534 "$DIR/data/channels.json"; fi
        rm -rf "$DIR/app"
        cp -R "$tmp/app" "$DIR/app"
        chmod -R a+rX "$DIR/app"
        start_browser
        start
        finish ;;
    code)
        [ -d "$DIR/app" ] || die "server chưa được cài"
        ask_code
        save_code
        start
        finish ;;
    status)
        docker ps -a --filter "name=^$NAME\$" --filter "name=^$WEB\$" --format '{{.Names}}: {{.Status}}'
        docker logs --tail 40 $NAME ;;
    remove)
        docker rm -f $NAME $WEB >/dev/null 2>&1 || true
        rm -rf "$DIR"
        say "Đã gỡ server." ;;
    *) die "không có lệnh $1" ;;
    esac
}

main "$@"
